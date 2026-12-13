"""Low-level signals: audio ball-hit onsets and frame motion energy."""
from __future__ import annotations

from pathlib import Path

import numpy as np

from ..config import DetectionSettings
from ..media import iter_audio, iter_gray_frames

AUDIO_SR = 16000
HOP = 160  # 10 ms frames


def audio_hit_times(path: Path, s: DetectionSettings, duration: float, progress=None) -> np.ndarray:
    """Detect sharp transients (ball on racket/table) and return their times in seconds.

    High-pass (first difference) -> 10 ms log-energy -> onset novelty ->
    adaptive threshold (block median + k*MAD) -> peak picking with min spacing.
    """
    energies: list[np.ndarray] = []
    prev_last = 0.0
    tail = np.zeros(0, dtype=np.float32)
    done = 0.0
    for block in iter_audio(path, AUDIO_SR):
        x = np.concatenate([tail, block])
        n = (len(x) // HOP) * HOP
        tail = x[n:]
        x = x[:n]
        if n == 0:
            continue
        hp = np.diff(x, prepend=prev_last)
        prev_last = float(x[-1])
        frames = hp.reshape(-1, HOP)
        energies.append(np.log10(np.mean(frames * frames, axis=1) + 1e-10))
        done += n / AUDIO_SR
        if progress and duration > 0:
            progress(min(done / duration, 1.0))
    if not energies:
        return np.zeros(0)
    e = np.concatenate(energies)

    # novelty: rise over the minimum of the previous 30 ms
    prev_min = np.minimum.reduce([np.roll(e, k) for k in (1, 2, 3)])
    prev_min[:3] = e[:3]
    nov = np.maximum(e - prev_min, 0.0)

    # adaptive threshold per 3 s block, linearly interpolated
    blk = 300
    nb = int(np.ceil(len(nov) / blk))
    centers, thr_pts = [], []
    for b in range(nb):
        seg = nov[b * blk:(b + 1) * blk]
        med = float(np.median(seg))
        mad = float(np.median(np.abs(seg - med))) * 1.4826
        centers.append(b * blk + len(seg) / 2)
        thr_pts.append(med + s.hit_sensitivity * max(mad, 0.05))
    thr = np.interp(np.arange(len(nov)), centers, thr_pts)

    # ignore transients in very quiet audio (below 40th pct of loudness + 0.5 decades)
    loud_floor = np.percentile(e, 40) + 0.5
    cand = np.where((nov > thr) & (nov > 0.4) & (e > loud_floor))[0]
    if cand.size == 0:
        return np.zeros(0)

    spacing = max(1, int(s.min_hit_spacing * 100))
    hits: list[int] = []
    for i in cand:
        if hits and i - hits[-1] < spacing:
            if nov[i] > nov[hits[-1]]:
                hits[-1] = i
        else:
            hits.append(int(i))
    return np.asarray(hits, dtype=np.float64) * HOP / AUDIO_SR


def motion_series(path: Path, s: DetectionSettings, duration: float, progress=None) -> tuple[np.ndarray, np.ndarray]:
    """Fraction of moving pixels per sampled frame, smoothed over ~1 s. Returns (times, motion)."""
    vals: list[float] = []
    prev = None
    expected = max(duration * s.motion_fps, 1)
    for i, f in enumerate(iter_gray_frames(path, s.motion_fps)):
        cur = f.astype(np.int16)
        vals.append(0.0 if prev is None else float(np.mean(np.abs(cur - prev) > 15)))
        prev = cur
        if progress and i % 50 == 0:
            progress(min(i / expected, 1.0))
    m = np.asarray(vals, dtype=np.float64)
    if m.size:
        k = max(1, int(s.motion_fps))
        m = np.convolve(m, np.ones(k) / k, mode="same")
    return np.arange(m.size) / s.motion_fps, m
