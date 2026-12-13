"""Paths and tunable detection settings."""
from __future__ import annotations

import os
from dataclasses import asdict, dataclass, fields
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("RALLIX_DATA") or os.environ.get("RALLYCUT_DATA") or ROOT / "data")
UPLOAD_DIR = DATA_DIR / "uploads"
OUTPUT_DIR = DATA_DIR / "outputs"
DB_PATH = DATA_DIR / "rallix.db"

FFMPEG = os.environ.get("FFMPEG_BIN", "ffmpeg")
FFPROBE = os.environ.get("FFPROBE_BIN", "ffprobe")

ALLOWED_EXT = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm", ".mts", ".m2ts", ".3gp"}

for d in (UPLOAD_DIR, OUTPUT_DIR):
    d.mkdir(parents=True, exist_ok=True)

# The app was called RallyCut before; keep existing videos by taking over the old database file.
_OLD_DB = DATA_DIR / "rallycut.db"
if _OLD_DB.exists() and not DB_PATH.exists():
    os.replace(_OLD_DB, DB_PATH)


@dataclass
class DetectionSettings:
    # --- audio hit detection ---
    hit_sensitivity: float = 3.0      # peak threshold in MADs above local median; lower = more hits
    min_hit_spacing: float = 0.12     # s; hits closer than this are merged
    max_hit_gap: float = 1.5          # s; a longer silence ends a rally
    min_hits: int = 4                 # hits (incl. table bounces) needed to call it a rally
    # --- motion ---
    motion_fps: float = 10.0
    motion_validate: bool = True      # drop audio rallies with a near-static scene (noise from other tables)
    motion_min_ratio: float = 0.35    # drop candidates whose motion < ratio x median candidate motion
    # --- segments ---
    pad_before: float = 2.0           # "seconds to add before serve"
    pad_after: float = 1.0            # "seconds to add after rally end"
    merge_gap: float = 1.0            # merge rallies separated by less than this (after padding)
    min_rally: float = 2.0            # s; shorter detections are treated as noise
    # --- rally selection (0 = off / all) ---
    keep_longer_than: float = 0.0
    keep_shorter_than: float = 0.0
    longest_n: int = 0
    shortest_n: int = 0
    # --- highlights ---
    highlight_from: str = "00:00:00"
    highlight_to: str = "59:59:59"
    highlight_break_gap: float = 45.0  # pick rallies followed by a break longer than this (game/set points)
    highlight_last_pad: float = 0.0    # extra seconds after the last highlight rally
    highlight_count: int = 10          # fallback: N longest if no rally precedes a long break
    # --- output ---
    max_clip_duration: float = 0.0     # split outputs into parts of at most this many seconds (0 = one file)
    separate_clips: bool = False       # also package each rally as its own file (zip)
    keep_4k: bool = False              # else downscale to max 1080p
    make_longform: bool = True         # 16:9 YouTube: rallies + highlights
    make_shorts: bool = True           # 9:16 Reels/Shorts from the highlights
    shorts_max: float = 60.0           # max seconds per short; longer reels are split into parts
    shorts_fit: str = "blur"           # blur (whole frame on blurred bg) | crop (fill, cuts edges)
    rotate: int = 0                    # rotate output clockwise: 0 | 90 | 180 | 270 (fix sideways phone footage)
    logo_position: str = "left-top"    # left-top | right-top | left-bottom | right-bottom
    crf: int = 23
    preset: str = "veryfast"

    @classmethod
    def from_dict(cls, d: dict | None) -> "DetectionSettings":
        d = d or {}
        names = {f.name: f.type for f in fields(cls)}
        clean = {}
        for k, v in d.items():
            if k in names and v is not None:
                default = getattr(cls, k)
                clean[k] = type(default)(v) if not isinstance(default, bool) else bool(v)
        return cls(**clean)

    def to_dict(self) -> dict:
        return asdict(self)


def hms_to_seconds(v: str | float) -> float:
    """'01:02:03' / '02:03' / '123.5' -> seconds."""
    if isinstance(v, (int, float)):
        return float(v)
    total = 0.0
    for part in str(v).strip().split(":"):
        total = total * 60 + float(part or 0)
    return total
