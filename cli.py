"""Headless use: python cli.py match.mp4 [-o outdir] [--min-hits 4] [--sensitivity 3.0]"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from app.config import DetectionSettings
from app.media import check_ffmpeg
from app.pipeline import process_video


def main() -> None:
    ap = argparse.ArgumentParser(description="Cut table tennis footage down to rallies.")
    ap.add_argument("video", type=Path)
    ap.add_argument("-o", "--out", type=Path)
    ap.add_argument("--sensitivity", type=float, help="hit_sensitivity (lower = more hits)")
    ap.add_argument("--min-hits", type=int)
    ap.add_argument("--max-gap", type=float, help="max_hit_gap seconds")
    ap.add_argument("--highlights", type=int, help="highlight_count")
    a = ap.parse_args()
    if err := check_ffmpeg():
        raise SystemExit(err)
    s = DetectionSettings.from_dict({"hit_sensitivity": a.sensitivity, "min_hits": a.min_hits,
                                     "max_hit_gap": a.max_gap, "highlight_count": a.highlights})
    out = a.out or a.video.with_name(a.video.stem + "_rallycut")
    res = process_video(a.video, out, s, lambda st, p: print(f"\r{p * 100:5.1f}%  {st:<40}", end="", flush=True))
    print()
    print(json.dumps(res["stats"], indent=2))
    print(f"Outputs in {out}")


if __name__ == "__main__":
    main()
