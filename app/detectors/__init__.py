"""Detector registry. Register a new detector (e.g. a trained model) here and select it by name."""
from .base import DetectionResult, Rally, RallyDetector
from .hybrid import HybridRallyDetector

REGISTRY: dict[str, type[RallyDetector]] = {
    HybridRallyDetector.name: HybridRallyDetector,
}
DEFAULT_DETECTOR = HybridRallyDetector.name


def get_detector(name: str | None = None) -> RallyDetector:
    return REGISTRY.get(name or DEFAULT_DETECTOR, HybridRallyDetector)()


__all__ = ["DetectionResult", "Rally", "RallyDetector", "REGISTRY", "DEFAULT_DETECTOR", "get_detector"]
