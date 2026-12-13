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

from . import db, worker
from .config import ALLOWED_EXT, OUTPUT_DIR, UPLOAD_DIR, DetectionSettings
from .detectors import DEFAULT_DETECTOR, REGISTRY
from .media import check_ffmpeg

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
    if row["status"] == "processing":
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


app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")
