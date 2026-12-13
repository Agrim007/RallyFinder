"""Detector interface. Any rally detector (heuristic or a trained model) implements `RallyDetector`."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ..config import DetectionSettings
from ..media import ProbeInfo, ProgressFn


@dataclass
class Rally:
    start: float
    end: float
    hits: int = 0
    score: float = 0.0

    @property
    def duration(self) -> float:
        return self.end - self.start

    def to_dict(self, idx: int) -> dict:
        d = asdict(self)
        d.update(id=idx, duration=round(self.duration, 2), start=round(self.start, 2), end=round(self.end, 2))
        return d


@dataclass
class DetectionResult:
    rallies: list[Rally]
    method: str
    confidence: str                     # "high" | "medium" | "low"
    notes: list[str] = field(default_factory=list)
    debug: dict = field(default_factory=dict)


class RallyDetector(ABC):
    name: str = "base"
    cache_dir: Path | None = None  # set by the pipeline; detectors may cache expensive analysis here

    @abstractmethod
    def detect(self, path: Path, info: ProbeInfo, s: DetectionSettings, progress: ProgressFn) -> DetectionResult:
        ...


def finalize_segments(raw: list[Rally], duration: float, s: DetectionSettings) -> list[Rally]:
    """Pad, clamp, merge close segments, drop short ones."""
    padded = sorted(
        (Rally(max(0.0, r.start - s.pad_before), min(duration, r.end + s.pad_after), r.hits, r.score) for r in raw),
        key=lambda r: r.start,
    )
    merged: list[Rally] = []
    for r in padded:
        if merged and r.start - merged[-1].end <= s.merge_gap:
            m = merged[-1]
            m.end = max(m.end, r.end)
            m.hits += r.hits
            m.score = max(m.score, r.score)
        else:
            merged.append(r)
    return [r for r in merged if r.duration >= s.min_rally]
