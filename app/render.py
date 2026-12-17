"""Draw the ball tracer, bounce marks and a mini bounce map onto video frames (OpenCV, BGR, in place).

Effects work in the output frame: tracking coordinates are normalised to the upright frame, so they only need
scaling. Everything is drawn antialiased into a small region around the effect, never over the whole frame."""
from __future__ import annotations

import bisect

import cv2
import numpy as np

from .tracking import TL, TW

# palette (BGR)
NAVY = (144, 78, 50)        # #324E90
CREAM = (216, 253, 251)     # #FBFDD8
SKY = (199, 162, 83)        # #53A2C7
LIME = (97, 214, 207)       # #CFD661
COLORS = {"lime": LIME, "sky": SKY, "white": (255, 255, 255), "orange": (61, 138, 255), "pink": (162, 95, 255)}
LENGTHS = {"short": 0.18, "medium": 0.35, "long": 0.6}
PLAYER = {"a": SKY, "b": LIME}


class Effects:
    """Per-video drawing state. `rallies` = tracking.json rallies; `hitter(rally_id, bounce_index)` -> 'a'|'b'."""

    def __init__(self, rallies: list[dict], opts: dict, out_w: int, out_h: int, bounce_owner):
        self.W, self.H = out_w, out_h
        self.opts = opts
        self.color = COLORS.get(opts.get("tracer_color"), LIME)
        self.length = LENGTHS.get(opts.get("tracer_length"), LENGTHS["medium"])
        base = min(out_w, out_h)
        self.width = max(3.0, base * 0.011)
        self.pts: list[tuple[float, float, float]] = []
        self.bounces: list[dict] = []
        for r in rallies:
            for p in r["pts"]:
                self.pts.append((p[0], p[1] * out_w, p[2] * out_h))
            for i, b in enumerate(r["bounces"]):
                self.bounces.append({**b, "rid": r["id"], "who": bounce_owner(r["id"], i),
                                     "px": b["x"] * out_w, "py": b["y"] * out_h})
        self.pts.sort()
        self.bounces.sort(key=lambda b: b["t"])
        self.ts = [p[0] for p in self.pts]
        self.bts = [b["t"] for b in self.bounces]
        self.rally_spans = [(r["start"], r["end"], r["id"]) for r in rallies]
        self._map_base = None
        self._map_geom = None

    # ---------------------------------------------------------------- tracer
    def _trail(self, img: np.ndarray, t: float) -> None:
        i0, i1 = bisect.bisect_left(self.ts, t - self.length), bisect.bisect_right(self.ts, t + 1e-6)
        seg = self.pts[i0:i1]
        if len(seg) < 2 or t - seg[-1][0] > 0.06:          # ball not tracked right now: no tracer
            return
        # keep only the latest continuous stretch
        k = len(seg) - 1
        while k > 0 and seg[k][0] - seg[k - 1][0] < 0.09:
            k -= 1
        seg = seg[k:]
        if len(seg) < 2:
            return
        P = np.array([[p[1], p[2]] for p in seg])
        pad = int(self.width * 4) + 4
        x0, y0 = max(0, int(P[:, 0].min()) - pad), max(0, int(P[:, 1].min()) - pad)
        x1, y1 = min(self.W, int(P[:, 0].max()) + pad), min(self.H, int(P[:, 1].max()) + pad)
        if x1 <= x0 or y1 <= y0:
            return
        roi = img[y0:y1, x0:x1]
        alpha = np.zeros(roi.shape[:2], np.uint8)
        n = len(P)
        Q = (P - [x0, y0]) * 4                               # 2 bits of sub-pixel precision
        for j in range(n - 1):
            age = (t - seg[j + 1][0]) / self.length          # 0 = newest
            a = int(255 * max(0.0, 1 - age) ** 1.3)
            th = max(1, int(round(self.width * (0.35 + 0.65 * (1 - age)))))
            cv2.line(alpha, tuple(int(v) for v in Q[j]), tuple(int(v) for v in Q[j + 1]), a, th, cv2.LINE_AA, 2)
        glow = cv2.GaussianBlur(alpha, (0, 0), self.width * 0.9)
        a = np.maximum(alpha.astype(np.float32), glow.astype(np.float32) * 0.7)[..., None] / 255.0
        col = np.array(self.color, np.float32)
        roi[:] = (roi.astype(np.float32) * (1 - a) + col * a).astype(np.uint8)
        hx, hy = P[-1]
        cv2.circle(img, (int(hx * 4), int(hy * 4)), max(2, int(self.width * 0.55)) * 4, (255, 255, 255), -1,
                   cv2.LINE_AA, 2)

    # ---------------------------------------------------------------- bounce rings on the video
    def _rings(self, img: np.ndarray, t: float) -> None:
        i0, i1 = bisect.bisect_left(self.bts, t - 0.6), bisect.bisect_right(self.bts, t)
        r0 = self.width * 1.6
        for b in self.bounces[i0:i1]:
            age = (t - b["t"]) / 0.6
            r = r0 * (1 + 2.2 * age)
            col = PLAYER.get(b["who"], self.color)
            th = max(1, int(self.width * 0.5 * (1 - age))) if not b["est"] else 1
            overlay_alpha = 1 - age
            pad = int(r) + 4
            x, y = int(b["px"]), int(b["py"])
            x0, y0, x1, y1 = max(0, x - pad), max(0, y - pad), min(self.W, x + pad), min(self.H, y + pad)
            if x1 <= x0 or y1 <= y0:
                continue
            roi = img[y0:y1, x0:x1]
            layer = roi.copy()
            cv2.ellipse(layer, ((x - x0) * 4, (y - y0) * 4), (int(r * 4), int(r * 4 * 0.45)), 0, 0, 360, col, th,
                        cv2.LINE_AA, 2)
            cv2.addWeighted(layer, overlay_alpha, roi, 1 - overlay_alpha, 0, dst=roi)

    # ---------------------------------------------------------------- mini map
    def _map(self, img: np.ndarray, t: float) -> None:
        if self._map_base is None:
            landscape = self.W >= self.H
            mw = int(self.W * (0.24 if landscape else 0.44)) // 2 * 2
            mh = int(mw * (TW / TL) * 1.0 + mw * 0.12) // 2 * 2
            pad = int(mw * 0.06)
            base = np.zeros((mh, mw, 3), np.uint8)
            base[:] = NAVY
            tx0, ty0, tx1, ty1 = pad, pad, mw - pad, mh - pad
            cv2.rectangle(base, (tx0, ty0), (tx1, ty1), CREAM, max(1, mw // 160), cv2.LINE_AA)
            cv2.line(base, ((tx0 + tx1) // 2, ty0 - pad // 2), ((tx0 + tx1) // 2, ty1 + pad // 2), CREAM,
                     max(2, mw // 110), cv2.LINE_AA)
            cv2.line(base, (tx0, (ty0 + ty1) // 2), (tx1, (ty0 + ty1) // 2), CREAM, 1, cv2.LINE_AA)
            self._map_base = base
            self._map_geom = (tx0, ty0, tx1 - tx0, ty1 - ty0)
            corner = self.opts.get("map_corner", "right-top")
            m = int(min(self.W, self.H) * 0.03)
            ox = m if corner.startswith("left") else self.W - mw - m
            oy = m if corner.endswith("top") else self.H - mh - m
            if corner == "left-top" and self.opts.get("score_on"):
                oy = int(min(self.W, self.H) * 0.03) + int(min(self.W, self.H) * 0.045 * 3.2)
            self._map_pos = (ox, oy)
        rid = next((r for s, e, r in self.rally_spans if s <= t <= e), None)
        if rid is None:
            return
        mp = self._map_base.copy()
        gx, gy, gw, gh = self._map_geom
        rad = max(3, gw // 34)
        i1 = bisect.bisect_right(self.bts, t)
        for b in self.bounces[:i1]:
            if b["rid"] != rid:
                continue
            px, py = int(gx + b["u"] / TL * gw), int(gy + b["v"] / TW * gh)
            col = PLAYER.get(b["who"], CREAM)
            if b["est"]:
                cv2.circle(mp, (px, py), rad, col, max(1, rad // 3), cv2.LINE_AA)
            else:
                cv2.circle(mp, (px, py), rad, col, -1, cv2.LINE_AA)
                cv2.circle(mp, (px, py), rad, NAVY, 1, cv2.LINE_AA)
        ox, oy = self._map_pos
        h, w = mp.shape[:2]
        if oy + h > self.H or ox + w > self.W:
            return
        roi = img[oy:oy + h, ox:ox + w]
        cv2.addWeighted(mp, 0.92, roi, 0.08, 0, dst=roi)

    def draw(self, img: np.ndarray, t: float) -> None:
        if self.opts.get("tracer"):
            self._trail(img, t)
        if self.opts.get("bounce_marks"):
            self._rings(img, t)
        if self.opts.get("mini_map"):
            self._map(img, t)
