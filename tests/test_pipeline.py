"""End-to-end check on synthetic footage. Run: python -m pytest tests  (or python tests/test_pipeline.py)"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import DetectionSettings  # noqa: E402
from app.media import probe  # noqa: E402
from app.pipeline import process_video  # noqa: E402
from tests.make_synthetic import DECOY, RALLIES, main as make  # noqa: E402


def test_synthetic_end_to_end():
    with tempfile.TemporaryDirectory() as d:
        src = Path(d) / "match.mp4"
        make(str(src))
        res = process_video(src, Path(d) / "out", DetectionSettings(), lambda st, p: None)
        got = [(r["start"], r["end"]) for r in res["rallies"]]
        print(res["method"], got, res["notes"])
        assert len(got) == len(RALLIES), got
        for (a, b), (s, e) in zip(RALLIES, got):
            assert abs(s - (a - 2.0)) < 0.6 and abs(e - b) < 1.9, (a, b, s, e)
        assert all(not (s < DECOY[1] and e > DECOY[0]) for s, e in got), "decoy not rejected"
        out = probe(Path(d) / "out" / "rallies.mp4")
        assert abs(out.duration - res["stats"]["play_seconds"]) < 1.5
        assert (Path(d) / "out" / "highlights.mp4").exists()


def test_motion_fallback_without_audio():
    import subprocess
    from app.detectors import get_detector
    with tempfile.TemporaryDirectory() as d:
        src, mute = Path(d) / "m.mp4", Path(d) / "mute.mp4"
        make(str(src))
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-an", "-c", "copy", str(mute)], check=True)
        res = get_detector().detect(mute, probe(mute), DetectionSettings(), lambda st, p: None)
        assert res.method == "motion only" and res.confidence == "low"
        assert len(res.rallies) == len(RALLIES), [(r.start, r.end) for r in res.rallies]


def test_betterplay_options():
    import subprocess
    import zipfile
    with tempfile.TemporaryDirectory() as d:
        src, logo = Path(d) / "match.mp4", Path(d) / "logo.png"
        make(str(src))
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=red:s=200x100",
                        "-frames:v", "1", str(logo)], check=True)
        s = DetectionSettings.from_dict({"keep_shorter_than": 16, "highlight_break_gap": 8,
                                         "highlight_last_pad": 2, "max_clip_duration": 14,
                                         "separate_clips": True, "logo_position": "right-bottom"})
        res = process_video(src, Path(d) / "out", s, lambda st, p: None, logo=logo)
        sel = [r["id"] for r in res["rallies"] if r["selected"]]
        hl = [r["id"] for r in res["rallies"] if r["highlight"]]
        print(sel, hl, res["outputs"])
        assert sel == [1, 2]                      # rally 3 (~18 s) filtered by keep_shorter_than
        assert hl == [2]                          # only selected rally followed by a > 8 s break
        assert res["outputs"]["rallies"] == ["rallies_part1.mp4", "rallies_part2.mp4"]
        assert len(zipfile.ZipFile(Path(d) / "out" / "clips.zip").namelist()) == 2
        hl_dur = probe(Path(d) / "out" / "highlights.mp4").duration
        assert abs(hl_dur - (res["rallies"][1]["duration"] + 2)) < 0.6, hl_dur


if __name__ == "__main__":
    test_betterplay_options()
    test_synthetic_end_to_end()
    test_motion_fallback_without_audio()
    print("OK")
