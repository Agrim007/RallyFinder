"""FastAPI app: REST API + static web UI."""
from __future__ import annotations

import asyncio
import json
import logging
import shutil
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Body, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import db, playbook, tracking, worker
from .config import ALLOWED_EXT, OUTPUT_DIR, UPLOAD_DIR, DetectionSettings
from .detectors import DEFAULT_DETECTOR, REGISTRY
from .media import FFMPEG, ROTATE_VF, _run, check_ffmpeg

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
STATIC = Path(__file__).parent / "static"
LOGO_EXT = {".png", ".jpg", ".jpeg", ".webp"}


def _quiet_client_disconnects() -> None:
    """Windows' Proactor loop logs WinError 10054 whenever the browser aborts a video range request
    (seeking, switching tabs). It is harmless; drop just that case and keep every other error."""
    loop = asyncio.get_running_loop()
    previous = loop.get_exception_handler()

    def handler(lp, ctx):
        if isinstance(ctx.get("exception"), (ConnectionResetError, ConnectionAbortedError)):
            return
        if previous:
            previous(lp, ctx)
        else:
            lp.default_exception_handler(ctx)

    loop.set_exception_handler(handler)


@asynccontextmanager
async def lifespan(_: FastAPI):
    _quiet_client_disconnects()
    db.init()
    worker.start()
    yield
    worker.shutdown()


app = FastAPI(title="Rallix", lifespan=lifespan)


@app.middleware("http")
async def no_stale_cache(request, call_next):
    """Browser must revalidate everything (cheap 304 via ETag), so app updates and reprocessed videos
    (same file names, new content) always show without Ctrl+F5."""
    resp = await call_next(request)
    resp.headers["Cache-Control"] = "no-cache"
    return resp


def _video_or_404(vid: str) -> dict:
    row = db.get(vid)
    if row is None:
        raise HTTPException(404, "Video not found")
    return row


def _with_result(row: dict) -> dict:
    rp = OUTPUT_DIR / row["id"] / "result.json"
    row["result"] = json.loads(rp.read_text(encoding="utf-8")) if row["status"] == "done" and rp.exists() else None
    row["has_thumb"] = (OUTPUT_DIR / row["id"] / "thumb.jpg").exists()
    return row


@app.get("/api/health")
def health():
    err = check_ffmpeg()
    return {"ok": err is None, "error": err, "detectors": list(REGISTRY), "default_detector": DEFAULT_DETECTOR}


@app.get("/api/settings/defaults")
def default_settings():
    return DetectionSettings().to_dict()


@app.post("/api/videos", status_code=201)
async def upload(file: UploadFile = File(...), settings: str = Form("{}"), detector: str = Form(DEFAULT_DETECTOR),
                 description: str = Form(""), logo: UploadFile | None = File(None)):
    ext = Path(file.filename or "").suffix.lower()
    if ext not in ALLOWED_EXT:
        raise HTTPException(400, f"Unsupported file type '{ext}'. Allowed: {', '.join(sorted(ALLOWED_EXT))}")
    if detector not in REGISTRY:
        raise HTTPException(400, f"Unknown detector '{detector}'")
    try:
        s = DetectionSettings.from_dict(json.loads(settings or "{}")).to_dict()
    except (ValueError, TypeError) as e:
        raise HTTPException(400, f"Bad settings: {e}") from e

    logo_ext = Path(logo.filename or "").suffix.lower() if logo and logo.filename else ""
    if logo_ext and logo_ext not in LOGO_EXT:
        raise HTTPException(400, f"Logo must be one of {', '.join(sorted(LOGO_EXT))}")

    vid = uuid.uuid4().hex[:12]
    d = UPLOAD_DIR / vid
    d.mkdir(parents=True)
    dst = d / f"original{ext}"
    size = 0
    with dst.open("wb") as f:
        while chunk := await file.read(8 * 1024 * 1024):
            f.write(chunk)
            size += len(chunk)
    if logo_ext:
        (d / f"logo{logo_ext}").write_bytes(await logo.read())
    db.create(vid, Path(file.filename or "video").name, ext, size, s, detector, description.strip()[:500])
    worker.enqueue(vid)
    return _with_result(db.get(vid))


@app.get("/api/videos")
def list_videos():
    return [_with_result(r) for r in db.list_all()]


@app.get("/api/videos/{vid}")
def get_video(vid: str):
    return _with_result(_video_or_404(vid))


@app.post("/api/videos/{vid}/reprocess")
def reprocess(vid: str, settings: dict = Body(default={})):
    row = _video_or_404(vid)
    if row["status"] in ("queued", "processing"):
        raise HTTPException(409, "Video is already queued or processing")
    merged = {**row["settings"], **(settings or {})}
    db.update(vid, settings=DetectionSettings.from_dict(merged).to_dict(),
              status="queued", stage="Queued", progress=0.0, error=None)
    worker.enqueue(vid)
    return _with_result(db.get(vid))


@app.post("/api/videos/{vid}/stop")
def stop_video(vid: str):
    row = _video_or_404(vid)
    if row["status"] not in ("queued", "processing"):
        raise HTTPException(409, "Video is not queued or processing")
    worker.stop(vid)
    return _with_result(db.get(vid))


@app.delete("/api/videos/{vid}", status_code=204)
def delete_video(vid: str):
    row = _video_or_404(vid)
    if row["status"] == "processing" or worker.reel_busy(vid):
        raise HTTPException(409, "Cannot delete while processing")
    shutil.rmtree(UPLOAD_DIR / vid, ignore_errors=True)
    shutil.rmtree(OUTPUT_DIR / vid, ignore_errors=True)
    db.delete(vid)


@app.get("/api/videos/{vid}/original")
def original(vid: str):
    row = _video_or_404(vid)
    return FileResponse(UPLOAD_DIR / vid / f"original{row['ext']}", filename=row["filename"])


@app.get("/api/videos/{vid}/files/{name:path}")
def output_file(vid: str, name: str, download: bool = False):
    _video_or_404(vid)
    base = (OUTPUT_DIR / vid).resolve()
    p = (base / name).resolve()
    if base not in p.parents or not p.is_file():
        raise HTTPException(404, "File not found")
    return FileResponse(p, filename=p.name if download else None)


# ---------------------------------------------------------------- Playbook

def _result_or_409(vid: str) -> dict:
    row = _video_or_404(vid)
    rp = OUTPUT_DIR / vid / "result.json"
    if row["status"] != "done" or not rp.exists():
        raise HTTPException(409, "This video isn't ready yet. Playbook opens once Rallix has found the rallies.")
    return json.loads(rp.read_text(encoding="utf-8"))


_track_cache: dict[str, tuple[float, dict]] = {}


def _track(vid: str) -> dict | None:
    p = OUTPUT_DIR / vid / "tracking.json"
    if not p.exists():
        return None
    m = p.stat().st_mtime
    hit = _track_cache.get(vid)
    if not hit or hit[0] != m:
        data = tracking.load(OUTPUT_DIR / vid)
        if data is None:
            return None
        _track_cache[vid] = hit = (m, data)
    return hit[1]


def _playbook_payload(vid: str, result: dict) -> dict:
    st = playbook.load(OUTPUT_DIR / vid)
    an = playbook.analyse(st, result, _track(vid))
    reels = [dict(r, label=r.get("title") or playbook.collection_label(r["collection"], st["players"]))
             for r in st.get("reels", [])]
    return {"state": {k: st.get(k) for k in ("mode", "players", "first_server", "table", "ball", "switch_ends",
                                             "bounce_edits")},
            "reels": reels,
            "job": worker.reel_job(vid),
            "collections": [{"key": k, "label": playbook.collection_label(k, st["players"]),
                             "count": len(playbook.pick(an["points"], k))} for k in playbook.COLLECTIONS],
            "source": result["source"], **an}


@app.get("/api/videos/{vid}/playbook")
def get_playbook(vid: str):
    return _playbook_payload(vid, _result_or_409(vid))


@app.put("/api/videos/{vid}/playbook")
def put_playbook(vid: str, body: dict = Body(...)):
    result = _result_or_409(vid)
    out = OUTPUT_DIR / vid
    st = playbook.apply_update(playbook.load(out), body, result["rallies"])
    playbook.save(out, st)
    return _playbook_payload(vid, result)


@app.post("/api/videos/{vid}/playbook/reels")
def make_reel(vid: str, spec: dict = Body(...)):
    result = _result_or_409(vid)
    if worker.reel_busy(vid):
        raise HTTPException(409, "A reel for this video is already being made")
    if spec.get("collection") not in playbook.COLLECTIONS:
        raise HTTPException(400, "Unknown reel type")
    st = playbook.load(OUTPUT_DIR / vid)
    if not playbook.pick(playbook.analyse(st, result)["points"], spec["collection"]):
        raise HTTPException(400, "No points match this reel yet. Tag some points first.")
    keys = ("collection", "long", "short", "overlay", "title", "tracer", "tracer_color", "tracer_length",
            "bounce_marks", "mini_map", "map_corner")
    if any(spec.get(k) for k in ("tracer", "bounce_marks", "mini_map")):
        st_ = playbook.load(OUTPUT_DIR / vid)
        if playbook.track_status(st_, result, _track(vid))["state"] != "ready":
            raise HTTPException(400, "Track the ball first to add the tracer or bounce map.")
    worker.enqueue_reel(vid, {k: spec.get(k) for k in keys})
    return _playbook_payload(vid, result)


@app.post("/api/videos/{vid}/playbook/track")
def track_ball(vid: str):
    result = _result_or_409(vid)
    if worker.reel_busy(vid):
        raise HTTPException(409, "Playbook is already busy with this video")
    st = playbook.load(OUTPUT_DIR / vid)
    if playbook.track_status(st, result, None)["state"] in ("no_table", "table_outdated"):
        raise HTTPException(400, "Mark the four table corners first")
    worker.enqueue_reel(vid, {"kind": "track"})
    return _playbook_payload(vid, result)


@app.post("/api/videos/{vid}/table/find")
def find_table(vid: str, body: dict = Body(...)):
    """Suggest table corners: from scratch (`pts` absent) or by snapping rough clicks onto the table edges."""
    import cv2
    _video_or_404(vid)
    t = float(body.get("t", 5.0))
    img = cv2.imread(str(upright_frame(vid, t).path))
    if img is None:
        raise HTTPException(500, "Couldn't read a frame")
    pts = body.get("pts")
    res = tracking.snap_table(img, pts) if pts else tracking.find_table(img)
    return {"pts": res}


@app.get("/api/videos/{vid}/frame.jpg")
def upright_frame(vid: str, t: float = 5.0):
    """A still from the original, turned upright with the video's rotation, for clicking the table corners."""
    row = _video_or_404(vid)
    rot = int(row["settings"].get("rotate", 0))
    d = OUTPUT_DIR / vid
    d.mkdir(parents=True, exist_ok=True)
    dst = d / f"frame_{int(t * 10)}_{rot}.jpg"
    if not dst.exists():
        _run([FFMPEG, "-y", "-v", "error", "-ss", f"{max(0.0, t):.2f}", "-i",
              str(UPLOAD_DIR / vid / f"original{row['ext']}"), "-frames:v", "1",
              "-vf", f"{ROTATE_VF.get(rot, '')}scale='min(1600,iw)':-2", "-q:v", "3", str(dst)])
    return FileResponse(dst, media_type="image/jpeg")


@app.post("/api/videos/{vid}/playbook/reels/stop")
def stop_reel(vid: str):
    _video_or_404(vid)
    worker.stop_reel(vid)
    return {"job": worker.reel_job(vid)}


@app.delete("/api/videos/{vid}/playbook/reels/{rid}", status_code=204)
def delete_reel(vid: str, rid: str):
    _video_or_404(vid)
    if not playbook.delete_reel(OUTPUT_DIR / vid, rid):
        raise HTTPException(404, "Reel not found")


app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")
