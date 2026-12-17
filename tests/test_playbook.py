"""Playbook: scoring rules, tag persistence, coaching and reel cutting. Run: python tests/test_playbook.py"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import playbook  # noqa: E402
from app.config import DetectionSettings  # noqa: E402
from app.media import probe  # noqa: E402
from app.pipeline import process_video  # noqa: E402
from tests.make_synthetic import main as make  # noqa: E402


def _fake_result(n: int) -> dict:
    rallies = [{"id": i + 1, "start": i * 20.0, "end": i * 20.0 + 8 + (i % 4) * 3, "duration": 8 + (i % 4) * 3,
                "hits": 6} for i in range(n)]
    return {"settings": DetectionSettings().to_dict(), "rallies": rallies,
            "source": {"duration": n * 20.0, "width": 1920, "height": 1080, "fps": 30, "has_audio": True}}


def test_scoring_and_serve_rules():
    res = _fake_result(26)
    st = playbook.default_state()
    # game 1: A wins 11-0; game 2 starts 0-0 with B serving first
    pts = {str(i + 1): {"w": "a", "how": "rally_win"} for i in range(11)}
    pts.update({str(12 + i): {"w": "b" if i % 2 else "a", "how": "rally_err"} for i in range(15)})
    st = playbook.apply_update(st, {"points": pts, "first_server": "a"}, res["rallies"])
    an = playbook.analyse(st, res)
    g = an["games"]
    assert g[0] == {"a": 11, "b": 0, "winner": "a", "done": True}, g
    rows = [p["score"] for p in an["points"]]
    assert [r["server"] for r in rows[:6]] == ["a", "a", "b", "b", "a", "a"]
    assert rows[11]["game"] == 2 and rows[11]["server"] == "b" and (rows[11]["a"], rows[11]["b"]) == (0, 0)
    assert an["progress"]["tagged"] == 26 and an["coach"]["a"]["ready"]


def test_deuce_serve_alternates_every_point():
    res = _fake_result(24)
    seq = ["a", "b"] * 10 + ["a", "b", "a", "a"]           # 10-10, 11-11, then A wins 13-11
    st = playbook.apply_update(playbook.default_state(), {"points": {str(i + 1): {"w": w} for i, w in enumerate(seq)}},
                               res["rallies"])
    an = playbook.analyse(st, res)
    servers = [p["score"]["server"] for p in an["points"][20:24]]
    assert servers == ["a", "b", "a", "b"], servers
    assert an["games"][0] == {"a": 13, "b": 11, "winner": "a", "done": True}


def test_tags_survive_redetection_and_skip():
    res = _fake_result(5)
    st = playbook.apply_update(playbook.default_state(),
                               {"points": {"2": {"w": "b", "how": "serve_win", "star": True}, "3": {"skip": True}},
                                "players": {"a": "  Agrim ", "b": ""}}, res["rallies"])
    assert st["players"] == {"a": "Agrim", "b": "Player B"}
    for r in res["rallies"]:                       # re-detected with different padding: tags must still attach
        r["start"] -= 1.0; r["end"] += 0.5
    tags = playbook.attach(st, res["rallies"])
    assert tags[1]["w"] == "b" and tags[1]["star"] and tags[2]["skip"] and tags[0] is None
    an = playbook.analyse(st, res)
    assert an["progress"]["skipped"] == 1
    assert [p["id"] for p in playbook.pick(an["points"], "starred")] == [2]


def test_coaching_flags_return_errors():
    res = _fake_result(12)
    pts = {str(i + 1): {"w": "a", "how": "return_err"} for i in range(6)}
    pts.update({str(7 + i): {"w": "b", "how": "rally_win"} for i in range(6)})
    st = playbook.apply_update(playbook.default_state(), {"points": pts, "players": {"a": "Agrim", "b": "Ravi"}},
                               res["rallies"])
    c = playbook.analyse(st, res)["coach"]
    assert any("return" in w["title"].lower() for w in c["b"]["work_on"]), c["b"]["work_on"]
    assert any("Ravi" in b["title"] for b in c["b"]["beat"]), c["b"]["beat"]  # how Agrim beats Ravi


def test_reel_with_overlay_long_and_short():
    with tempfile.TemporaryDirectory() as d:
        src, out = Path(d) / "match.mp4", Path(d) / "out"
        make(str(src))
        res = process_video(src, out, DetectionSettings.from_dict({"make_shorts": False}), lambda s, p: None)
        st = playbook.apply_update(playbook.default_state(),
                                   {"points": {"1": {"w": "a", "how": "third_win"}, "2": {"w": "b", "how": "rally_err"},
                                               "3": {"w": "a"}},
                                    "players": {"a": "Agrim O'Neil: 100%", "b": "Ravi"}}, res["rallies"])
        playbook.save(out, st)
        reel = playbook.make_reel(src, out, res, {"collection": "won_a", "long": True, "short": True, "overlay": True},
                                  lambda s, p: None)
        assert reel["count"] == 2, reel
        long_f, short_f = out / reel["files"]["long"][0], out / reel["files"]["short"][0]
        lp, sp = probe(long_f), probe(short_f)
        assert (lp.width, lp.height) == (640, 360) and (sp.width, sp.height) == (1080, 1920)
        assert abs(lp.duration - reel["seconds"]) < 1.5
        assert not (out / "playbook" / reel["id"] / "work").exists()
        assert playbook.load(out)["reels"][0]["id"] == reel["id"]
        assert playbook.delete_reel(out, reel["id"]) and not (out / "playbook" / reel["id"]).exists()


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn(); print("ok", name)
    print("OK")
