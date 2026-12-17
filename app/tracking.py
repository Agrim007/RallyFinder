"""Ball tracking from one fixed phone camera: the ball tracer path and where each ball bounced.

Classic computer vision, no GPU or trained model:
1. three-frame differencing finds small, bright, moving blobs near the table (the ball is white or orange);
2. spots that light up all the time (players' bodies, flickering edges) are suppressed;
3. a tracker keeps paths that move fast and smoothly, extends them with fainter detections, cleans outliers
   against a local curve fit and joins the pieces;
4. a bounce is where the path turns from falling to rising over the table; a hit is where it turns back along
   the table. The four table corners the user clicked map bounces onto a top-down 274 x 152.5 cm table.
Bounces the camera missed are estimated from the path and marked `est`.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import cv2
import numpy as np

from .media import FFMPEG, ROTATE_VF, ProgressFn, _stream, probe

TRACK_VERSION = 2
TL, TW = 274.0, 152.5          # table length / width in cm
HALF = TL / 2


# ---------------------------------------------------------------- geometry

def _cross(o, p, q):
    return (p[0] - o[0]) * (q[1] - o[1]) - (p[1] - o[1]) * (q[0] - o[0])


def _intersects(p1, p2, p3, p4) -> bool:
    return _cross(p1, p2, p3) * _cross(p1, p2, p4) < 0 and _cross(p3, p4, p1) * _cross(p3, p4, p2) < 0


def geometry(table: dict, W: int, H: int) -> tuple[np.ndarray, np.ndarray]:
    """table = {"a": [[x,y],[x,y]], "b": [[x,y],[x,y]]}, normalised upright-frame coords of the two corners at
    each end ("a" = player A's end in game 1). Returns (homography image px -> table cm, quad in px).
    u runs 0 (A's end) to 274 (B's end); v runs 0 to 152.5 left to right as seen by player A."""
    a1, a2 = [(p[0] * W, p[1] * H) for p in table["a"]]
    b1, b2 = [(p[0] * W, p[1] * H) for p in table["b"]]
    if _intersects(a1, b1, a2, b2):        # A1-B1 and A2-B2 must be the long sides
        b1, b2 = b2, b1
    quad = np.float32([a1, a2, b2, b1])
    # the camera looks down on the table, so screen orientation matches the top view (y axis flipped)
    area = 0.5 * sum(quad[i][0] * quad[(i + 1) % 4][1] - quad[(i + 1) % 4][0] * quad[i][1] for i in range(4))
    dst = np.float32([[0, 0], [0, TW], [TL, TW], [TL, 0]]) if area < 0 else \
        np.float32([[0, TW], [0, 0], [TL, 0], [TL, TW]])
    return cv2.getPerspectiveTransform(quad, dst), quad


def valid_table(table) -> bool:
    try:
        pts = [*table["a"], *table["b"]]
        return len(pts) == 4 and all(len(p) == 2 and 0 <= p[0] <= 1 and 0 <= p[1] <= 1 for p in pts)
    except (KeyError, TypeError):
        return False


def upright_size(src: Path, rotate: int) -> tuple[int, int, float]:
    info = probe(src)
    w, h = info.width, info.height
    if rotate in (90, 270):
        w, h = h, w
    return w, h, info.fps


def _to_table(Hm: np.ndarray, pts: np.ndarray) -> np.ndarray:
    return cv2.perspectiveTransform(pts.reshape(-1, 1, 2).astype(np.float32), Hm).reshape(-1, 2)


# ---------------------------------------------------------------- finding the table in a frame

def _surface_mask(img: np.ndarray, hsv_ref: np.ndarray | None = None) -> np.ndarray:
    """Pixels that look like the playing surface: the reference colour if given, else saturated blue/green."""
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    if hsv_ref is not None:
        h, s_, v = (float(c) for c in hsv_ref)
        dh = np.minimum(np.abs(hsv[..., 0].astype(np.int16) - h), 180 - np.abs(hsv[..., 0].astype(np.int16) - h))
        m = (dh < 14) & (hsv[..., 1] > max(40, s_ * 0.45)) & (hsv[..., 2] > max(30, v * 0.35))
    else:
        blue = (hsv[..., 0] >= 90) & (hsv[..., 0] <= 130) & (hsv[..., 1] > 90) & (hsv[..., 2] > 50)
        green = (hsv[..., 0] >= 40) & (hsv[..., 0] < 90) & (hsv[..., 1] > 70) & (hsv[..., 2] > 40)
        m = blue if blue.sum() >= green.sum() else green
    m = m.astype(np.uint8) * 255
    r = max(3, img.shape[1] // 120)
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (2 * r + 1, 2 * r + 1)))
    return cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))


def _quad_from_contour(c: np.ndarray) -> np.ndarray | None:
    hull = cv2.convexHull(c)
    peri = cv2.arcLength(hull, True)
    for eps in np.linspace(0.01, 0.08, 15):
        q = cv2.approxPolyDP(hull, eps * peri, True)
        if len(q) == 4:
            return q.reshape(4, 2).astype(np.float32)
    return None


def find_table(img: np.ndarray) -> list[list[float]] | None:
    """Best guess at the 4 table corners (normalised) in an upright frame: the largest blue/green slab."""
    H, W = img.shape[:2]
    m = _surface_mask(img)
    cs, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    cs = [c for c in cs if cv2.contourArea(c) > 0.004 * W * H]
    if not cs:
        return None
    q = _quad_from_contour(max(cs, key=cv2.contourArea))
    if q is None:
        return None
    # order around the outline, then pair: the two edges that look shorter on screen are taken as the ends
    ctr = q.mean(0)
    q = q[np.argsort(np.arctan2(q[:, 1] - ctr[1], q[:, 0] - ctr[0]))]
    e = [np.hypot(*(q[(i + 1) % 4] - q[i])) for i in range(4)]
    if e[0] + e[2] < e[1] + e[3]:          # edges 0 and 2 are the ends
        ends = [[q[0], q[1]], [q[2], q[3]]]
    else:
        ends = [[q[1], q[2]], [q[3], q[0]]]
    return [[float(p[0]) / W, float(p[1]) / H] for p in (*ends[0], *ends[1])]


def snap_table(img: np.ndarray, pts: list[list[float]]) -> list[list[float]] | None:
    """Refine 4 rough corner clicks (normalised, order A1 A2 B1 B2) onto the real table edges: fit a line to
    the surface outline along each side and intersect neighbouring lines. Corners that would move far stay put."""
    H, W = img.shape[:2]
    P = np.float32([[p[0] * W, p[1] * H] for p in pts])
    a1, a2, b1, b2 = P
    if _intersects(a1, b1, a2, b2):
        b1, b2 = b2, b1
    quad = np.float32([a1, a2, b2, b1])
    inner = quad.mean(0) + (quad - quad.mean(0)) * 0.6
    poly_mask = np.zeros((H, W), np.uint8)
    cv2.fillPoly(poly_mask, [inner.astype(np.int32)], 255)
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    ref = np.median(hsv[poly_mask > 0], axis=0) if (poly_mask > 0).sum() > 50 else None
    if ref is None or ref[1] < 40:
        return None
    m = _surface_mask(img, ref)
    cs, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    if not cs:
        return None
    ctr = tuple(float(v) for v in quad.mean(0))
    cs = [c for c in cs if cv2.pointPolygonTest(c, ctr, False) >= 0] or [max(cs, key=cv2.contourArea)]
    pts_c = cs[0].reshape(-1, 2).astype(np.float32)
    diag = float(np.hypot(W, H))
    lines = []
    for i in range(4):
        p, q = quad[i], quad[(i + 1) % 4]
        d = q - p
        L = float(np.hypot(*d))
        nrm = np.array([-d[1], d[0]]) / max(L, 1e-6)
        rel = pts_c - p
        along = rel @ (d / max(L, 1e-6))
        dist = np.abs(rel @ nrm)
        sel = pts_c[(dist < 0.03 * diag) & (along > 0.12 * L) & (along < 0.88 * L)]
        if len(sel) < 10:
            lines.append(None)
            continue
        vx, vy, x0, y0 = cv2.fitLine(sel, cv2.DIST_HUBER, 0, 0.01, 0.01).flatten()
        lines.append((np.array([x0, y0]), np.array([vx, vy])))
    out = quad.copy()
    for i in range(4):                       # corner i sits between side i-1 and side i
        l1, l2 = lines[i - 1], lines[i]
        if l1 is None or l2 is None:
            continue
        A = np.array([l1[1], -l2[1]]).T
        if abs(np.linalg.det(A)) < 1e-6:
            continue
        t = np.linalg.solve(A, l2[0] - l1[0])
        c = l1[0] + t[0] * l1[1]
        if np.hypot(*(c - quad[i])) < 0.04 * diag:
            out[i] = c
    a1, a2, b2, b1 = out
    # hand back in the caller's order (A1, A2, B1, B2), B pair as they clicked it
    res = [a1, a2, b1, b2] if not _intersects(P[0], P[2], P[1], P[3]) else [a1, a2, b2, b1]
    return [[float(p[0]) / W, float(p[1]) / H] for p in res]


# ---------------------------------------------------------------- detection

class _Detector:
    def __init__(self, k: float, ball: str):
        self.k, self.ball = k, ball
        self.amin, self.amax = max(2, int(4 * k * k)), int(260 * k * k)
        self.dmax = int(40 * k)
        self.faint = True

    def _components(self, d1, d2, thr):
        m = cv2.bitwise_and(cv2.threshold(d1, thr, 255, cv2.THRESH_BINARY)[1],
                            cv2.threshold(d2, thr, 255, cv2.THRESH_BINARY)[1])
        return cv2.connectedComponentsWithStats(m, connectivity=8)

    def _colour(self, g1, c1, x, y, w, h):
        patch = g1[y:y + h, x:x + w]
        j = np.unravel_index(int(np.argmax(patch)), patch.shape)
        bb, gg, rr = (int(v) for v in c1[y + j[0], x + j[1]])
        mx, mn = max(bb, gg, rr), min(bb, gg, rr)
        return bb, gg, rr, mx, 0 if mx == 0 else int(255 * (mx - mn) / mx)

    def candidates(self, g2, g1, g0, c1) -> tuple[list[list[float]], float]:
        """g2, g1, g0: gray frames t-2, t-1, t; c1: colour frame t-1. Candidates are positions at t-1:
        [x, y, area, near_big_motion, strong]. A strict pass finds clear, bright movers (strong ones seed
        tracks); a faint pass adds low-contrast movers that may only extend a track predicting the ball there."""
        d1, d2 = cv2.absdiff(g1, g2), cv2.absdiff(g0, g1)
        n, lab, st, cen = self._components(d1, d2, 18)
        if n <= 1:
            return [], 0.0
        frac = float(st[1:, 4].sum()) / (g1.shape[0] * g1.shape[1])
        big = None
        big_ids = np.nonzero(st[1:, 4] > self.amax)[0] + 1
        if len(big_ids):
            big = np.isin(lab, big_ids).astype(np.uint8)
            r = max(3, int(12 * self.k))
            big = cv2.dilate(big, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1)))
        out = []
        for i in range(1, n):
            x, y, w, h, a = st[i]
            if a < self.amin or a > self.amax or max(w, h) > self.dmax:
                continue
            bb, gg, rr, val, sat = self._colour(g1, c1, x, y, w, h)
            white = val >= 170 and sat < 90
            orange = rr > 150 and rr > gg + 25 and gg > bb + 10 and sat > 90
            ok = white if self.ball == "white" else orange if self.ball == "orange" else (white or orange)
            if not ok:
                continue
            cx, cy = cen[i]
            near = int(big is not None and big[int(cy), int(cx)] > 0)
            strong_w, strong_o = val >= 185 and sat < 80, orange and rr > 180 and sat > 110
            strong = strong_w if self.ball == "white" else strong_o if self.ball == "orange" else (strong_w or strong_o)
            out.append([float(cx), float(cy), int(a), near, int(strong)])
        # faint pass: lower motion threshold and looser colour, never a seed
        if not self.faint:
            return out, frac
        n2, _, st2, cen2 = self._components(d1, d2, 10)
        have = [(c[0], c[1]) for c in out]
        for i in range(1, n2):
            x, y, w, h, a = st2[i]
            if a < self.amin or a > self.amax or max(w, h) > self.dmax:
                continue
            cx, cy = cen2[i]
            if any(abs(cx - hx) < 4 and abs(cy - hy) < 4 for hx, hy in have):
                continue
            bb, gg, rr, val, sat = self._colour(g1, c1, x, y, w, h)
            white = val >= 135 and sat < 110
            orange = rr > 130 and rr > gg + 20 and gg > bb + 5 and sat > 80
            ok = white if self.ball == "white" else orange if self.ball == "orange" else (white or orange)
            if ok:
                near = int(big is not None and big[int(cy), int(cx)] > 0)
                out.append([float(cx), float(cy), int(a), near, 0])
        return out, frac


# ---------------------------------------------------------------- tracking

def _seeds(C: list[list[list[float]]], shape: tuple[int, int], k: float) -> list[list[list[float]]]:
    """Strong, isolated candidates outside spots that light up all the time."""
    h, w = shape
    cell = 8
    cnt = np.zeros((h // cell + 1, w // cell + 1), np.float32)
    good = [[c for c in cs if c[4] and not c[3]] for cs in C]
    for cs in good:
        for c in cs:
            cnt[int(c[1]) // cell, int(c[0]) // cell] += 1
    s = 1.5
    cnt = cv2.GaussianBlur(cnt, (0, 0), s) * 2 * math.pi * s * s / max(1, len(C))
    return [[c for c in cs if cnt[int(c[1]) // cell, int(c[0]) // cell] < 0.06] for cs in good]


def _velocity(pts: list[tuple], back: bool) -> tuple[float, float, float, float, float]:
    a = np.array(pts[:5] if back else pts[-5:], float)
    f1, x1, y1 = a[0] if back else a[-1]
    if len(a) >= 3:
        tt = a[:, 0] - f1
        vx, vy = np.polyfit(tt, a[:, 1], 1)[0], np.polyfit(tt, a[:, 2], 1)[0]
    elif len(a) == 2:
        d = a[-1, 0] - a[0, 0]
        vx, vy = (a[-1, 1] - a[0, 1]) / d, (a[-1, 2] - a[0, 2]) / d
    else:
        vx = vy = 0.0
    return f1, x1, y1, vx, vy


def _link_tracks(F: list, k: float) -> list[list[tuple]]:
    act, done = [], []
    for f, cs in enumerate(F):
        used = set()
        for tr in sorted(act, key=lambda t: -len(t["p"])):
            f1, x1, y1, vx, vy = _velocity(tr["p"], False)
            gap = f - f1
            px, py = x1 + vx * gap, y1 + vy * gap
            sp = math.hypot(vx, vy)
            gate = (12 * k + 0.5 * sp) * gap if len(tr["p"]) >= 2 else 80 * k * gap
            best, bd = None, 1e9
            for i, c in enumerate(cs):
                if i in used:
                    continue
                d = math.hypot(c[0] - px, c[1] - py)
                if d < gate and d < bd:
                    best, bd = i, d
            if best is not None:
                used.add(best)
                tr["p"].append((f, cs[best][0], cs[best][1]))
                tr["last"] = f
        for i, c in enumerate(cs):
            if i not in used:
                act.append({"p": [(f, c[0], c[1])], "last": f})
        keep = []
        for tr in act:
            (keep if f - tr["last"] <= 4 else done).append(tr)
        act = keep
    done += act
    out = []
    for tr in done:
        p = tr["p"]
        if len(p) < 5:
            continue
        a = np.array(p, float)
        v = np.diff(a[:, 1:], axis=0) / np.diff(a[:, 0])[:, None]
        sp = np.hypot(v[:, 0], v[:, 1])
        if np.median(sp) < 4 * k:
            continue
        u = v / np.maximum(sp[:, None], 1e-6)
        cons = np.mean(np.sum(u[1:] * u[:-1], axis=1) > 0.8) if len(u) > 1 else 0
        if cons < 0.7 or math.hypot(*(a[-1, 1:] - a[0, 1:])) < 60 * k:
            continue
        out.append(p)
    return out


def _extend(T: list, C: list, k: float) -> list:
    n = len(C)
    out = []
    for t in T:
        pts = list(t)
        for back in (False, True):
            miss = slow = 0
            f = pts[0][0] - 1 if back else pts[-1][0] + 1
            while 0 <= f < n and miss <= 3 and slow < 3:
                f1, x1, y1, vx, vy = _velocity(pts, back)
                slow = slow + 1 if math.hypot(vx, vy) < 2.5 * k else 0
                dt = f - f1
                px, py = x1 + vx * dt, y1 + vy * dt + 0.4 * k * dt * dt
                gate = (8 * k + 0.35 * math.hypot(vx, vy)) * min(abs(dt), 3)
                best, bd = None, 1e9
                for c in C[f]:
                    d = math.hypot(c[0] - px, c[1] - py)
                    if d < gate and d < bd:
                        best, bd = c, d
                if best is not None:
                    q = (f, best[0], best[1])
                    pts.insert(0, q) if back else pts.append(q)
                    miss = 0
                else:
                    miss += 1
                f += -1 if back else 1
        out.append(pts)
    return out


def _clean(T: list, k: float) -> list[np.ndarray]:
    out = []
    for t in T:
        a = np.array(sorted(t), float)
        for _ in range(3):
            keep = np.ones(len(a), bool)
            for i in range(len(a)):
                m = (np.abs(a[:, 0] - a[i, 0]) <= 6) & keep
                m[i] = False
                if m.sum() < 4:
                    continue
                fx, fy = np.polyfit(a[m, 0], a[m, 1], 2), np.polyfit(a[m, 0], a[m, 2], 2)
                if math.hypot(np.polyval(fx, a[i, 0]) - a[i, 1], np.polyval(fy, a[i, 0]) - a[i, 2]) > 7 * k:
                    keep[i] = False
            if keep.all():
                break
            a = a[keep]
        if len(a) >= 3:   # runs of slow points are a shoe, a paddle or a hand, not a ball in flight
            v = np.hypot(np.gradient(a[:, 1], a[:, 0]), np.gradient(a[:, 2], a[:, 0]))
            slow = v < 3.5 * k
            drop = np.zeros(len(a), bool)
            i = 0
            while i < len(a):
                j = i
                while j < len(a) and slow[j]:
                    j += 1
                if j - i >= 4:
                    drop[i:j] = True
                i = max(j, i + 1)
            a = a[~drop]
        seg = [a[0]] if len(a) else []
        for p, q in zip(a, a[1:]):
            g = q[0] - p[0]
            if g > 6 or math.hypot(q[1] - p[1], q[2] - p[2]) > 70 * k * g:
                if len(seg) >= 6:
                    out.append(np.array(seg))
                seg = []
            seg.append(q)
        if len(seg) >= 6:
            out.append(np.array(seg))
    res = []
    for a in out:
        v = np.diff(a[:, 1:], axis=0) / np.diff(a[:, 0])[:, None]
        if np.median(np.hypot(v[:, 0], v[:, 1])) < 3 * k:
            continue
        if a[:, 1].max() - a[:, 1].min() < 60 * k and a[:, 2].max() - a[:, 2].min() < 30 * k:
            continue
        if a[:, 1].max() - a[:, 1].min() < 45 * k:   # straight up and down: an arm or a flickering edge
            continue
        res.append(a)
    return res


def _merge(T: list[np.ndarray], k: float) -> list[np.ndarray]:
    # several tracks can cover the same frames: keep the longest, drop the rest where they overlap
    taken: set[int] = set()
    picked = []
    for a in sorted(T, key=len, reverse=True):
        fr = a[:, 0].astype(int)
        free = np.array([f not in taken for f in fr])
        if free.sum() < 6:
            continue
        a = a[free]
        taken.update(int(f) for f in a[:, 0])
        picked.append(a)
    T = sorted(picked, key=lambda a: a[0, 0])
    out: list[np.ndarray] = []
    for a in T:
        if out:
            b = out[-1]
            g = a[0, 0] - b[-1, 0]
            if g <= 0:
                a = a[a[:, 0] > b[-1, 0]]
                if len(a) < 3:
                    continue
                g = a[0, 0] - b[-1, 0]
            if g <= 8 and math.hypot(a[0, 1] - b[-1, 1], a[0, 2] - b[-1, 2]) <= 30 * k * g:
                out[-1] = np.vstack([b, a])
                continue
        out.append(a)
    return out


def _events(a: np.ndarray, Hm: np.ndarray, quad: np.ndarray, k: float) -> tuple[list[dict], list[dict]]:
    """Bounces and hits along one joined path (frame, x, y in processing px)."""
    f, x, y = a[:, 0], a[:, 1], a[:, 2]
    bounces, hits = [], []
    ca, cb = (quad[0] + quad[1]) / 2, (quad[2] + quad[3]) / 2      # centres of A's and B's end lines
    axis = (cb - ca) / max(1e-6, float(np.hypot(*(cb - ca))))
    along = (a[:, 1:] - ca) @ axis                                   # px along the table, A -> B
    for i in range(1, len(a) - 1):
        if f[i + 1] - f[i] > 10:
            continue
        pm = (f <= f[i]) & (f >= f[i] - 6)
        nm = (f > f[i]) & (f <= f[i + 1] + 4)
        if pm.sum() < 3 or nm.sum() < 2:
            continue
        pxi, pyi = np.polyfit(f[pm], x[pm], 1), np.polyfit(f[pm], y[pm], 1)
        pxo, pyo = np.polyfit(f[nm], x[nm], 1), np.polyfit(f[nm], y[nm], 1)
        vin, vout = pyi[0], pyo[0]
        if vin > 0.6 * k and vout < -0.6 * k:                       # falling -> rising: a bounce
            ts = (pyo[1] - pyi[1]) / (vin - vout)
            ts = min(max(ts, f[i] - 1), f[i + 1] + 1)
            bx = float(np.polyval(pxi, ts) if ts <= f[i] else (np.polyval(pxi, ts) + np.polyval(pxo, ts)) / 2)
            by = float(max(np.polyval(pyi, ts), np.polyval(pyo, ts)))
            if cv2.pointPolygonTest(quad.reshape(-1, 1, 2), (bx, by + 4 * k), True) < -14 * k:
                continue
            u, v = _to_table(Hm, np.array([[bx, by + 4 * k]]))[0]
            if not (-12 <= u <= TL + 12 and -12 <= v <= TW + 12):
                continue
            if bounces and ts - bounces[-1]["f"] < 6:
                continue
            bounces.append({"f": float(ts), "x": bx, "y": by, "u": float(np.clip(u, 0, TL)),
                            "v": float(np.clip(v, 0, TW)), "est": int(f[i + 1] - f[i] > 4)})
        # along-table direction flips: a hit by the player at the end the ball was travelling to
        if nm.sum() >= 3:
            ui = np.polyfit(f[pm], along[pm], 1)[0]
            uo = np.polyfit(f[nm], along[nm], 1)[0]
            if abs(ui) > 2.5 * k and abs(uo) > 2.5 * k and ui * uo < 0:
                end = "b" if ui > 0 else "a"
                if hits and (f[i] - hits[-1]["f"] < 12 or hits[-1]["end"] == end):
                    continue          # hits alternate ends and are at least 0.2 s apart
                hits.append({"f": float(f[i]), "end": end})
    return bounces, hits


def _flights(T: list[np.ndarray], quad: np.ndarray, k: float) -> list[dict]:
    """Split the tracked points into flights: stretches moving one way along the table."""
    if not T:
        return []
    allp = np.vstack(sorted(T, key=lambda a: a[0, 0]))
    ca, cb = (quad[0] + quad[1]) / 2, (quad[2] + quad[3]) / 2
    axis = (cb - ca) / max(1e-6, float(np.hypot(*(cb - ca))))
    al = (allp[:, 1:] - ca) @ axis
    out: list[dict] = []
    i = 0
    while i < len(allp) - 2:
        j = i + 1
        while j < len(allp) and allp[j, 0] - allp[j - 1, 0] <= 12:
            j += 1
        # inside one continuous run (gaps <= 12 frames), cut where the along-table direction flips
        f, a = allp[i:j, 0], al[i:j]
        if len(f) >= 4:
            d = np.sign(np.convolve(np.gradient(a, f), np.ones(3) / 3, mode="same"))
            st = 0
            for m in range(1, len(d) + 1):
                if m == len(d) or (d[m] != d[st] and d[m] != 0):
                    if m - st >= 4 and d[st] != 0 and abs(a[m - 1] - a[st]) > 40 * k:
                        out.append({"i0": i + st, "i1": i + m - 1, "dir": int(d[st])})
                    st = m
        i = j
    for fl in out:
        fl["f0"], fl["f1"] = float(allp[fl["i0"], 0]), float(allp[fl["i1"], 0])
    return out


def _hits_and_estimates(T: list[np.ndarray], bounces: list[dict], Hm: np.ndarray, quad: np.ndarray,
                        k: float) -> tuple[list[dict], list[dict]]:
    """Consecutive flights in opposite directions = a hit by the player at the end the first was going to.
    Every flight towards an end must bounce on that half; if none was seen, estimate one from the path."""
    fl = _flights(T, quad, k)
    if not fl:
        return [], []
    allp = np.vstack(sorted(T, key=lambda a: a[0, 0]))
    uv = _to_table(Hm, allp[:, 1:])
    hits, est = [], []
    for a, b in zip(fl, fl[1:]):
        if a["dir"] != b["dir"] and b["f0"] - a["f1"] <= 30:
            hits.append({"f": (a["f1"] + b["f0"]) / 2, "end": "b" if a["dir"] > 0 else "a"})
    for x in fl:
        to_b = x["dir"] > 0
        on_half = (lambda u: u > HALF) if to_b else (lambda u: u < HALF)
        if any(x["f0"] - 2 <= bb["f"] <= x["f1"] + 10 and on_half(bb["u"]) for bb in bounces + est):
            continue
        idx = [j for j in range(x["i0"], x["i1"] + 1)
               if on_half(uv[j, 0]) and -5 < uv[j, 0] < TL + 5 and -5 < uv[j, 1] < TW + 5
               and cv2.pointPolygonTest(quad.reshape(-1, 1, 2), (float(allp[j, 1]), float(allp[j, 2])), True) > -20 * k]
        if not idx:
            continue
        j = max(idx, key=lambda q: allp[q, 2])           # lowest point on screen over that half
        est.append({"f": float(allp[j, 0]), "x": float(allp[j, 1]), "y": float(allp[j, 2]),
                    "u": float(np.clip(uv[j, 0], 0, TL)), "v": float(np.clip(uv[j, 1], 0, TW)), "est": 1})
    return hits, est


# ---------------------------------------------------------------- physics fit per flight

def _arc_fit(f: np.ndarray, v: np.ndarray, tb: float | None):
    """Least squares for one coordinate over a flight: a quadratic in time (gravity / drag), or two
    quadratics sharing position and curvature at `tb` but with their own velocity (a bounce).
    Returns (coefficients, rms residual, predict(t))."""
    tt = f - (tb if tb is not None else f.mean())
    if tb is None:
        A = np.stack([np.ones_like(tt), tt, tt * tt], 1)
    else:
        before = tt < 0
        A = np.stack([np.ones_like(tt), np.where(before, tt, 0), np.where(before, 0, tt), tt * tt], 1)
    coef, *_ = np.linalg.lstsq(A, v, rcond=None)
    rms = float(np.sqrt(np.mean((A @ coef - v) ** 2)))

    def pred(t, coef=coef, tb=tb, c0=(f.mean() if tb is None else tb)):
        t = np.asarray(t, float) - c0
        if tb is None:
            return coef[0] + coef[1] * t + coef[2] * t * t
        return coef[0] + np.where(t < 0, coef[1] * t, coef[2] * t) + coef[3] * t * t
    return coef, rms, pred


def _find_bounce(seg: np.ndarray, k: float):
    """Best single bounce in a stretch of a flight (frame, x, y rows). Returns (tb, x, y, gap_frames) or None."""
    if len(seg) < 6:
        return None
    f, x, y = seg[:, 0], seg[:, 1], seg[:, 2]
    _, r1y, _ = _arc_fit(f, y, None)
    _, r1x, _ = _arc_fit(f, x, None)
    best = None
    cands = np.unique(np.concatenate([(f[:-1] + f[1:]) / 2, f[2:-2]]))
    for tb in cands:
        if (f < tb).sum() < 3 or (f > tb).sum() < 2:
            continue
        cy, r2y, py = _arc_fit(f, y, tb)
        if cy[1] < 0.35 * k or cy[2] > -0.35 * k:   # must be falling before and rising after (y grows downwards)
            continue
        _, r2x, px = _arc_fit(f, x, tb)
        score = r2y + 0.5 * r2x
        if best is None or score < best[0]:
            best = (score, tb, float(px(tb)), float(py(tb)), r2y)
    if best is None:
        return None
    score, tb, bx, by, r2y = best
    if r2y > 0.65 * r1y and r1y > 1.2 * k:         # a bounce must explain the path clearly better than none
        return None
    gap = float(np.min(np.abs(f - tb))) * 2
    return tb, bx, by, gap


def _flight_bounces(seg: np.ndarray, k: float, depth: int = 0) -> list[tuple]:
    """All bounces in one flight; serves bounce twice, so look again either side of the first."""
    b = _find_bounce(seg, k)
    if b is None:
        return []
    out = [b]
    if depth < 1:
        left, right = seg[seg[:, 0] < b[0] - 2], seg[seg[:, 0] > b[0] + 2]
        for part in (left, right):
            if len(part) >= 8:
                out += _flight_bounces(part, k, depth + 1)
    return sorted(out)


def _audio_offset(event_frames: list[float], onset_frames: np.ndarray, fps: int) -> float | None:
    """Phones often record sound slightly out of step with the picture. Find the shift (in frames) that
    lines most audio onsets up with the hits and bounces seen on video; None if they don't agree."""
    if len(event_frames) < 6 or len(onset_frames) < 6:
        return None
    ev = np.array(event_frames)
    best, best_key = None, (0, 0.0)
    for d in np.arange(-0.35 * fps, 0.35 * fps + 0.1, 0.25):
        err = np.min(np.abs(ev[:, None] - (onset_frames[None, :] - d)), axis=1)
        m = err <= 2.5
        key = (int(m.sum()), -float(err[m].mean()) if m.any() else 0.0)   # most matches, then tightest
        if key > best_key:
            best, best_key = float(d), key
    return best if best_key[0] >= max(5, 0.4 * len(ev)) else None


def _read_flights(T: list[np.ndarray], Hm: np.ndarray, quad: np.ndarray, k: float, fps: int,
                  onsets: np.ndarray) -> tuple[list[list[float]], list[dict], list[dict], float | None]:
    """Turn tracked points into the final path (gaps inside a flight filled from the fit), bounces and hits."""
    if not T:
        return [], [], [], None
    allp = np.vstack(sorted(T, key=lambda a: a[0, 0]))
    fl = _flights(T, quad, k)
    hits = []
    for a, b in zip(fl, fl[1:]):
        if a["dir"] != b["dir"] and b["f0"] - a["f1"] <= 30:
            hits.append({"f": (a["f1"] + b["f0"]) / 2, "end": "b" if a["dir"] > 0 else "a"})

    def on_table(bx, by):
        if cv2.pointPolygonTest(quad.reshape(-1, 1, 2), (float(bx), float(by) + 4 * k), True) < -14 * k:
            return None
        u, v = _to_table(Hm, np.array([[bx, by + 4 * k]]))[0]
        if not (-12 <= u <= TL + 12 and -12 <= v <= TW + 12):
            return None
        return float(np.clip(u, 0, TL)), float(np.clip(v, 0, TW))

    bounces, filled = [], []
    for x in fl:
        seg = allp[x["i0"]:x["i1"] + 1]
        for tb, bx, by, gap in _flight_bounces(seg, k):
            uv = on_table(bx, by)
            if uv is None:
                continue
            bounces.append({"f": float(tb), "x": bx, "y": by, "u": uv[0], "v": uv[1], "est": int(gap > 5),
                            "dir": x["dir"]})
        # fill the tracer through short gaps inside the flight from its fit
        f = seg[:, 0]
        if len(seg) >= 5:
            bts = [b["f"] for b in bounces if f[0] <= b["f"] <= f[-1]]
            tb = bts[0] if len(bts) == 1 else None
            _, _, px = _arc_fit(f, seg[:, 1], tb)
            _, _, py = _arc_fit(f, seg[:, 2], tb)
            have = set(int(v) for v in f)
            for a_, b_ in zip(f, f[1:]):
                if 1 < b_ - a_ <= 8:
                    for q in range(int(a_) + 1, int(b_)):
                        if q not in have:
                            filled.append([float(q), float(px(q)), float(py(q))])
    # audio: snap timings, and time the bounces the camera missed
    off = None
    if len(onsets):
        off = _audio_offset([h["f"] for h in hits] + [b["f"] for b in bounces if not b["est"]], onsets, fps)
    if off is not None:
        on = onsets - off
        for e in hits + bounces:
            j = int(np.argmin(np.abs(on - e["f"])))
            if abs(on[j] - e["f"]) <= 2.5:
                e["f"] = float(on[j])
    # every flight towards an end must bounce on that half: estimate the missing ones
    for x in fl:
        to_b = x["dir"] > 0
        half = (lambda u: u > HALF) if to_b else (lambda u: u < HALF)
        if any(x["f0"] - 2 <= b["f"] <= x["f1"] + 10 and half(b["u"]) for b in bounces):
            continue
        seg = allp[x["i0"]:x["i1"] + 1]
        placed = False
        if off is not None and len(seg) >= 4:
            on = onsets - off
            used = {round(h["f"]) for h in hits}
            _, _, px = _arc_fit(seg[:, 0], seg[:, 1], None)
            _, _, py = _arc_fit(seg[:, 0], seg[:, 2], None)
            for t in on[(on > seg[0, 0]) & (on < seg[-1, 0] + 6)]:
                if round(t) in used:
                    continue
                uv = on_table(px(t), py(t))
                if uv and half(uv[0]):
                    bounces.append({"f": float(t), "x": float(px(t)), "y": float(py(t)), "u": uv[0], "v": uv[1],
                                    "est": 1, "dir": x["dir"]})
                    placed = True
                    break
        if placed:
            continue
        uv_all = _to_table(Hm, seg[:, 1:])
        idx = [j for j in range(len(seg)) if half(uv_all[j, 0]) and -5 < uv_all[j, 0] < TL + 5
               and -5 < uv_all[j, 1] < TW + 5
               and cv2.pointPolygonTest(quad.reshape(-1, 1, 2), (float(seg[j, 1]), float(seg[j, 2])), True) > -20 * k]
        if idx:
            j = max(idx, key=lambda q: seg[q, 2])
            bounces.append({"f": float(seg[j, 0]), "x": float(seg[j, 1]), "y": float(seg[j, 2]),
                            "u": float(np.clip(uv_all[j, 0], 0, TL)), "v": float(np.clip(uv_all[j, 1], 0, TW)),
                            "est": 1, "dir": x["dir"]})
    bounces.sort(key=lambda b: b["f"])
    dedup = []
    for b in bounces:
        if dedup and b["f"] - dedup[-1]["f"] < 8:
            if dedup[-1]["est"] and not b["est"]:
                dedup[-1] = b
            continue
        dedup.append(b)
    pts = sorted([[float(p[0]), float(p[1]), float(p[2]), 0] for p in allp] + [p + [1] for p in filled])
    return pts, dedup, hits, off


# ---------------------------------------------------------------- driver

def analyze(src: Path, out_dir: Path, rotate: int, table: dict, rallies: list[dict], progress: ProgressFn,
            ball: str = "auto") -> dict:
    W, H, native_fps = upright_size(src, rotate)
    Hm_full, quad_full = geometry(table, W, H)
    # region of interest: the table plus the air above and around it
    x0, y0 = quad_full[:, 0].min(), quad_full[:, 1].min()
    x1, y1 = quad_full[:, 0].max(), quad_full[:, 1].max()
    tw, th = x1 - x0, y1 - y0
    bx0, bx1 = max(0, int(x0 - 0.35 * tw)), min(W, int(x1 + 0.35 * tw))
    by0, by1 = max(0, int(y0 - max(2.2 * th, 0.35 * H))), min(H, int(y1 + 0.35 * th))
    bw, bh = (bx1 - bx0) // 2 * 2, (by1 - by0) // 2 * 2
    s = min(1.0, 1100 / max(tw, 1))                      # work at ~1100 px table width at most
    pw, ph = int(bw * s) // 2 * 2, int(bh * s) // 2 * 2
    k = max(0.35, min(3.0, tw * s / 800))
    fps = int(round(min(native_fps or 30, 60))) or 30
    # homography / quad in processing pixels
    A = np.array([[s, 0, -bx0 * s], [0, s, -by0 * s], [0, 0, 1]])
    Hm = Hm_full @ np.linalg.inv(A)
    quad = ((quad_full - [bx0, by0]) * s).astype(np.float32)
    det = _Detector(k, ball)
    vf = f"{ROTATE_VF.get(rotate, '')}fps={fps},crop={bw}:{bh}:{bx0}:{by0},scale={pw}:{ph},format=bgr24"

    onsets_all = np.zeros(0)
    try:
        with np.load(out_dir / "signals.npz", allow_pickle=False) as z:
            onsets_all = np.asarray(z["hits"], float)
    except (OSError, KeyError, ValueError):
        pass

    def onsets_for(r: dict) -> np.ndarray:
        o = onsets_all[(onsets_all >= r["start"]) & (onsets_all <= r["end"])]
        return (o - r["start"]) * fps

    offsets: list[float] = []
    total = sum(max(0.0, r["end"] - r["start"]) for r in rallies) or 1.0
    done_s = 0.0
    out_rallies = []
    n_bounce = n_est = n_pts = 0
    for r in rallies:
        dur = max(0.0, r["end"] - r["start"])
        if dur < 0.5:
            continue
        cmd = [FFMPEG, "-v", "error", "-ss", f"{r['start']:.3f}", "-t", f"{dur:.3f}", "-i", str(src),
               "-an", "-vf", vf, "-f", "rawvideo", "-"]
        C: list[list[list[float]]] = []
        g2 = g1 = c1 = None
        fracs: list[float] = []
        for n, buf in enumerate(_stream(cmd, pw * ph * 3)):
            if len(buf) < pw * ph * 3:
                break
            c0 = np.frombuffer(buf, np.uint8).reshape(ph, pw, 3)
            g0 = cv2.cvtColor(c0, cv2.COLOR_BGR2GRAY)
            if g2 is None:
                C.append([])
            else:
                cands, frac = det.candidates(g2, g1, g0, c1)
                # camera knocked or exposure jump: most of the picture "moves"; skip, the tracker bridges it
                ref = float(np.median(fracs[-120:])) if len(fracs) >= 10 else frac
                fracs.append(frac)
                C.append([] if frac > max(4 * ref, 0.01) else cands)
            g2, g1, c1 = g1, g0, c0
            if n % 30 == 0:
                progress(f"Tracking the ball in point {r['id']}",
                         min(0.99, (done_s + n / fps) / total))
        C.append([])
        # candidates at index i belong to frame i-1 (the middle of the three frames)
        C = C[1:]
        T = _merge(_clean(_extend(_link_tracks(_seeds(C, (ph, pw), k), k), C, k), k), k)
        pts_f, allb, hits, off = _read_flights(T, Hm, quad, k, fps, onsets_for(r))
        if off is not None:
            offsets.append(off)
        def nt(fr: float) -> float:
            return round(r["start"] + fr / fps, 3)

        def nx(px: float) -> float:
            return round((px / s + bx0) / W, 4)

        def ny(py: float) -> float:
            return round((py / s + by0) / H, 4)

        pts = [[nt(p[0]), nx(p[1]), ny(p[2]), int(p[3])] for p in pts_f]
        out_rallies.append({
            "id": r["id"], "start": r["start"], "end": r["end"],
            "pts": pts,
            "segs": [[nt(a[0, 0]), nt(a[-1, 0])] for a in T],
            "bounces": [{"t": nt(b["f"]), "x": nx(b["x"]), "y": ny(b["y"]), "u": round(b["u"], 1),
                         "v": round(b["v"], 1), "est": int(b["est"])} for b in allb],
            "hits": [{"t": nt(h["f"]), "end": h["end"]} for h in hits],
        })
        n_pts += sum(1 for p in pts if not p[3]); n_bounce += len(allb); n_est += sum(b["est"] for b in allb)
        done_s += dur
    res = {"version": TRACK_VERSION, "fps": fps, "size": [W, H], "rotate": rotate, "table": table,
           "rallies": out_rallies,
           "stats": {"points": n_pts, "bounces": n_bounce, "estimated": n_est,
                     "coverage": round(n_pts / max(1, total * fps), 3),
                     "audio_offset_ms": round(1000 * float(np.median(offsets)) / fps) if offsets else None}}
    (out_dir / "tracking.json").write_text(json.dumps(res, separators=(",", ":")), encoding="utf-8")
    progress("Done", 1.0)
    return res


def load(out_dir: Path) -> dict | None:
    p = out_dir / "tracking.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
