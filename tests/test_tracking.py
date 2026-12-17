"""Ball tracking + effects: geometry, bounce/hit reading on a synthetic flight, and a reel with tracer and map.
Run: python tests/test_tracking.py"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import playbook, tracking  # noqa: E402
from app.config import DetectionSettings  # noqa: E402
from app.media import probe  # noqa: E402

W, H = 1920, 1080
# a table seen from the side: A's end on the left
TABLE = {"a": [[500 / W, 700 / H], [420 / W, 820 / H]], "b": [[1420 / W, 700 / H], [1500 / W, 820 / H]]}


def test_geometry_maps_corners_and_handedness():
    Hm, quad = tracking.geometry(TABLE, W, H)
    uv = tracking._to_table(Hm, quad)
    assert np.allclose(uv[:, 0], [0, 0, tracking.TL, tracking.TL], atol=0.5)
    centre = tracking._to_table(Hm, np.array([[960, 760]]))[0]
    assert abs(centre[0] - 137) < 15 and abs(centre[1] - 76) < 15
    # A stands at the left end looking right; their left is the far side (top of the screen) -> v small
    far = tracking._to_table(Hm, np.array([[960, 705]]))[0]
    assert far[1] < 20, far


def test_events_find_bounce_and_hit_on_synthetic_flight():
    Hm, quad = tracking.geometry(TABLE, W, H)
    # ball from A's end to B's half: falls to the table at x=1200 (frame 30), rises, then B hits it back
    pts = []
    for f in range(0, 30):
        pts.append((f, 600 + 20 * f, 560 + 0.2 * (f - 0) ** 2))      # falling towards y~740
    for f in range(30, 45):
        pts.append((f, 1200 + 14 * (f - 30), 740 - 9 * (f - 30) + 0.4 * (f - 30) ** 2))
    for f in range(45, 70):
        pts.append((f, 1410 - 22 * (f - 45), 640 + 0.15 * (f - 45) ** 2))
    a = np.array(pts, float)
    bounces, _ = tracking._events(a, Hm, quad, 1.0)
    assert len(bounces) >= 1 and abs(bounces[0]["f"] - 30) <= 2, bounces
    assert bounces[0]["u"] > tracking.HALF                          # on B's half
    hits, est = tracking._hits_and_estimates([a], bounces, Hm, quad, 1.0)
    assert hits and hits[0]["end"] == "b", hits


def test_physics_fit_finds_bounce_inside_a_gap():
    # a ball falling, bouncing at frame 20 (inside a 4-frame gap the camera missed), rising again
    f = np.array([q for q in range(0, 34) if not 18 <= q <= 21], float)
    y = np.where(f < 20, 500 + 9 * (f - 20) + 0.45 * (f - 20) ** 2, 500 - 7 * (f - 20) + 0.45 * (f - 20) ** 2)
    x = 300 + 15 * f
    seg = np.stack([f, x, y], 1) + np.random.default_rng(1).normal(0, 0.6, (len(f), 3)) * [0, 1, 1]
    b = tracking._find_bounce(seg, 1.0)
    assert b is not None and abs(b[0] - 20) < 1.0 and abs(b[2] - 500) < 4, b
    straight = np.stack([f, x, 400 + 0.3 * (f - 10) ** 2], 1)          # a flight with no bounce
    assert tracking._find_bounce(straight, 1.0) is None


def test_audio_offset_is_found():
    ev = [10, 40, 75, 100, 130, 162, 190, 220]
    onsets = np.array(ev, float) + 9.5                                   # sound ~160 ms late at 60 fps
    assert abs(tracking._audio_offset(ev, onsets, 60) - 9.5) <= 0.5
    assert tracking._audio_offset(ev, np.array([3.0, 500.0, 900.0, 1300.0, 1700.0, 2100.0]), 60) is None


def test_find_and_snap_table_on_a_drawn_table():
    import cv2
    img = np.full((540, 960, 3), (200, 200, 200), np.uint8)
    quad = np.array([[250, 330], [210, 420], [760, 420], [710, 330]], np.int32)   # A end left, B end right
    cv2.fillPoly(img, [quad], (170, 80, 40))                                       # blue (BGR)
    found = tracking.find_table(img)
    assert found is not None
    px = np.array(found) * [960, 540]
    for q in quad:
        assert np.min(np.hypot(*(px - q).T)) < 8, (q, px)
    rough = (quad + np.array([[9, -7], [-8, 6], [7, 8], [-6, -9]])).astype(float) / [960, 540]
    snapped = np.array(tracking.snap_table(img, [rough[0].tolist(), rough[1].tolist(), rough[3].tolist(),
                                                 rough[2].tolist()])) * [960, 540]
    target = quad[[0, 1, 3, 2]]
    assert np.max(np.hypot(*(snapped - target).T)) < 4, snapped


def test_bounce_fixes_apply_and_measure_accuracy():
    track = {"version": tracking.TRACK_VERSION, "fps": 30, "size": [W, H], "rotate": 0,
             "table": {"a": TABLE["a"], "b": TABLE["b"]},
             "rallies": [{"id": 1, "start": 0, "end": 5, "pts": [], "segs": [], "hits": [],
                          "bounces": [{"t": 1.0, "x": .5, "y": .66, "u": 200, "v": 70, "est": 0},
                                      {"t": 2.0, "x": .4, "y": .68, "u": 60, "v": 40, "est": 1}]}]}
    st = playbook.default_state()
    st = playbook.apply_update(st, {"bounce_edit": {"op": "del", "rid": 1, "t": 2.0}}, [])
    st = playbook.apply_update(st, {"bounce_edit": {"op": "add", "rid": 1, "t": 2.5, "x": 0.3, "y": 0.7}}, [])
    edited, acc = playbook.apply_edits(st, track)
    ts = [b["t"] for b in edited["rallies"][0]["bounces"]]
    assert ts == [1.0, 2.5] and edited["rallies"][0]["bounces"][1]["manual"] == 1
    assert acc["precision"] == 0.5 and acc["recall"] == 0.5
    st = playbook.apply_update(st, {"bounce_edit": {"op": "undel", "rid": 1, "t": 2.0}}, [])
    assert playbook.apply_edits(st, track)[1]["wrong"] == 0


def test_reel_with_tracer_and_map():
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        src, out = d / "m.mp4", d / "out"
        out.mkdir()
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=640x360:d=6:r=30",
                        "-f", "lavfi", "-i", "sine=f=400:d=6", "-c:v", "libx264", "-preset", "ultrafast",
                        "-c:a", "aac", "-shortest", str(src)], check=True)
        rallies = [{"id": 1, "start": 1.0, "end": 5.0, "duration": 4.0, "hits": 5}]
        result = {"settings": DetectionSettings().to_dict(), "rallies": rallies,
                  "source": {"duration": 6.0, "width": 640, "height": 360, "fps": 30, "has_audio": True}}
        st = playbook.apply_update(playbook.default_state(), {"table": {**TABLE, "rotate": 0},
                                                              "points": {"1": {"w": "a", "how": "rally_win"}}},
                                   rallies)
        playbook.save(out, st)
        pts = [[round(1 + i / 30, 3), round(0.2 + 0.6 * i / 90, 4), round(0.5 + 0.1 * np.sin(i / 9), 4)]
               for i in range(90)]
        track = {"version": tracking.TRACK_VERSION, "fps": 30, "size": [640, 360], "rotate": 0,
                 "table": {"a": st["table"]["a"], "b": st["table"]["b"]},
                 "rallies": [{"id": 1, "start": 1.0, "end": 5.0, "pts": pts, "segs": [[1.0, 4.0]],
                              "bounces": [{"t": 2.0, "x": 0.5, "y": 0.66, "u": 200.0, "v": 70.0, "est": 0},
                                          {"t": 3.0, "x": 0.4, "y": 0.68, "u": 60.0, "v": 40.0, "est": 1}],
                              "hits": [{"t": 2.4, "end": "b"}]}],
                 "stats": {"points": 90, "bounces": 2, "estimated": 1, "coverage": 0.75}}
        (out / "tracking.json").write_text(json.dumps(track))
        an = playbook.analyse(playbook.load(out), result, track)
        assert an["tracking"]["state"] == "ready", an["tracking"]
        assert [b["who"] for b in an["bounces"]] == ["a", "b"]
        assert an["points"][0]["shots"] == 2
        reel = playbook.make_reel(src, out, result, {"collection": "all", "long": True, "short": True,
                                                     "overlay": True, "tracer": True, "bounce_marks": True,
                                                     "mini_map": True}, lambda s, p: None)
        lp = probe(out / reel["files"]["long"][0])
        assert (lp.width, lp.height) == (640, 360) and abs(lp.duration - 4.0) < 0.3 and lp.has_audio
        assert set(reel["effects"]) == {"tracer", "bounce_marks", "mini_map"}
        # tracer drawn: the frame at 2.0 s (1.0 s into the reel) differs from the plain source there
        a = subprocess.run(["ffmpeg", "-v", "error", "-ss", "1.0", "-i", str(out / reel["files"]["long"][0]),
                            "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True).stdout
        b = subprocess.run(["ffmpeg", "-v", "error", "-ss", "2.0", "-i", str(src), "-frames:v", "1",
                            "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True).stdout
        diff = np.abs(np.frombuffer(a, np.uint8).astype(int) - np.frombuffer(b, np.uint8).astype(int))
        assert (diff > 60).mean() > 0.01, (diff > 60).mean()


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
    print("OK")
