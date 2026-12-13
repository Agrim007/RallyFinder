"""Training-free detector: audio hit chains, validated by motion; motion-only fallback when no usable audio."""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from ..config import DetectionSettings
from ..media import ProbeInfo, ProgressFn
from .base import DetectionResult, Rally, RallyDetector, finalize_segments
from .signals import audio_hit_times, motion_series

MIN_TOTAL_HITS = 10


def chain_hits(hits: np.ndarray, s: DetectionSettings) -> list[Rally]:
    """Group hits whose spacing <= max_hit_gap; keep chains with >= min_hits."""
    if hits.size == 0:
        return []
    breaks = np.where(np.diff(hits) > s.max_hit_gap)[0] + 1
    out = []
    for chain in np.split(hits, breaks):
        if chain.size >= s.min_hits:
            gaps = np.diff(chain)
            regularity = 1.0 / (1.0 + float(np.std(gaps) / (np.mean(gaps) + 1e-6)))
            out.append(Rally(float(chain[0]), float(chain[-1]), int(chain.size), round(regularity, 3)))
    return out


def _otsu(x: np.ndarray) -> float:
    hist, edges = np.histogram(x, bins=128)
    p = hist.astype(np.float64) / max(hist.sum(), 1)
    mids = (edges[:-1] + edges[1:]) / 2
    w0 = np.cumsum(p); w1 = 1 - w0
    m0 = np.cumsum(p * mids) / np.maximum(w0, 1e-12)
    mt = float((p * mids).sum())
    m1 = (mt - w0 * m0) / np.maximum(w1, 1e-12)
    return float(mids[int(np.argmax(w0 * w1 * (m0 - m1) ** 2))])


def motion_segments(t: np.ndarray, m: np.ndarray) -> list[Rally]:
    """Hysteresis on smoothed motion, thresholds from an Otsu active/idle split (fallback; low precision)."""
    if m.size < 10 or float(m.max() - m.min()) < 1e-4:
        return []
    hi = _otsu(m)
    lo_mean = float(m[m <= hi].mean()) if np.any(m <= hi) else 0.0
    lo = (hi + lo_mean) / 2
    out, start, active = [], 0.0, False
    for ti, mi in zip(t, m):
        if not active and mi > hi:
            active, start = True, ti
        elif active and mi < lo:
            active = False
            out.append(Rally(float(start), float(ti)))
    if active:
        out.append(Rally(float(start), float(t[-1])))
    return out


class HybridRallyDetector(RallyDetector):
    name = "hybrid-audio-motion"
    SIGNALS_VERSION = 1  # bump when audio_hit_times / motion_series change, to invalidate caches

    # Raw signals (ball contacts + motion) are the slow part (~minutes). They depend only on these settings,
    # so changing anything else (padding, filters, formats, rotation) reuses them.
    def _cache_key(self, s: DetectionSettings, info: ProbeInfo) -> dict:
        return {"v": self.SIGNALS_VERSION, "hit_sensitivity": s.hit_sensitivity, "min_hit_spacing": s.min_hit_spacing,
                "motion_fps": s.motion_fps, "duration": round(info.duration, 2)}

    def _load_cache(self, s, info):
        if not self.cache_dir:
            return None, None, None
        f = self.cache_dir / "signals.npz"
        try:
            with np.load(f, allow_pickle=False) as z:
                if json.loads(str(z["key"])) == self._cache_key(s, info):
                    return z["hits"], z["t"], z["m"]
        except (OSError, KeyError, ValueError):
            pass
        return None, None, None

    def _save_cache(self, s, info, hits, t, m) -> None:
        if self.cache_dir:
            np.savez(self.cache_dir / "signals.npz", key=np.array(json.dumps(self._cache_key(s, info))),
                     hits=hits, t=t, m=m)

    def detect(self, path: Path, info: ProbeInfo, s: DetectionSettings, progress: ProgressFn) -> DetectionResult:
        state = {"a": 0.0 if info.has_audio else 1.0, "m": 0.0}

        def report():
            progress("Analyzing audio and motion", 0.5 * state["a"] + 0.5 * state["m"])

        def pa(x):
            state["a"] = x; report()

        def pm(x):
            state["m"] = x; report()

        hits, t, m = self._load_cache(s, info)
        if hits is None:
            with ThreadPoolExecutor(max_workers=2) as ex:
                fa = ex.submit(audio_hit_times, path, s, info.duration, pa) if info.has_audio else None
                fm = ex.submit(motion_series, path, s, info.duration, pm)
                hits = fa.result() if fa else np.zeros(0)
                t, m = fm.result()
            progress("Analyzing audio and motion", 0.99)  # raises if the job was stopped: never cache partial data
            self._save_cache(s, info, hits, t, m)

        notes: list[str] = []
        debug = {"total_hits": int(hits.size)}
        if hits.size >= MIN_TOTAL_HITS:
            raw = chain_hits(hits, s)
            method, confidence = "audio hit chains", "high"
            if s.motion_validate and m.size and len(raw) >= 3:
                means = []
                for r in raw:
                    sel = m[(t >= r.start) & (t <= r.end)]
                    means.append(float(sel.mean()) if sel.size else float("inf"))
                ref = float(np.median([x for x in means if np.isfinite(x)] or [0.0]))
                kept = [r for r, mm in zip(raw, means) if mm >= s.motion_min_ratio * ref]
                dropped = len(raw) - len(kept)
                if dropped:
                    notes.append(f"Ignored {dropped} burst{'s' if dropped != 1 else ''} of ball sounds with no movement on screen, "
                                 "probably from another table.")
                raw = kept
                method += " + motion validation"
        else:
            raw = motion_segments(t, m)
            method, confidence = "motion only", "low"
            notes.append("No ball sounds found, so rallies were found by movement alone, which is less precise. "
                         "Record with sound on for the best cuts.")

        rallies = finalize_segments(raw, info.duration, s)
        progress("Analyzing audio and motion", 1.0)
        return DetectionResult(rallies, method, confidence, notes, debug)
