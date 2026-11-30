"""Small real video files for tests (needs ffmpeg)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


def make_video(path: Path, seconds: float = 2, size: str = "640x360", codec: str = "libx264",
               audio: str | None = "aac", pix_fmt: str = "yuv420p") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    command = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=duration={seconds}:size={size}:rate=30"]
    if audio:
        command += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}"]
    command += ["-c:v", codec, "-pix_fmt", pix_fmt, "-b:v", "4M"]
    if audio:
        command += ["-c:a", audio]
    command += ["-shortest", str(path)]
    subprocess.run(command, check=True)
    return path
