"""Single background worker: one video at a time (sized for a laptop)."""
from __future__ import annotations

import json
import logging
import queue
import threading
import time
import traceback

from . import db, playbook, tracking
from .config import OUTPUT_DIR, UPLOAD_DIR, DetectionSettings
from .media import kill_active
from .pipeline import LOGO_NAMES, PIPELINE_VERSION, process_video

log = logging.getLogger("rallix.worker")
_q: "queue.Queue[str | tuple[str, str]]" = queue.Queue()  # "vid" = main job, ("reel", vid) = Playbook reel
_started = False
_cancel = threading.Event()          # set to stop the job that is running now
_current: dict[str, str | None] = {"vid": None, "kind": None}
_reels: dict[str, dict] = {}         # vid -> Playbook reel job state (in memory; a restart drops queued reels)
_state = threading.Lock()            # guards queued -> processing / stop transitions


class JobStopped(Exception):
    pass


def stop(vid: str) -> str:
    """Stop a queued or running job. Returns 'stopped', 'stopping' or 'idle' (nothing to stop)."""
    with _state:
        row = db.get(vid)
        if row is None:
            return "idle"
        if row["status"] == "queued":
            db.update(vid, status="stopped", stage="Stopped", progress=0.0)
            return "stopped"  # its queue entry is skipped when dequeued
        if row["status"] == "processing" and _current["vid"] == vid and _current["kind"] == "main":
            _cancel.set()
            db.update(vid, stage="Stopping…")
            kill_active()     # ends ffmpeg immediately; the pipeline then raises and the job unwinds
            return "stopping"
    return "idle"


def enqueue(vid: str) -> None:
    _q.put(vid)


def _run_one(vid: str) -> None:
    row = db.get(vid)
    if row is None:
        return
    with _state:
        row = db.get(vid)
        if row is None or row["status"] != "queued":
            return  # stopped while waiting, or a duplicate queue entry
        _cancel.clear()
        _current.update(vid=vid, kind="main")
        db.update(vid, status="processing", stage="Starting", progress=0.0, error=None, stats=None)
    src = UPLOAD_DIR / vid / f"original{row['ext']}"
    last = [0.0]

    def progress(stage: str, p: float) -> None:
        if _cancel.is_set():
            raise JobStopped()
        now = time.monotonic()
        if now - last[0] > 0.5 or p >= 1.0:
            last[0] = now
            db.update(vid, stage=stage, progress=round(p, 4))

    try:
        logo = next((UPLOAD_DIR / vid / n for n in LOGO_NAMES if (UPLOAD_DIR / vid / n).exists()), None)
        res = process_video(src, OUTPUT_DIR / vid, DetectionSettings.from_dict(row["settings"]),
                            progress, row.get("detector"), logo)
        db.update(vid, status="done", stage="Done", progress=1.0,
                  duration=res["source"]["duration"], stats=res["stats"])
    except Exception as e:  # noqa: BLE001
        if _cancel.is_set():
            log.info("Processing %s stopped by user", vid)
            db.update(vid, status="stopped", stage="Stopped", progress=0.0, error=None)
        else:
            log.error("Processing %s failed:\n%s", vid, traceback.format_exc())
            db.update(vid, status="failed", stage="Failed", error=str(e)[:1000])
    finally:
        with _state:
            _current.update(vid=None, kind=None)
            _cancel.clear()


# ---------------------------------------------------------------- Playbook reels

def reel_job(vid: str) -> dict | None:
    j = _reels.get(vid)
    return {k: v for k, v in j.items() if k != "spec"} if j else None


def reel_busy(vid: str) -> bool:
    j = _reels.get(vid)
    return bool(j and j["status"] in ("queued", "processing"))


def enqueue_reel(vid: str, spec: dict) -> None:
    with _state:
        _reels[vid] = {"status": "queued", "stage": "Queued", "progress": 0.0, "error": None, "spec": spec,
                       "reel_id": None, "kind": spec.get("kind", "reel")}
    _q.put(("reel", vid))


def stop_reel(vid: str) -> None:
    with _state:
        j = _reels.get(vid)
        if not j:
            return
        if j["status"] == "queued":
            j.update(status="stopped", stage="Stopped")
        elif j["status"] == "processing" and _current["vid"] == vid and _current["kind"] == "reel":
            _cancel.set()
            j["stage"] = "Stopping…"
            kill_active()


def _run_reel(vid: str) -> None:
    with _state:
        j = _reels.get(vid)
        if not j or j["status"] != "queued":
            return
        _cancel.clear()
        _current.update(vid=vid, kind="reel")
        j.update(status="processing", stage="Starting", progress=0.0)

    def progress(stage: str, p: float) -> None:
        if _cancel.is_set():
            raise JobStopped()
        j.update(stage=stage, progress=round(p, 4))

    try:
        row = db.get(vid)
        if row is None:
            raise ValueError("Video was deleted")
        out = OUTPUT_DIR / vid
        result = json.loads((out / "result.json").read_text(encoding="utf-8"))
        src = UPLOAD_DIR / vid / f"original{row['ext']}"
        if j["spec"].get("kind") == "track":
            st = playbook.load(out)
            table = st.get("table")
            if not table:
                raise ValueError("Mark the table corners first")
            tracking.analyze(src, out, int(result["settings"].get("rotate", 0)), table,
                             [r for r in result["rallies"]], progress, st.get("ball", "auto"))
            j.update(status="done", stage="Done", progress=1.0)
        else:
            reel = playbook.make_reel(src, out, result, j["spec"], progress)
            j.update(status="done", stage="Done", progress=1.0, reel_id=reel["id"])
    except Exception as e:  # noqa: BLE001
        if _cancel.is_set():
            j.update(status="stopped", stage="Stopped", progress=0.0)
        else:
            log.error("Playbook job for %s failed:\n%s", vid, traceback.format_exc())
            j.update(status="failed", stage="Failed", error=str(e)[:500])
    finally:
        with _state:
            _current.update(vid=None, kind=None)
            _cancel.clear()


def _loop() -> None:
    while True:
        item = _q.get()
        try:
            if isinstance(item, tuple):
                _run_reel(item[1])
            else:
                _run_one(item)
        finally:
            _q.task_done()


def outdated_ids() -> list[str]:
    out = []
    for row in db.list_all():
        if row["status"] != "done":
            continue
        try:
            res = json.loads((OUTPUT_DIR / row["id"] / "result.json").read_text(encoding="utf-8"))
            version = int(res.get("pipeline_version", 1))
        except (OSError, ValueError):
            version = 0
        if version < PIPELINE_VERSION:
            out.append(row["id"])
    return list(reversed(out))  # oldest first


def shutdown() -> None:
    """Called when the app closes: stop the running job and kill its ffmpeg processes."""
    with _state:
        _cancel.set()
        vid, kind = _current["vid"], _current["kind"]
    kill_active()
    if vid and kind == "main":
        db.update(vid, status="stopped", stage="Stopped (app was closed)", progress=0.0)


def _outdated_tracking() -> list[str]:
    """Videos tracked by an older tracker: re-track them so improvements reach existing videos."""
    out = []
    for row in db.list_all():
        if row["status"] != "done":
            continue
        d = OUTPUT_DIR / row["id"]
        tr = tracking.load(d)
        st = playbook.load(d)
        if tr and st.get("table") and tr.get("version") != tracking.TRACK_VERSION:
            out.append(row["id"])
    return out


def start() -> None:
    global _started
    if _started:
        return
    _started = True
    for vid in db.pending_ids():  # closing the app stops its jobs; they come back Stopped, never auto-resume
        db.update(vid, status="stopped", stage="Stopped (app was closed)", progress=0.0)
    for vid in outdated_ids():  # rebuild videos made by an older app version so they get new features
        log.info("Upgrading %s to pipeline v%s", vid, PIPELINE_VERSION)
        db.update(vid, status="queued", stage="Updating to latest version", progress=0.0)
        _q.put(vid)
    for vid in _outdated_tracking():  # ball tracker improved: re-track, after any video upgrades above
        log.info("Re-tracking the ball in %s with tracker v%s", vid, tracking.TRACK_VERSION)
        enqueue_reel(vid, {"kind": "track"})
    threading.Thread(target=_loop, name="rallix-worker", daemon=True).start()
