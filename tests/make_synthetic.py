"""Generate a synthetic match: known rallies (clicks + motion) and a decoy click chain with a static scene.

Usage: python tests/make_synthetic.py out.mp4
"""
from __future__ import annotations

import subprocess
import sys
import wave
from pathlib import Path

import numpy as np

DURATION = 90
RALLIES = [(5, 15), (25, 32), (45, 60)]   # ground truth: clicks + motion
DECOY = (70, 76)                           # clicks, no motion -> should be rejected
SR = 48000


def make_audio(path: Path, seed: int = 0) -> None:
    rng = np.random.default_rng(seed)
    x = rng.normal(0, 0.01, DURATION * SR).astype(np.float32)  # room noise
    click = (np.exp(-np.arange(240) / 30) * np.sin(2 * np.pi * 3500 * np.arange(240) / SR)).astype(np.float32)
    for a, b in RALLIES + [DECOY]:
        t = a
        while t < b:
            i = int(t * SR)
            x[i:i + click.size] += 0.6 * click
            t += rng.uniform(0.35, 0.75)
    pcm = (np.clip(x, -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR); w.writeframes(pcm.tobytes())


def main(out: str) -> None:
    out_p = Path(out)
    wav = out_p.with_suffix(".wav")
    make_audio(wav)
    enable = "+".join(f"between(t,{a},{b})" for a, b in RALLIES)
    subprocess.run([
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", f"color=c=0x1d5c3a:s=640x360:d={DURATION}:r=30",
        "-f", "lavfi", "-i", f"testsrc2=s=320x180:d={DURATION}:r=30",
        "-i", str(wav),
        "-filter_complex", f"[0][1]overlay=x=160:y=90:enable='{enable}'[v]",
        "-map", "[v]", "-map", "2:a", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest", str(out_p),
    ], check=True)
    wav.unlink()


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "synthetic.mp4")
