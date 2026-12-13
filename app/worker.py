"""Single background worker: one video at a time (sized for a laptop)."""
from __future__ import annotations

import logging
import queue
import threading
import time
import traceback

from . import db
from .config import OUTPUT_DIR, UPLOAD_DIR, DetectionSettings
from .pipeline import LOGO_NAMES, process_video

log = logging.getLogger("rallycut.worker")
_q: "queue.Queue[str]" = queue.Queue()
_started = False


def enqueue(vid: str) -> None:
    _q.put(vid)


def _run_one(vid: str) -> None:
    row = db.get(vid)
    if row is None:
        return
    src = UPLOAD_DIR / vid / f"original{row['ext']}"
    db.update(vid, status="processing", stage="Starting", progress=0.0, error=None)
    last = [0.0]

    def progress(stage: str, p: float) -> None:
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
        log.error("Processing %s failed:\n%s", vid, traceback.format_exc())
        db.update(vid, status="failed", stage="Failed", error=str(e)[:1000])


def _loop() -> None:
    while True:
        vid = _q.get()
        try:
            _run_one(vid)
        finally:
            _q.task_done()


def start() -> None:
    global _started
    if _started:
        return
    _started = True
    for vid in db.pending_ids():  # resume work interrupted by a restart
        db.update(vid, status="queued", stage="Queued", progress=0.0)
        _q.put(vid)
    threading.Thread(target=_loop, name="rallycut-worker", daemon=True).start()
