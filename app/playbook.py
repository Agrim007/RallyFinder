"""Playbook: tag who won each point, get coaching for both players, and cut reels from the tags.

Everything lives in outputs/<vid>/playbook.json and outputs/<vid>/playbook/<reel>/, separate from the main
rally cut, so reprocessing a video never touches tags or reels. Tags are stored with their time span and
re-attached to rallies by overlap, so they survive re-detection with different padding.
"""
from __future__ import annotations

import json
import shutil
import statistics
import threading
import time
import uuid
from pathlib import Path

import numpy as np

from . import tracking
from .config import DetectionSettings
from .media import FFMPEG, ROTATE_VF, ProgressFn, _run, cfr_flag, pipe_frames, probe, reframe_clip
from .pipeline import write_outputs

ASSETS = Path(__file__).parent / "assets"
FONT = ASSETS / "rallix-bold.ttf"
_WIDTHS = json.loads((ASSETS / "rallix-bold.widths.json").read_text(encoding="utf-8"))["w"]
_io_lock = threading.Lock()

# How a point ended: the phase of the last shot, and whether it was a winner (by the point winner) or an error
# (by the player who lost the point). Rally = the 5th shot or later.
PHASES = ("serve", "return", "third", "rally")
PHASE_LABEL = {"serve": "Serve", "return": "Return", "third": "3rd ball", "rally": "Rally"}
HOWS = {f"{p}_{k}": {"phase": p, "kind": k,
                     "label": (f"{PHASE_LABEL[p]} winner" if k == "win" else
                               {"serve": "Serve fault", "return": "Missed return", "third": "Missed 3rd ball",
                                "rally": "Rally error"}[p])}
        for p in PHASES for k in ("win", "err")}

SOURCES = {
    "ttd-third": {"title": "Table Tennis Daily forum: positioning on the 3rd ball",
                  "url": "https://www.tabletennisdaily.com/forum/goto/post?id=569334"},
    "ttd-drills": {"title": "Table Tennis Daily forum: 3rd-ball drills",
                   "url": "https://www.tabletennisdaily.com/forum/goto/post?id=17568"},
    "ttd-tactics": {"title": "Table Tennis Daily forum: analysing tactics before, during and after a match",
                    "url": "https://www.tabletennisdaily.com/forum/goto/post?id=348125"},
    "ttd-receive": {"title": "Table Tennis Daily forum: everything about receiving",
                    "url": "https://www.tabletennisdaily.com/forum/posts/581816/"},
    "ttd-strategy": {"title": "Table Tennis Daily forum: strategy against two opponents",
                     "url": "https://www.tabletennisdaily.com/forum/goto/post?id=481809"},
    "hodges": {"title": "Larry Hodges: Tips of the Week",
               "url": "https://tabletenniscoaching.com/node/55"},
    "fullen": {"title": "Rowden Fullen: serve and receive",
               "url": "https://protabletennis.net/book/export/html/7"},
    "ttd-corners": {"title": "Table Tennis Daily forum: aim into the corners, not the middle",
                    "url": "https://www.tabletennisdaily.com/forum/goto/post?id=481803"},
}


# ---------------------------------------------------------------- storage

def _path(out_dir: Path) -> Path:
    return out_dir / "playbook.json"


def default_state() -> dict:
    return {"version": 1, "mode": "match", "players": {"a": "Player A", "b": "Player B"},
            "first_server": "a", "points": [], "reels": [],
            "table": None,            # {"a": [[x,y],[x,y]], "b": [...], "rotate": r}: corners clicked by the user
            "ball": "auto", "switch_ends": True,
            "bounce_edits": {"del": [], "add": []}}   # your corrections to tracked bounces


def load(out_dir: Path) -> dict:
    p = _path(out_dir)
    st = default_state()
    if p.exists():
        try:
            st.update(json.loads(p.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
    return st


def save(out_dir: Path, st: dict) -> None:
    with _io_lock:
        p = _path(out_dir)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, indent=1), encoding="utf-8")
        tmp.replace(p)


def _clean_name(s: str, fallback: str) -> str:
    s = " ".join(str(s or "").split())[:24]
    return s or fallback


def apply_update(st: dict, body: dict, rallies: list[dict]) -> dict:
    """Merge a client update. Tags arrive keyed by rally id and are stored with the rally's time span."""
    if body.get("mode") in ("match", "practice"):
        st["mode"] = body["mode"]
    if body.get("first_server") in ("a", "b"):
        st["first_server"] = body["first_server"]
    if body.get("ball") in ("auto", "white", "orange"):
        st["ball"] = body["ball"]
    if isinstance(body.get("switch_ends"), bool):
        st["switch_ends"] = body["switch_ends"]
    be = body.get("bounce_edit")
    if isinstance(be, dict):
        ed = st.setdefault("bounce_edits", {"del": [], "add": []})
        try:
            rid, t = int(be["rid"]), round(float(be["t"]), 3)
        except (KeyError, TypeError, ValueError):
            rid = t = None
        if rid is not None and be.get("op") == "del":
            if not any(a["rid"] == rid and abs(a["t"] - t) < 0.03 for a in ed["add"]):
                ed["del"].append([rid, t])
            ed["add"] = [a for a in ed["add"] if not (a["rid"] == rid and abs(a["t"] - t) < 0.03)]
        elif rid is not None and be.get("op") == "undel":
            ed["del"] = [d for d in ed["del"] if not (d[0] == rid and abs(d[1] - t) < 0.03)]
        elif rid is not None and be.get("op") == "add" and 0 <= float(be.get("x", -1)) <= 1 and 0 <= float(be.get("y", -1)) <= 1:
            ed["add"].append({"rid": rid, "t": t, "x": round(float(be["x"]), 4), "y": round(float(be["y"]), 4)})
        elif be.get("op") == "reset":
            st["bounce_edits"] = {"del": [], "add": []}
    if "table" in body:
        t = body["table"]
        if t is None:
            st["table"] = None
        elif tracking.valid_table(t):
            st["table"] = {"a": [[round(float(v), 5) for v in q] for q in t["a"]],
                           "b": [[round(float(v), 5) for v in q] for q in t["b"]],
                           "rotate": int(t.get("rotate", 0))}
    if isinstance(body.get("players"), dict):
        st["players"] = {k: _clean_name(body["players"].get(k), st["players"].get(k, f"Player {k.upper()}"))
                         for k in ("a", "b")}
    if isinstance(body.get("points"), dict):
        by_id = {r["id"]: r for r in rallies}
        kept = [p for p in st["points"] if _match(p, rallies) is None]  # tags whose rally no longer exists
        for rid, t in body["points"].items():
            r = by_id.get(int(rid))
            if r is None or not isinstance(t, dict):
                continue
            tag = {"w": t.get("w") if t.get("w") in ("a", "b") else None,
                   "how": t.get("how") if t.get("how") in HOWS else None,
                   "star": bool(t.get("star")), "skip": bool(t.get("skip")),
                   "note": str(t.get("note") or "")[:200]}
            if tag["skip"]:
                tag["w"] = tag["how"] = None
            if tag["w"] or tag["how"] or tag["star"] or tag["skip"] or tag["note"]:
                kept.append({"t0": r["start"], "t1": r["end"], **tag})
        st["points"] = sorted(kept, key=lambda p: p["t0"])
    return st


def _match(p: dict, rallies: list[dict]) -> int | None:
    """Index of the rally overlapping this stored tag the most (None if none overlaps)."""
    best, best_ov = None, 0.0
    for i, r in enumerate(rallies):
        ov = min(p["t1"], r["end"]) - max(p["t0"], r["start"])
        if ov > best_ov:
            best, best_ov = i, ov
    return best


def attach(st: dict, rallies: list[dict]) -> list[dict | None]:
    tags: list[dict | None] = [None] * len(rallies)
    for p in st["points"]:
        i = _match(p, rallies)
        if i is not None and tags[i] is None:
            tags[i] = {k: p.get(k) for k in ("w", "how", "star", "skip", "note")}
    return tags


# ---------------------------------------------------------------- scoring

def _other(x: str) -> str:
    return "b" if x == "a" else "a"


def score_match(st: dict, tags: list[dict | None]) -> dict:
    """Replay tagged points under table tennis rules: games to 11, win by 2; serve changes every 2 points and
    every point from 10-10; whoever served first in a game receives first in the next."""
    rows: list[dict | None] = [None] * len(tags)
    games: list[dict] = []
    a = b = 0
    first = st.get("first_server", "a")
    game_first = first
    gaps = 0
    seen_untagged = False
    for i, t in enumerate(tags):
        if t and t.get("skip"):
            continue
        if not t or not t.get("w"):
            seen_untagged = True
            continue
        if seen_untagged:
            gaps += 1
        played = a + b
        if a >= 10 and b >= 10:
            server = game_first if (played % 2 == 0) else _other(game_first)
        else:
            server = game_first if (played // 2) % 2 == 0 else _other(game_first)
        rows[i] = {"game": len(games) + 1, "a": a, "b": b, "server": server,
                   "pressure": (a >= 9 and b >= 9) or max(a, b) >= 10}
        if t["w"] == "a":
            a += 1
        else:
            b += 1
        rows[i]["after"] = [a, b]
        if (a >= 11 or b >= 11) and abs(a - b) >= 2:
            games.append({"a": a, "b": b, "winner": "a" if a > b else "b", "done": True})
            a = b = 0
            game_first = _other(game_first)
    if a or b:
        games.append({"a": a, "b": b, "winner": None, "done": False})
    return {"rows": rows, "games": games, "untagged_before_tags": gaps}


# ---------------------------------------------------------------- analysis

def _pct(n: int, d: int) -> int | None:
    return round(100 * n / d) if d else None


def _bucket(play: float) -> str:
    return "quick" if play <= 4 else ("long" if play > 9 else "medium")


BUCKET_LABEL = {"quick": "Quick (up to 4 s)", "medium": "Medium (4 to 9 s)", "long": "Long (over 9 s)"}


def _card(title: str, body: str, drill: str = "", src: str = "", evidence: str = "", score: float = 0) -> dict:
    return {"title": title, "body": body, "drill": drill, "source": src, "evidence": evidence, "_s": score}


def _top(cards: list[dict], n: int = 3) -> list[dict]:
    cards = sorted(cards, key=lambda c: -c["_s"])[:n]
    return [{k: v for k, v in c.items() if k != "_s"} for c in cards]


def analyse(st: dict, result: dict, track: dict | None = None) -> dict:
    s = DetectionSettings.from_dict(result.get("settings") or {})
    rallies = result["rallies"]
    tags = attach(st, rallies)
    names = st["players"]
    match_mode = st["mode"] == "match"
    sc = score_match(st, tags) if match_mode else {"rows": [None] * len(rallies), "games": [],
                                                    "untagged_before_tags": 0}
    pad = s.pad_before + s.pad_after
    play = [max(0.5, r["duration"] - pad) for r in rallies]

    points = []
    for i, r in enumerate(rallies):
        t = tags[i] or {}
        points.append({"id": r["id"], "start": r["start"], "end": r["end"], "duration": r["duration"],
                       "play": round(play[i], 1), "bucket": _bucket(play[i]), "hits": r.get("hits", 0),
                       "tag": tags[i], "score": sc["rows"][i]})

    counted = [p for p in points if not (p["tag"] or {}).get("skip")]
    tagged = [p for p in counted if (p["tag"] or {}).get("w")]

    # ---- per-player numbers
    pl = {}
    for me in ("a", "b"):
        op = _other(me)
        d = {"won": 0, "lost": 0, "winners": dict.fromkeys(PHASES, 0), "errors": dict.fromkeys(PHASES, 0),
             "gifted": dict.fromkeys(PHASES, 0), "serve_pts": 0, "serve_won": 0, "recv_pts": 0, "recv_won": 0,
             "bucket": {b: [0, 0] for b in ("quick", "medium", "long")}, "pressure": [0, 0], "best_run": 0}
        run = 0
        for p in tagged:
            t, won = p["tag"], p["tag"]["w"] == me
            d["won" if won else "lost"] += 1
            run = run + 1 if won else 0
            d["best_run"] = max(d["best_run"], run)
            h = HOWS.get(t.get("how") or "")
            if h:
                if won and h["kind"] == "win":
                    d["winners"][h["phase"]] += 1
                elif won and h["kind"] == "err":
                    d["gifted"][h["phase"]] += 1      # opponent's error handed me the point
                elif not won and h["kind"] == "err":
                    d["errors"][h["phase"]] += 1
            bk = d["bucket"][p["bucket"]]
            bk[0] += won; bk[1] += 1
            row = p["score"]
            if row:
                if row["server"] == me:
                    d["serve_pts"] += 1; d["serve_won"] += won
                else:
                    d["recv_pts"] += 1; d["recv_won"] += won
                if row["pressure"]:
                    d["pressure"][0] += won; d["pressure"][1] += 1
        d["total_winners"] = sum(d["winners"].values())
        d["total_errors"] = sum(d["errors"].values())
        d["serve_pct"] = _pct(d["serve_won"], d["serve_pts"])
        d["recv_pct"] = _pct(d["recv_won"], d["recv_pts"])
        d["games_won"] = sum(1 for g in sc["games"] if g["winner"] == me)
        pl[me] = d

    # ---- server-order sanity check: serve/return tags must agree with who the rules say served
    mismatch = 0
    for p in tagged:
        h, row = HOWS.get(p["tag"].get("how") or ""), p["score"]
        if not h or not row or h["phase"] not in ("serve", "return"):
            continue
        last_hitter = p["tag"]["w"] if h["kind"] == "win" else _other(p["tag"]["w"])
        expected = row["server"] if h["phase"] == "serve" else _other(row["server"])
        mismatch += last_hitter != expected

    coach = {me: _coach_player(me, pl, names, len(tagged)) for me in ("a", "b")}
    read = _match_read(points, counted, s, result)
    for p in points:
        p["lesson"] = _lesson(p, names)

    # ---- ball tracking: who hit each bounce, where balls landed, shots per point
    tr = track_status(st, result, track)
    bounces, placement = [], None
    if tr["state"] == "ready":
        track, acc = apply_edits(st, track)
        if acc:
            tr["accuracy"] = acc
        owners = bounce_owners(st, track, points)
        by_id = {p["id"]: p for p in points}
        for r in track["rallies"]:
            p = by_id.get(r["id"])
            if p is None or (p["tag"] or {}).get("skip"):
                continue
            if r["hits"] or r["bounces"]:
                p["shots"] = len(r["hits"]) + 1
            for i, b in enumerate(r["bounces"]):
                who, kind = owners[r["id"]][i]
                bounces.append({"rid": r["id"], "t": b["t"], "u": b["u"], "v": b["v"], "x": b["x"], "y": b["y"],
                                "est": b["est"], "manual": b.get("manual", 0), "who": who, "kind": kind})
        placement = _placement(bounces)
        for me in ("a", "b"):
            if coach[me]["ready"] or placement[me]["landed"] >= 8:
                _placement_cards(me, placement, names, coach)

    return {
        "points": points,
        "players": pl,
        "coach": coach,
        "match_read": read,
        "games": sc["games"],
        "progress": {"tagged": len(tagged), "counted": len(counted), "total": len(points),
                     "skipped": len(points) - len(counted), "gaps": sc["untagged_before_tags"],
                     "server_mismatch": mismatch},
        "hows": HOWS,
        "sources": SOURCES,
        "tracking": tr,
        "bounces": bounces,
        "placement": placement,
    }


def _coach_player(me: str, pl: dict, names: dict, n_tagged: int) -> dict:
    op = _other(me)
    P, O = names[me], names[op]
    d, o = pl[me], pl[op]
    if n_tagged < 4:
        return {"ready": False, "strengths": [], "work_on": [], "beat": []}

    work, beat, good = [], [], []
    err, win = d["errors"], d["winners"]
    te = max(d["total_errors"], 1)

    if err["serve"] >= 2:
        work.append(_card(
            "Stop giving away serves",
            f"{P} lost {err['serve']} point{'s' if err['serve'] > 1 else ''} to serve faults. The serve is the one "
            "shot you fully control, so a missed serve is a point lost without a rally.",
            "Before each session, 30 serves into a target zone. Add spin or speed only once 9 of 10 land.",
            "fullen", f"{err['serve']} serve faults", 5 + err["serve"]))
        beat.append(_card(
            f"Make {P} serve under pressure",
            f"{P}'s serve breaks down. Take your time before receiving and keep returns safe, so a fault stays "
            "likely and no cheap point goes back.",
            "", "fullen", f"{err['serve']} serve faults", 2 + err["serve"]))
    if err["return"] >= 2 and err["return"] / te >= 0.3:
        work.append(_card(
            "Read the serve before you choose the return",
            f"{err['return']} of {P}'s {d['total_errors']} errors came on the return. Watch the bat at contact, "
            "start from a ready position that leaves room to step back for a long serve, and aim the return at a "
            "safe target instead of going for a winner.",
            "Partner serves mixed spin from one spot. Return every ball to one zone, then add a second zone.",
            "ttd-receive", f"{err['return']} missed returns", 6 + err["return"]))
        beat.append(_card(
            f"Serve, serve, serve to {P}",
            f"{P} misses returns. Vary spin and length on serve, keep the same motion, and make {P} guess.",
            "", "hodges", f"{err['return']} missed returns", 5 + err["return"]))
    if err["third"] >= 2:
        work.append(_card(
            "Make the 3rd ball a pattern, not a gamble",
            f"{P} missed {err['third']} attacks right after serving. Open with spin before speed, and train one "
            "fixed serve-and-attack pattern until it is consistent before mixing it up.",
            "Serve short backspin, partner pushes to your backhand corner, you step round and open with the "
            "forehand. Do a bucket, then let the partner push anywhere.",
            "ttd-drills", f"{err['third']} missed 3rd balls", 5 + err["third"]))
        beat.append(_card(
            f"Deny {P} the easy 3rd ball",
            f"{P} rushes the attack after serving. Return short, or long and low into the corners, so the "
            "attack comes off a hard ball.",
            "", "ttd-third", f"{err['third']} missed 3rd balls", 4 + err["third"]))
    if err["rally"] >= 3 and err["rally"] / te >= 0.4:
        work.append(_card(
            "Play one more ball",
            f"Most of {P}'s errors ({err['rally']}) came once the rally was going. Lower the pace a notch, recover "
            "to the ready position after every shot and get the feet behind the ball.",
            "M/W footwork drill: one player plays every ball straight, the other plays everything diagonal. "
            "Swap after 3 minutes.",
            "ttd-third", f"{err['rally']} rally errors", 5 + err["rally"] / 2))
        beat.append(_card(
            f"Keep {P} in the rally",
            f"{P} misses once rallies get going. Keep the ball on the table, aim into the corners instead of the "
            "middle, and wait for the mistake.",
            "", "ttd-strategy", f"{err['rally']} rally errors", 4 + err["rally"] / 2))
    if d["serve_pts"] >= 6 and (d["serve_pct"] or 0) < 50:
        work.append(_card(
            "Turn your serve into an advantage",
            f"{P} won only {d['serve_pct']}% of points on their own serve. Use a set-up serve: one that comes back "
            "to a predictable place, so the 3rd ball is already planned.",
            "Pick one serve. Note where 10 returns land. Plan the attack for the most common one.",
            "ttd-tactics", f"{d['serve_won']}/{d['serve_pts']} won on serve", 6))
    if d["recv_pts"] >= 6 and (d["recv_pct"] or 0) < 35:
        work.append(_card(
            "Neutralise the receive",
            f"{P} won {d['recv_pct']}% when receiving. You don't have to win the point on the return, just stop "
            "giving the initiative away: short touch or a low, long push into a corner.",
            "Receive 20 serves aiming only at the deep corners. Count how many land.",
            "ttd-strategy", f"{d['recv_won']}/{d['recv_pts']} won on receive", 5))
    qb, lb = d["bucket"]["quick"], d["bucket"]["long"]
    if lb[1] >= 4 and lb[0] / lb[1] < 0.4:
        work.append(_card(
            "Win the long rallies",
            f"{P} won {lb[0]} of {lb[1]} long rallies. Stay close to the table instead of drifting back, and keep "
            "moving between shots.",
            "Two-point footwork (forehand corner, middle) for 60 s, rest 30 s, 5 rounds.",
            "ttd-strategy", f"{lb[0]}/{lb[1]} long rallies", 4))
        beat.append(_card(
            f"Drag {P} into long rallies",
            f"{P} fades once points run long. Prefer safe, spinny balls to winners and make every point last.",
            "", "ttd-strategy", f"{lb[0]}/{lb[1]} long rallies", 3))
    if qb[1] >= 5 and qb[0] / qb[1] < 0.4:
        work.append(_card(
            "The first three shots decide your points",
            f"{P} won {qb[0]} of {qb[1]} quick points. Spend more training time on serve, receive and the 3rd "
            "ball than on long rallies.",
            "", "hodges", f"{qb[0]}/{qb[1]} quick points", 4))
    pr = d["pressure"]
    if pr[1] >= 4 and pr[0] / pr[1] < 0.4:
        work.append(_card(
            "Same routine at 9-9 as at 3-3",
            f"{P} won {pr[0]} of {pr[1]} pressure points. Keep one routine between points: breathe, decide the "
            "serve, commit.",
            "", "fullen", f"{pr[0]}/{pr[1]} at 9-all or later", 3))

    # strengths, and the opponent's answer to them
    if win["serve"] >= 2:
        good.append(_card("Serve that wins points",
                          f"{P} won {win['serve']} points straight off the serve. Note which serve and keep it.",
                          src="fullen", evidence=f"{win['serve']} serve winners", score=win["serve"]))
        beat.append(_card(f"Take the sting out of {P}'s serve",
                          f"Stand so you can still step back for a long serve, watch {P}'s bat at contact and "
                          "return safe: short, or low and long into a corner.",
                          src="ttd-receive", evidence=f"{win['serve']} serve winners", score=3 + win["serve"]))
    if win["third"] >= 2:
        good.append(_card("3rd-ball attack works",
                          f"{win['third']} points ended on {P}'s first attack after serving.",
                          src="ttd-third", evidence=f"{win['third']} 3rd-ball winners", score=win["third"]))
    if win["return"] >= 2:
        good.append(_card("Attacking receive",
                          f"{P} won {win['return']} points directly on the return.",
                          src="hodges", evidence=f"{win['return']} return winners", score=win["return"]))
        beat.append(_card(f"Serve short and low to {P}",
                          f"{P} attacks loose serves. Keep serves short so they can't be flicked or looped.",
                          src="hodges", evidence=f"{win['return']} return winners", score=2 + win["return"]))
    if win["rally"] >= 3:
        good.append(_card("Strong in rallies",
                          f"{P} finished {win['rally']} points once the rally was going.",
                          src="ttd-strategy", evidence=f"{win['rally']} rally winners", score=win["rally"]))
        beat.append(_card(f"End points before {P} settles",
                          f"{P} is dangerous in long exchanges. Push for the attack earlier, ideally on the 3rd ball.",
                          src="ttd-third", evidence=f"{win['rally']} rally winners", score=2 + win["rally"] / 2))
    if lb[1] >= 4 and lb[0] / lb[1] >= 0.6:
        good.append(_card("Outlasts in long rallies",
                          f"{P} won {lb[0]} of {lb[1]} long rallies.",
                          src="ttd-strategy", evidence=f"{lb[0]}/{lb[1]} long rallies", score=lb[0]))
    gifted = sum(d["gifted"].values())
    if gifted >= 4 and d["total_winners"] <= gifted / 2:
        work.append(_card(
            "Add a finishing shot",
            f"{gifted} of {P}'s points came from {O}'s errors and only {d['total_winners']} from winners. "
            "Steady play works, but stronger players won't miss as often.",
            "Practise attacking the 4th and 5th ball from a block. Aim for spin and placement, not power.",
            "ttd-drills", f"{gifted} points from opponent errors", 3))

    if not work:
        work.append(_card("No clear leak yet",
                          f"Nothing stands out in {P}'s tagged points. Tag more points, or tag how each one ended, "
                          "for sharper advice.", score=0))
    return {"ready": True, "strengths": _top(good, 3), "work_on": _top(work, 3), "beat": _top(beat, 3)}


def _match_read(points: list[dict], counted: list[dict], s: DetectionSettings, result: dict) -> list[dict]:
    """Things the rally timings alone say, before any tagging."""
    cards = []
    if not counted:
        return []
    plays = [p["play"] for p in counted]
    med = statistics.median(plays)
    quick = sum(1 for x in plays if x <= 4) / len(plays)
    if quick >= 0.5:
        cards.append(_card(
            "Points are decided early",
            f"{round(quick * 100)}% of points lasted 4 s of play or less, so usually just a few shots. Serve, "
            "receive and the 3rd ball decide these matches, so put training time there first.",
            "Serve and 3rd-ball pattern, 15 min every session.", "hodges", f"median {med:.1f} s of play", 5))
    elif med >= 8:
        cards.append(_card(
            "Rallies are long",
            f"Typical points run {med:.0f} s of play. Consistency is there; the next step is finishing: "
            "attacking the 4th or 5th ball instead of waiting.",
            "Block-to-attack drill: 3 controlled balls, then the 4th is free.", "ttd-drills",
            f"median {med:.1f} s of play", 4))
    if len(counted) >= 9:
        third = len(counted) // 3
        early = statistics.median(plays[:third]); late = statistics.median(plays[-third:])
        if early > 0 and late < early * 0.75:
            cards.append(_card(
                "Points got shorter late on",
                f"Median point length dropped from {early:.1f} s to {late:.1f} s in the last third. That can be "
                "tiredness or a loss of focus: more unforced errors, less movement.",
                "Finish training with 10 min of footwork while tired, to make it hold up late in matches.",
                "ttd-third", f"{early:.1f} s to {late:.1f} s", 3))
        elif early > 0 and late > early * 1.3:
            cards.append(_card(
                "Rallies grew as the session went on",
                f"Points went from {early:.1f} s to {late:.1f} s. Both players settled in; in a match, a slow "
                "start costs points, so warm up properly first.", "", "hodges", f"{early:.1f} s to {late:.1f} s", 2))
    breaks = [counted[i + 1]["start"] - counted[i]["end"] for i in range(len(counted) - 1)]
    breaks = [b for b in breaks if b < 45]  # longer gaps are between games
    if len(breaks) >= 5:
        mb = statistics.median(breaks)
        if mb < 6:
            cards.append(_card(
                "Quick between points",
                f"About {mb:.0f} s between points. Taking a breath and deciding the next serve before stepping "
                "up usually means fewer careless errors.", "", "fullen", f"median {mb:.0f} s break", 2))
    longest = max(counted, key=lambda p: p["play"])
    cards.append(_card(
        "Longest rally to study",
        f"Point {longest['id']} lasted about {longest['play']:.0f} s of play. Watch it again: who was in position "
        "first, and what finally broke the rally?", "", "", f"point {longest['id']}", 1))
    return _top(cards, 4)


def _lesson(p: dict, names: dict) -> str:
    """One line per point for the list's lesson column."""
    t = p["tag"] or {}
    if t.get("skip"):
        return "Not counted"
    w, h = t.get("w"), HOWS.get(t.get("how") or "")
    if w and h:
        W, L = names[w], names[_other(w)]
        return {
            "serve_win": f"{W}'s serve won it. Remember which one.",
            "serve_err": f"{L} missed the serve: a free point.",
            "return_win": f"{W} attacked the serve. Was it too long or high?",
            "return_err": f"{L} misread the serve. Watch the bat at contact.",
            "third_win": f"{W}'s serve and 3rd ball worked as a pattern.",
            "third_err": f"{L} rushed the 3rd ball. Spin before speed.",
            "rally_win": f"{W} finished the rally. What opened the space?",
            "rally_err": f"{L} broke first. Footwork or shot choice?",
        }[t["how"]]
    if w:
        return f"Point to {names[w]}. Add how it ended for sharper advice."
    return {"quick": "Short point: watch the serve and the return.",
            "medium": "Who took the initiative first?",
            "long": "Long rally: who was in position first?"}[p["bucket"]]


# ---------------------------------------------------------------- tracking helpers

def apply_edits(st: dict, track: dict) -> tuple[dict, dict]:
    """The tracked data with your bounce corrections applied, plus how accurate the tracker was on the points
    you corrected (your corrections are the ground truth there)."""
    ed = st.get("bounce_edits") or {"del": [], "add": []}
    if not ed["del"] and not ed["add"]:
        return track, {}
    Hm, _ = tracking.geometry(track["table"], *track["size"])
    W, H = track["size"]
    rallies = []
    kept = removed = added = 0
    touched = {d[0] for d in ed["del"]} | {a["rid"] for a in ed["add"]}
    for r in track["rallies"]:
        dels = [d[1] for d in ed["del"] if d[0] == r["id"]]
        bs = []
        for b in r["bounces"]:
            gone = any(abs(b["t"] - t) < 0.03 for t in dels)
            if r["id"] in touched:
                removed += gone
                kept += not gone
            if not gone:
                bs.append(b)
        for a in ed["add"]:
            if a["rid"] != r["id"]:
                continue
            u, v = tracking._to_table(Hm, np.array([[a["x"] * W, a["y"] * H]]))[0]
            bs.append({"t": a["t"], "x": a["x"], "y": a["y"], "u": round(float(np.clip(u, 0, tracking.TL)), 1),
                       "v": round(float(np.clip(v, 0, tracking.TW)), 1), "est": 0, "manual": 1})
            added += 1
        rallies.append({**r, "bounces": sorted(bs, key=lambda b: b["t"])})
    acc = {"points_checked": len(touched), "right": kept, "wrong": removed, "missed": added,
           "precision": round(kept / max(1, kept + removed), 3), "recall": round(kept / max(1, kept + added), 3)}
    return {**track, "rallies": rallies}, acc


def track_status(st: dict, result: dict, track: dict | None) -> dict:
    rot = int((result.get("settings") or {}).get("rotate", 0))
    table = st.get("table")
    if not table:
        return {"state": "no_table", "rotate": rot}
    if table.get("rotate", 0) != rot:
        return {"state": "table_outdated", "rotate": rot}
    if not track:
        return {"state": "not_tracked", "rotate": rot}
    same_table = track.get("table", {}).get("a") == table["a"] and track.get("table", {}).get("b") == table["b"]
    if track.get("version") != tracking.TRACK_VERSION or track.get("rotate") != rot or not same_table:
        return {"state": "outdated", "rotate": rot}
    return {"state": "ready", "rotate": rot, "stats": track.get("stats", {}), "size": track.get("size")}


def bounce_owners(st: dict, track: dict, points: list[dict]) -> dict[int, list[tuple[str, str]]]:
    """(who hit it, kind) for every bounce. kind: serve_own (server's half), serve, shot.
    The table end clicked as "A" is player A's end in game 1; in a match players change ends every game."""
    games = {p["id"]: p["score"]["game"] for p in points if p.get("score")}
    last = 1
    game_of = {}
    for p in points:
        last = games.get(p["id"], last)
        game_of[p["id"]] = last
    swap_each = st.get("mode") == "match" and st.get("switch_ends", True)
    out = {}
    for r in track["rallies"]:
        swapped = swap_each and game_of.get(r["id"], 1) % 2 == 0
        at = (lambda end: _other(end) if swapped else end)      # player standing at a raw end
        B = r["bounces"]
        half = ["a" if b["u"] < tracking.HALF else "b" for b in B]
        res = []
        for i, b in enumerate(B):
            if i == 0 and len(B) > 1 and half[1] != half[0] and B[1]["t"] - b["t"] < 0.9:
                res.append((at(half[0]), "serve_own"))
            elif i == 1 and res and res[0][1] == "serve_own":
                res.append((res[0][0], "serve"))
            else:
                res.append((at(_other(half[i])), "shot"))
        out[r["id"]] = res
    return out


def _zone(b: dict) -> tuple[str, str]:
    """Depth and width of a bounce as seen by the receiver on that half."""
    d = abs(b["u"] - tracking.HALF)
    depth = "short" if d < 46 else ("mid" if d < 92 else "long")
    left = b["v"] if b["u"] < tracking.HALF else tracking.TW - b["v"]   # receiver's own left
    width = "left" if left < tracking.TW / 3 else ("middle" if left < 2 * tracking.TW / 3 else "right")
    return depth, width


def _placement(bounces: list[dict]) -> dict:
    out = {}
    for me in ("a", "b"):
        land = [b for b in bounces if b["who"] == me and b["kind"] != "serve_own"]
        serves = [b for b in land if b["kind"] == "serve"]
        grid = {f"{d}_{w}": 0 for d in ("short", "mid", "long") for w in ("left", "middle", "right")}
        for b in land:
            d, w = _zone(b)
            grid[f"{d}_{w}"] += 1
        sd = {"short": 0, "mid": 0, "long": 0}
        for b in serves:
            sd[_zone(b)[0]] += 1
        out[me] = {"landed": len(land), "seen": sum(1 for b in land if not b["est"]), "grid": grid,
                   "serves": len(serves), "serve_depth": sd}
    return out


def _placement_cards(me: str, placement: dict, names: dict, coach: dict) -> None:
    pm, op = placement[me], _other(me)
    P, O = names[me], names[op]
    n = pm["landed"]
    if n < 8:
        return
    g = pm["grid"]
    mid = sum(v for k, v in g.items() if k.endswith("_middle"))
    deep = sum(v for k, v in g.items() if k.startswith("long_"))
    corners = sum(g[f"{d}_{w}"] for d in ("short", "mid", "long") for w in ("left", "right"))
    c = coach[me]
    c.setdefault("work_on", []); c.setdefault("beat", []); c.setdefault("strengths", [])
    ev = f"{n} bounces tracked"
    if mid / n >= 0.45:
        c["work_on"].append({"title": "Aim for the corners", "body": f"{round(100 * mid / n)}% of {P}'s balls landed "
                             "in the middle third, where the opponent barely has to move. Wide balls into the corners "
                             "force footwork and weaker returns.",
                             "drill": "Partner blocks to one spot; you alternate wide forehand and wide backhand.",
                             "source": "ttd-corners", "evidence": ev})
        coach[op].setdefault("beat", []).append({
            "title": f"Expect {P}'s ball in the middle", "body": f"{P} mostly plays through the middle of the "
            "table. Stand ready for it and take the ball early.", "drill": "", "source": "ttd-corners",
            "evidence": ev})
    elif corners / n >= 0.6:
        c["strengths"].append({"title": "Finds the corners", "body": f"{round(100 * corners / n)}% of {P}'s balls "
                               "landed wide left or right.", "drill": "", "source": "ttd-corners", "evidence": ev})
    if deep / n < 0.25:
        c["work_on"].append({"title": "Play deeper", "body": f"Only {round(100 * deep / n)}% of {P}'s balls "
                             "landed in the last third of the table. Short, mid-table balls sit up for the opponent; "
                             "depth pushes them back.",
                             "drill": "Rally with a target sheet on the last 30 cm of each corner.",
                             "source": "hodges", "evidence": ev})
    sd, ns = pm["serve_depth"], pm["serves"]
    if ns >= 5:
        if sd["long"] / ns >= 0.7:
            c["work_on"].append({"title": "Mix in short serves", "body": f"{sd['long']} of {P}'s {ns} tracked serves "
                                 "went long. Long serves invite an attack; a short one keeps the receiver guessing.",
                                 "drill": "", "source": "hodges", "evidence": f"{ns} serves tracked"})
            coach[op]["beat"].append({"title": f"Attack {P}'s long serves", "body": f"{P} serves mostly long. Stay a "
                                      "step back and open with topspin on the return.", "drill": "",
                                      "source": "hodges", "evidence": f"{ns} serves tracked"})
        elif sd["short"] / ns >= 0.7:
            c["work_on"].append({"title": "Surprise with a long serve", "body": f"{P} served short {sd['short']} of {ns} "
                                 "times. A fast long serve now and then stops the receiver creeping in.",
                                 "drill": "", "source": "hodges", "evidence": f"{ns} serves tracked"})
    for k in ("work_on", "beat", "strengths"):
        c[k] = c[k][:4]


# ---------------------------------------------------------------- reels

COLLECTIONS = {
    "all": "All points",
    "won_a": "Points won by {a}", "won_b": "Points won by {b}",
    "winners_a": "{a}'s winners", "winners_b": "{b}'s winners",
    "errors_a": "{a}'s errors to fix", "errors_b": "{b}'s errors to fix",
    "long": "Longest rallies", "pressure": "Pressure points (9-all and game points)", "starred": "Starred points",
}


def collection_label(key: str, names: dict) -> str:
    return COLLECTIONS.get(key, key).format(**names)


def pick(points: list[dict], key: str) -> list[dict]:
    pts = [p for p in points if not (p["tag"] or {}).get("skip")]
    tag = lambda p: p["tag"] or {}  # noqa: E731
    how = lambda p: HOWS.get(tag(p).get("how") or "", {})  # noqa: E731
    if key == "all":
        tagged = [p for p in pts if tag(p).get("w")]
        return tagged or pts
    if key in ("won_a", "won_b"):
        return [p for p in pts if tag(p).get("w") == key[-1]]
    if key in ("winners_a", "winners_b"):
        return [p for p in pts if tag(p).get("w") == key[-1] and how(p).get("kind") == "win"]
    if key in ("errors_a", "errors_b"):
        return [p for p in pts if tag(p).get("w") == _other(key[-1]) and how(p).get("kind") == "err"]
    if key == "long":
        return sorted(sorted(pts, key=lambda p: -p["play"])[:10], key=lambda p: p["start"])
    if key == "pressure":
        return [p for p in pts if p["score"] and p["score"]["pressure"]]
    if key == "starred":
        return [p for p in pts if tag(p).get("star")]
    raise ValueError(f"Unknown collection '{key}'")


_DRAWTEXT: bool | None = None


def has_drawtext() -> bool:
    """The score bug needs ffmpeg built with libfreetype (standard in the gyan.dev / BtbN Windows builds)."""
    global _DRAWTEXT
    if _DRAWTEXT is None:
        try:
            _DRAWTEXT = " drawtext " in _run([FFMPEG, "-hide_banner", "-filters"]).stdout.decode(errors="ignore")
        except Exception:  # noqa: BLE001
            _DRAWTEXT = False
    return _DRAWTEXT


def _text_w(text: str, size: float) -> float:
    return sum(_WIDTHS.get(c, 0.6) for c in text) * size


def _out_dims(w: int, h: int, rotate: int) -> tuple[int, int]:
    if rotate in (90, 270):
        w, h = h, w
    k = min(1.0, 1080 / max(1, min(w, h)))
    return int(w * k) // 2 * 2, int(h * k) // 2 * 2


def _overlay(work: Path, idx: int, out_w: int, out_h: int, names: dict, p: dict, mode: str) -> str:
    """drawbox/drawtext chain for a score bug. Text goes through files so names need no escaping."""
    base = min(out_w, out_h)
    fs = max(16, round(base * 0.045))
    pad, m = round(fs * 0.45), round(base * 0.03)
    navy, lime, cream, ink, sky = "0x324E90", "0xCFD661", "0xFBFDD8", "0x1B2A55", "0x53A2C7"
    font = "fontfile=f.ttf:expansion=none"
    row = p["score"]
    if mode == "match" and row:
        lh = round(fs * 1.25)
        na, nb = names["a"], names["b"]
        dot = round(fs * 0.55)
        name_w = round(max(_text_w(na, fs), _text_w(nb, fs))) + dot
        sa, sb = str(row["a"]), str(row["b"])
        score_w = round(max(_text_w("88", fs), _text_w(sa, fs), _text_w(sb, fs)))
        bw1, bw2, bh = name_w + 2 * pad, score_w + 2 * pad, 2 * lh + pad
        x0, y0 = m, m
        lines = [(na, sa, y0 + pad // 2), (nb, sb, y0 + pad // 2 + lh)]
        f = [f"drawbox=x={x0}:y={y0}:w={bw1}:h={bh}:color={navy}@0.96:t=fill",
             f"drawbox=x={x0 + bw1}:y={y0}:w={bw2}:h={bh}:color={lime}@1:t=fill"]
        for k, (name, score, y) in enumerate(lines):
            (work / f"n{idx}_{k}.txt").write_text(name, encoding="utf-8")
            (work / f"s{idx}_{k}.txt").write_text(score, encoding="utf-8")
            ty = y + round((lh - fs) / 2)
            f.append(f"drawtext={font}:textfile=n{idx}_{k}.txt:x={x0 + pad + dot}:y={ty}:fontsize={fs}:fontcolor={cream}")
            f.append(f"drawtext={font}:textfile=s{idx}_{k}.txt:x={x0 + bw1 + bw2 - pad - round(_text_w(score, fs))}"
                     f":y={ty}:fontsize={fs}:fontcolor={ink}")
            f.append(f"drawbox=x={x0}:y={y}:w={max(4, round(fs * 0.16))}:h={lh}:color={sky if k == 0 else lime}@1:t=fill")
            if row["server"] == "ab"[k]:      # server: a small ball before the name
                d = max(6, round(fs * 0.28))
                f.append(f"drawbox=x={x0 + pad}:y={y + (lh - d) // 2}:w={d}:h={d}:color={cream}@1:t=fill")
        return ",".join(f)
    label = f"Point {p['id']}"
    (work / f"n{idx}_0.txt").write_text(label, encoding="utf-8")
    bw, bh = round(_text_w(label, fs)) + 2 * pad, round(fs * 1.25) + pad
    return (f"drawbox=x={m}:y={m}:w={bw}:h={bh}:color={navy}@0.96:t=fill,"
            f"drawtext={font}:textfile=n{idx}_0.txt:x={m + pad}:y={m + (bh - fs) // 2}:fontsize={fs}:fontcolor={cream}")


def _cut(src: Path, dst: Path, start: float, end: float, has_audio: bool, s: DetectionSettings, vf_extra: str,
         work: Path) -> None:
    rot = ROTATE_VF.get(s.rotate, "")
    scale = rot + "scale='if(gt(iw,ih),-2,min(1080,trunc(iw/2)*2))':'if(gt(iw,ih),min(1080,trunc(ih/2)*2),-2)'"
    vf = scale + ("," + vf_extra if vf_extra else "") + ",format=yuv420p"
    cmd = [FFMPEG, "-y", "-v", "error", "-ss", f"{start:.3f}", "-t", f"{end - start:.3f}", "-i", str(src.resolve()),
           "-map", "0:v:0", "-vf", vf, "-c:v", "libx264", "-preset", s.preset, "-crf", str(s.crf),
           "-pix_fmt", "yuv420p", *cfr_flag()]
    if has_audio:
        cmd += ["-map", "0:a:0", "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2"]
    cmd += ["-movflags", "+faststart", str(dst.resolve())]
    _run(cmd, cwd=work)


def _cut_fx(src: Path, dst: Path, start: float, end: float, has_audio: bool, s: DetectionSettings, vf_extra: str,
            work: Path, out_w: int, out_h: int, fps: int, fx, progress_tick) -> None:
    """Like _cut, but every frame passes through `fx.draw` (tracer, bounce marks, mini map) on its way."""
    dur = end - start
    dec = [FFMPEG, "-v", "error", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", str(src.resolve()), "-an",
           "-vf", f"{ROTATE_VF.get(s.rotate, '')}fps={fps},scale={out_w}:{out_h},format=bgr24",
           "-f", "rawvideo", "-"]
    enc = [FFMPEG, "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{out_w}x{out_h}",
           "-r", str(fps), "-i", "-"]
    if has_audio:
        enc += ["-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", str(src.resolve())]
    enc += ["-map", "0:v", "-vf", (vf_extra + "," if vf_extra else "") + "format=yuv420p",
            "-c:v", "libx264", "-preset", s.preset, "-crf", str(s.crf), "-pix_fmt", "yuv420p", *cfr_flag()]
    if has_audio:
        enc += ["-map", "1:a:0", "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2", "-shortest"]
    enc += ["-movflags", "+faststart", str(dst.resolve())]

    def draw(frame, i):
        fx.draw(frame, start + i / fps)
        if i % 30 == 0:
            progress_tick(i / fps / max(dur, 0.1))

    pipe_frames(dec, enc, out_w, out_h, draw, cwd=work)


def make_reel(src: Path, out_dir: Path, result: dict, spec: dict, progress: ProgressFn) -> dict:
    """Cut a reel from tagged points: 16:9 long-form and/or 9:16 shorts, optionally with names and score,
    the ball tracer, bounce marks and a mini bounce map."""
    st = load(out_dir)
    track = tracking.load(out_dir)
    an = analyse(st, result, track)
    key = spec.get("collection", "all")
    chosen = pick(an["points"], key)
    if not chosen:
        raise ValueError("No points match this reel. Tag some points first.")
    s = DetectionSettings.from_dict(result.get("settings") or {})
    want_long, want_short = bool(spec.get("long", True)), bool(spec.get("short", False))
    if not (want_long or want_short):
        want_long = True
    overlay = bool(spec.get("overlay", True)) and has_drawtext()  # no freetype: reel without the score bug
    info = probe(src)
    out_w, out_h = _out_dims(info.width, info.height, s.rotate)
    fx_opts = {k: bool(spec.get(k)) for k in ("tracer", "bounce_marks", "mini_map")}
    fx = None
    if any(fx_opts.values()):
        if an["tracking"]["state"] == "ready":
            track, _ = apply_edits(st, track)
        if an["tracking"]["state"] != "ready":
            raise ValueError("Track the ball first (Playbook, Ball tracking) to add the tracer or bounce map.")
        from .render import Effects
        owners = bounce_owners(st, track, an["points"])
        wanted = {p["id"] for p in chosen}
        fx = Effects([r for r in track["rallies"] if r["id"] in wanted],
                     {**fx_opts, "tracer_color": spec.get("tracer_color"), "tracer_length": spec.get("tracer_length"),
                      "map_corner": spec.get("map_corner") or "right-top", "score_on": overlay},
                     out_w, out_h, lambda rid_, i: owners.get(rid_, [])[i][0] if i < len(owners.get(rid_, [])) else "")

    rid = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
    rdir = out_dir / "playbook" / rid
    work = rdir / "work"
    work.mkdir(parents=True)
    try:
        if overlay:
            shutil.copyfile(FONT, work / "f.ttf")
        clips: list[tuple[Path, float]] = []
        for n, p in enumerate(chosen):
            progress(f"Cutting point {n + 1}/{len(chosen)}", 0.7 * n / len(chosen))
            dst = work / f"p{n:04d}.mp4"
            vf = _overlay(work, n, out_w, out_h, st["players"], p, st["mode"]) if overlay else ""
            if fx is not None:
                _cut_fx(src, dst, p["start"], p["end"], info.has_audio, s, vf, work, out_w, out_h,
                        int(track["fps"]), fx,
                        lambda q, n=n: progress(f"Drawing point {n + 1}/{len(chosen)}", 0.7 * (n + q) / len(chosen)))
            else:
                _cut(src, dst, p["start"], p["end"], info.has_audio, s, vf, work)
            clips.append((dst, p["end"] - p["start"]))
        files: dict[str, list[str]] = {}
        landscape = out_w >= out_h
        if want_long:
            progress("Building long-form video", 0.72)
            items = clips
            if not landscape:
                items = []
                for c, d in clips:
                    f169 = c.with_name(c.stem + "_16x9.mp4")
                    reframe_clip(c, f169, 1920, 1080, "blur", info.has_audio, s.crf, s.preset)
                    items.append((f169, d))
            files["long"] = [f"playbook/{rid}/{f}" for f in write_outputs("long", items, rdir, s.max_clip_duration)]
        if want_short:
            vert = []
            for n, (c, d) in enumerate(clips):
                progress(f"Making short clip {n + 1}/{len(clips)}", 0.75 + 0.2 * n / len(clips))
                start = max(0.0, d - s.shorts_max) if s.shorts_max > 0 else 0.0
                v = c.with_name(c.stem + "_9x16.mp4")
                reframe_clip(c, v, 1080, 1920, s.shorts_fit, info.has_audio, s.crf, s.preset,
                             start=start, duration=d - start if start else None)
                vert.append((v, d - start))
            files["short"] = [f"playbook/{rid}/{f}" for f in write_outputs("short", vert, rdir, s.shorts_max)]
        progress("Finishing", 0.98)
    except BaseException:
        shutil.rmtree(rdir, ignore_errors=True)
        raise
    shutil.rmtree(work, ignore_errors=True)
    title = " ".join(str(spec.get("title") or "").split())[:60]
    reel = {"id": rid, "collection": key, "title": title, "label": collection_label(key, st["players"]), "count": len(chosen),
            "effects": [k for k, v in fx_opts.items() if v],
            "seconds": round(sum(p["end"] - p["start"] for p in chosen), 1), "overlay": overlay,
            "files": files, "created": time.time()}
    st = load(out_dir)  # re-read: the user may have tagged more while this ran
    st["reels"] = [reel] + st.get("reels", [])
    save(out_dir, st)
    progress("Done", 1.0)
    return reel


def delete_reel(out_dir: Path, rid: str) -> bool:
    st = load(out_dir)
    before = len(st["reels"])
    st["reels"] = [r for r in st["reels"] if r["id"] != rid]
    if len(st["reels"]) == before:
        return False
    save(out_dir, st)
    if rid and "/" not in rid and "\\" not in rid and ".." not in rid:
        shutil.rmtree(out_dir / "playbook" / rid, ignore_errors=True)
    return True
