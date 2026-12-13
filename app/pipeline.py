"""Video -> rallies cut + highlights reel (+ optional per-rally zip) + result.json."""
from __future__ import annotations

import json
import shutil
import zipfile
from pathlib import Path

from .config import DetectionSettings, hms_to_seconds
from .detectors import Rally, get_detector
from .media import ProgressFn, concat, cut_clip, probe, reframe_clip, thumbnail

LOGO_NAMES = ("logo.png", "logo.jpg", "logo.jpeg", "logo.webp")

# Bump whenever outputs change (new formats, encoding, selection logic). On startup, videos made by an older
# version are rebuilt automatically, so existing videos always get new features. Detection is cached, so a
# rebuild only re-cuts.
PIPELINE_VERSION = 2


def select_rallies(rallies: list[Rally], s: DetectionSettings) -> list[int]:
    """Indices kept for the main cut: length filters, then N longest / N shortest (union), chronological."""
    idx = [i for i, r in enumerate(rallies)
           if (s.keep_longer_than <= 0 or r.duration > s.keep_longer_than)
           and (s.keep_shorter_than <= 0 or r.duration < s.keep_shorter_than)]
    if s.longest_n > 0 or s.shortest_n > 0:
        by_len = sorted(idx, key=lambda i: rallies[i].duration)
        keep = set()
        if s.longest_n > 0:
            keep |= set(by_len[-s.longest_n:])
        if s.shortest_n > 0:
            keep |= set(by_len[: s.shortest_n])
        idx = sorted(keep)
    return idx


def break_after(rallies: list[Rally], duration: float) -> list[float]:
    """Seconds of dead time after each rally (end of video counts as a break)."""
    return [rallies[i + 1].start - r.end if i + 1 < len(rallies) else float("inf")
            for i, r in enumerate(rallies)]


def select_highlights(rallies: list[Rally], allowed: list[int], duration: float,
                      s: DetectionSettings) -> tuple[list[int], str]:
    lo, hi = hms_to_seconds(s.highlight_from), hms_to_seconds(s.highlight_to)
    window = [i for i in allowed if rallies[i].start >= lo and rallies[i].end <= hi]
    gaps = break_after(rallies, duration)
    if s.highlight_break_gap > 0:
        picked = [i for i in window if gaps[i] > s.highlight_break_gap]
        if picked:
            return picked, f"rallies before breaks > {s.highlight_break_gap:g}s"
    longest = sorted(window, key=lambda i: rallies[i].duration, reverse=True)[: max(s.highlight_count, 0)]
    return sorted(longest), f"{len(longest)} longest rallies (no rally preceded a long enough break)"


def split_by_duration(items: list[tuple[Path, float]], max_dur: float) -> list[list[Path]]:
    if max_dur <= 0:
        return [[p for p, _ in items]] if items else []
    parts, cur, acc = [], [], 0.0
    for p, d in items:
        if cur and acc + d > max_dur:
            parts.append(cur); cur, acc = [], 0.0
        cur.append(p); acc += d
    if cur:
        parts.append(cur)
    return parts


def write_outputs(name: str, items: list[tuple[Path, float]], out_dir: Path, max_dur: float) -> list[str]:
    parts = split_by_duration(items, max_dur)
    files = []
    for k, clips in enumerate(parts, 1):
        fn = f"{name}.mp4" if len(parts) == 1 else f"{name}_part{k}.mp4"
        concat(clips, out_dir / fn)
        files.append(fn)
    return files


def process_video(src: Path, out_dir: Path, s: DetectionSettings, progress: ProgressFn,
                  detector_name: str | None = None, logo: Path | None = None) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    clips_dir = out_dir / "clips"
    shutil.rmtree(clips_dir, ignore_errors=True)
    clips_dir.mkdir()
    (out_dir / "result.json").unlink(missing_ok=True)  # never leave a stale result next to new/partial outputs
    for f in [*out_dir.glob("rallies*.mp4"), *out_dir.glob("highlights*.mp4"), *out_dir.glob("shorts*.mp4"),
              out_dir / "clips.zip"]:
        f.unlink(missing_ok=True)

    progress("Reading video", 0.0)
    info = probe(src)
    if info.duration <= 0:
        raise ValueError("Could not read video duration")
    try:
        thumbnail(src, out_dir / "thumb.jpg", min(5.0, info.duration / 2), s.rotate)
    except Exception:
        pass

    detector = get_detector(detector_name)
    detector.cache_dir = out_dir
    det = detector.detect(src, info, s, lambda st, p: progress(st, 0.05 + 0.45 * p))
    rallies = det.rallies
    notes = list(det.notes)

    selected = select_rallies(rallies, s)
    highlights, hl_rule = select_highlights(rallies, selected, info.duration, s)
    last_hl = highlights[-1] if highlights else None

    # cut each needed clip once; the last highlight may need an extended variant
    jobs: dict[tuple[int, float], Path] = {}
    for i in selected:
        jobs[(i, 0.0)] = clips_dir / f"rally_{i + 1:04d}.mp4"
    for i in highlights:
        extra = s.highlight_last_pad if i == last_hl else 0.0
        jobs.setdefault((i, extra), clips_dir / (f"rally_{i + 1:04d}.mp4" if extra == 0 else f"rally_{i + 1:04d}_end.mp4"))
    for n, ((i, extra), path) in enumerate(sorted(jobs.items())):
        progress(f"Cutting rally {n + 1}/{len(jobs)}", 0.5 + 0.3 * n / max(len(jobs), 1))
        r = rallies[i]
        cut_clip(src, path, r.start, min(info.duration, r.end + extra), info.has_audio, s.crf, s.preset,
                 s.keep_4k, logo, s.logo_position, min(info.width, info.height), s.rotate)

    make_longform = s.make_longform or not s.make_shorts  # never produce nothing
    outputs: dict[str, list[str]] = {}
    hl_items = [(jobs[(i, s.highlight_last_pad if i == last_hl else 0.0)], i) for i in highlights]
    base_landscape = True
    if jobs:
        first = probe(next(iter(jobs.values())))
        base_landscape = first.width >= first.height

    def landscape(path: Path) -> Path:
        """Long-form must be 16:9 landscape; portrait clips are fitted onto a blurred 1920x1080 frame."""
        if base_landscape:
            return path
        dst = path.with_name(path.stem + "_16x9.mp4")
        if not dst.exists():
            reframe_clip(path, dst, 1920, 1080, "blur", info.has_audio, s.crf, s.preset)
        return dst

    if make_longform:
        progress("Building long-form videos", 0.82)
        if selected:
            outputs["rallies"] = write_outputs(
                "rallies", [(landscape(jobs[(i, 0.0)]), rallies[i].duration) for i in selected], out_dir,
                s.max_clip_duration)
        if highlights:
            outputs["highlights"] = write_outputs(
                "highlights", [(landscape(p), rallies[i].duration) for p, i in hl_items], out_dir,
                s.max_clip_duration)

    if s.make_shorts:
        src_items = hl_items or [(jobs[(i, 0.0)], i) for i in selected]
        vert: list[tuple[Path, float]] = []
        for n, (path, i) in enumerate(src_items):
            progress(f"Making short clip {n + 1}/{len(src_items)}", 0.85 + 0.1 * n / max(len(src_items), 1))
            d = probe(path).duration
            start = max(0.0, d - s.shorts_max) if s.shorts_max > 0 else 0.0  # keep the end: the point itself
            dst = path.with_name(path.stem + "_9x16.mp4")
            reframe_clip(path, dst, 1080, 1920, s.shorts_fit, info.has_audio, s.crf, s.preset,
                         start=start, duration=d - start if start else None)
            vert.append((dst, d - start))
        if vert:
            outputs["shorts"] = write_outputs("shorts", vert, out_dir, s.shorts_max)

    if s.separate_clips and selected:
        with zipfile.ZipFile(out_dir / "clips.zip", "w", zipfile.ZIP_STORED) as z:
            for i in selected:
                r = rallies[i]
                z.write(jobs[(i, 0.0)], f"rally_{i + 1:03d}_{int(r.start // 60):02d}m{int(r.start % 60):02d}s.mp4")
        outputs["clips_zip"] = ["clips.zip"]

    play = sum(rallies[i].duration for i in selected)
    sel, hl = set(selected), set(highlights)
    result = {
        "pipeline_version": PIPELINE_VERSION,
        "detector": detector.name,
        "method": det.method,
        "confidence": det.confidence,
        "notes": notes,
        "highlight_rule": hl_rule,
        "debug": det.debug,
        "settings": s.to_dict(),
        "source": {"duration": round(info.duration, 2), "width": info.width, "height": info.height,
                   "fps": round(info.fps, 2), "has_audio": info.has_audio},
        "stats": {
            "rally_count": len(selected),
            "detected_count": len(rallies),
            "highlight_count": len(highlights),
            "shorts_count": len(outputs.get("shorts", [])),
            "play_seconds": round(play, 1),
            "removed_seconds": round(info.duration - play, 1),
            "play_ratio": round(play / info.duration, 3),
            "longest_rally": round(max((rallies[i].duration for i in selected), default=0), 1),
        },
        "rallies": [dict(r.to_dict(i + 1), selected=i in sel, highlight=i in hl,
                         clip=f"clips/{jobs[(i, 0.0)].name}" if (i, 0.0) in jobs else None)
                    for i, r in enumerate(rallies)],
        "outputs": outputs,
    }
    (out_dir / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    progress("Done", 1.0)
    return result
