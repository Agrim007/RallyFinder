"""ffmpeg/ffprobe helpers: probe, streaming decode, cut, concat."""
from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator

import numpy as np

from .config import FFMPEG, FFPROBE

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # hide console windows on Windows


class MediaError(RuntimeError):
    pass


@dataclass
class ProbeInfo:
    duration: float
    has_audio: bool
    width: int
    height: int
    fps: float


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    p = subprocess.run(cmd, capture_output=True, creationflags=_NO_WINDOW)
    if p.returncode != 0:
        raise MediaError(f"{cmd[0]} failed: {p.stderr.decode(errors='ignore')[-800:]}")
    return p


_CFR_FLAG: list[str] | None = None


def cfr_flag() -> list[str]:
    """`-fps_mode cfr` on ffmpeg >= 5.1, `-vsync cfr` on older builds."""
    global _CFR_FLAG
    if _CFR_FLAG is None:
        try:
            first = _run([FFMPEG, "-version"]).stdout.decode(errors="ignore").split()
            ver = first[2] if len(first) > 2 else ""
            major, minor = (int(x) for x in (ver.lstrip("n").split(".") + ["0"])[:2])
            new = (major, minor) >= (5, 1)
        except (ValueError, MediaError, OSError):
            new = True  # git/nightly builds have non-numeric versions and are recent
        _CFR_FLAG = ["-fps_mode", "cfr"] if new else ["-vsync", "cfr"]
    return _CFR_FLAG


def check_ffmpeg() -> str | None:
    """Return None if ffmpeg/ffprobe work, else an error message."""
    try:
        _run([FFMPEG, "-version"])
        _run([FFPROBE, "-version"])
        return None
    except (OSError, MediaError) as e:
        return f"ffmpeg/ffprobe not available: {e}"


def probe(path: Path) -> ProbeInfo:
    out = _run([FFPROBE, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)])
    meta = json.loads(out.stdout)
    streams = meta.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    if v is None:
        raise MediaError("No video stream found")
    a = any(s.get("codec_type") == "audio" for s in streams)
    dur = float(meta.get("format", {}).get("duration") or v.get("duration") or 0)
    num, _, den = (v.get("avg_frame_rate") or "0/1").partition("/")
    fps = float(num) / float(den or 1) if float(den or 1) else 0.0
    return ProbeInfo(dur, a, int(v.get("width", 0)), int(v.get("height", 0)), fps)


def _stream(cmd: list[str], chunk_bytes: int) -> Iterator[bytes]:
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=_NO_WINDOW)
    try:
        assert p.stdout is not None
        while True:
            buf = p.stdout.read(chunk_bytes)
            if not buf:
                break
            yield buf
    finally:
        if p.stdout:
            p.stdout.close()
        p.wait()


def iter_audio(path: Path, sr: int, block_seconds: float = 10.0) -> Iterator[np.ndarray]:
    """Mono float32 audio blocks in [-1, 1]."""
    cmd = [FFMPEG, "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"]
    n = int(sr * block_seconds) * 2
    carry = b""
    for buf in _stream(cmd, n):
        buf = carry + buf
        usable = len(buf) - (len(buf) % 2)
        carry = buf[usable:]
        if usable:
            yield np.frombuffer(buf[:usable], dtype="<i2").astype(np.float32) / 32768.0


def iter_gray_frames(path: Path, fps: float, width: int = 160) -> Iterator[np.ndarray]:
    """Downscaled grayscale frames (uint8, HxW) sampled at `fps`."""
    info = probe(path)
    h = int(round(info.height * width / max(info.width, 1) / 2)) * 2 or 90
    cmd = [FFMPEG, "-v", "error", "-i", str(path), "-an",
           "-vf", f"fps={fps},scale={width}:{h},format=gray", "-f", "rawvideo", "-"]
    size = width * h
    carry = b""
    for buf in _stream(cmd, size * 50):
        buf = carry + buf
        k = len(buf) // size
        for i in range(k):
            yield np.frombuffer(buf[i * size:(i + 1) * size], dtype=np.uint8).reshape(h, width)
        carry = buf[k * size:]


ROTATE_VF = {90: "transpose=1,", 180: "hflip,vflip,", 270: "transpose=2,"}


def thumbnail(src: Path, dst: Path, at: float, rotate: int = 0) -> None:
    _run([FFMPEG, "-y", "-v", "error", "-ss", f"{max(at, 0):.2f}", "-i", str(src),
          "-frames:v", "1", "-vf", f"{ROTATE_VF.get(rotate, '')}scale=480:-2", str(dst)])


LOGO_XY = {
    "left-top": "20:20", "right-top": "W-w-20:20",
    "left-bottom": "20:H-h-20", "right-bottom": "W-w-20:H-h-20",
}


def cut_clip(src: Path, dst: Path, start: float, end: float, has_audio: bool, crf: int, preset: str,
             keep_4k: bool = False, logo: Path | None = None, logo_position: str = "left-top",
             src_height: int = 0, rotate: int = 0) -> None:
    """Frame-accurate re-encoded clip with uniform params so clips from one source concat losslessly."""
    rot = ROTATE_VF.get(rotate, "")
    # cap the short side at 1080 so both landscape and portrait outputs end up "1080p"
    scale = rot + ("scale=trunc(iw/2)*2:trunc(ih/2)*2" if keep_4k else
                   "scale='if(gt(iw,ih),-2,min(1080,trunc(iw/2)*2))':'if(gt(iw,ih),min(1080,trunc(ih/2)*2),-2)'")
    cmd = [FFMPEG, "-y", "-v", "error", "-ss", f"{start:.3f}", "-t", f"{end - start:.3f}", "-i", str(src)]
    if logo is not None and logo.exists():
        out_h = min(src_height, 1080) if not keep_4k else src_height
        lh = max(24, int(out_h * 0.10)) if out_h else 96
        cmd += ["-loop", "1", "-i", str(logo),
                "-filter_complex",
                f"[0:v]{scale}[b];[1:v]scale=-2:{lh},format=rgba[l];"
                f"[b][l]overlay={LOGO_XY.get(logo_position, LOGO_XY['left-top'])}:shortest=1,format=yuv420p[v]",
                "-map", "[v]"]
    else:
        cmd += ["-map", "0:v:0", "-vf", f"{scale},format=yuv420p"]
    cmd += ["-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p", *cfr_flag()]
    if has_audio:
        cmd += ["-map", "0:a:0", "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2"]
    cmd += ["-movflags", "+faststart", str(dst)]
    _run(cmd)


def concat(clips: list[Path], dst: Path) -> None:
    if not clips:
        raise MediaError("Nothing to concatenate")
    lst = dst.with_suffix(".txt")
    lst.write_text("".join(f"file '{c.resolve().as_posix()}'\n" for c in clips), encoding="utf-8")
    try:
        _run([FFMPEG, "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
              "-c", "copy", "-movflags", "+faststart", str(dst)])
    finally:
        lst.unlink(missing_ok=True)


ProgressFn = Callable[[str, float], None]
