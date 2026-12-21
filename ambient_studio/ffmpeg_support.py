"""Locate FFmpeg and run it without loading frames into Python."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path


class FFmpegError(RuntimeError):
    pass


def find_ffmpeg() -> tuple[str, str]:
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        raise FFmpegError(
            "FFmpeg was not found on PATH. Install FFmpeg, then confirm with: ffmpeg -version"
        )
    return ffmpeg, ffprobe


def run(command: list[str], *, capture: bool = False) -> subprocess.CompletedProcess[str]:
    try:
        completed = subprocess.run(
            command,
            check=False,
            text=True,
            capture_output=capture,
        )
    except OSError as exc:
        raise FFmpegError(f"Could not start {command[0]}: {exc}") from exc
    if completed.returncode != 0:
        detail = ""
        if capture:
            detail = (completed.stderr or completed.stdout or "").strip()
        message = f"Command failed ({completed.returncode}): {' '.join(command)}"
        if detail:
            message = f"{message}\n{detail[-4000:]}"
        raise FFmpegError(message)
    return completed


def probe_duration(path: Path) -> float:
    _, ffprobe = find_ffmpeg()
    completed = run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        capture=True,
    )
    raw = (completed.stdout or "").strip()
    try:
        duration = float(raw)
    except ValueError as exc:
        raise FFmpegError(f"Could not read duration for {path}: {raw or 'empty'}") from exc
    if duration <= 0:
        raise FFmpegError(f"{path} has no usable duration")
    return duration


def probe_summary(path: Path) -> dict:
    _, ffprobe = find_ffmpeg()
    completed = run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration,size,bit_rate:stream=codec_type,codec_name,width,height,pix_fmt,sample_rate,channels",
            "-of",
            "json",
            str(path),
        ],
        capture=True,
    )
    return json.loads(completed.stdout)


def ffmpeg_version() -> str:
    ffmpeg, _ = find_ffmpeg()
    completed = run([ffmpeg, "-version"], capture=True)
    return (completed.stdout or "").splitlines()[0]
