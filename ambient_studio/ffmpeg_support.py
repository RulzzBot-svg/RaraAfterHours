"""Locate FFmpeg and run it without loading frames into Python."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections import deque
from pathlib import Path


class FFmpegError(RuntimeError):
    pass


def find_ffmpeg() -> tuple[str, str]:
    ffmpeg = shutil.which("ffmpeg") or _windows_tool("ffmpeg.exe")
    ffprobe = shutil.which("ffprobe") or _windows_tool("ffprobe.exe")
    if not ffmpeg or not ffprobe:
        raise FFmpegError(
            "FFmpeg was not found on PATH. Install FFmpeg, then confirm with: ffmpeg -version"
        )
    return ffmpeg, ffprobe


def _windows_tool(name: str) -> str | None:
    """Find FFmpeg when a scheduled task or old terminal has a stale PATH."""
    if os.name != "nt":
        return None
    local = os.environ.get("LOCALAPPDATA", "")
    program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
    candidates = [
        Path(program_files) / "WinGet" / "Links" / name,
        Path(local) / "Microsoft" / "WinGet" / "Links" / name,
        Path(program_files) / "ffmpeg" / "bin" / name,
    ]
    winget_packages = Path(local) / "Microsoft" / "WinGet" / "Packages"
    if winget_packages.is_dir():
        candidates.extend(winget_packages.glob(f"Gyan.FFmpeg*/**/bin/{name}"))
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


def run(command: list[str], *, capture: bool = False) -> subprocess.CompletedProcess[str]:
    try:
        if capture:
            completed = subprocess.run(
                command,
                check=False,
                text=True,
                encoding="utf-8",
                errors="replace",
                capture_output=True,
            )
        else:
            tail: deque[str] = deque(maxlen=30)
            with subprocess.Popen(
                command,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            ) as proc:
                try:
                    assert proc.stderr is not None
                    for line in proc.stderr:
                        tail.append(line.rstrip("\r\n"))
                        sys.stderr.write(line)
                        sys.stderr.flush()
                    code = proc.wait()
                except BaseException:
                    proc.kill()
                    proc.wait()
                    raise
            completed = subprocess.CompletedProcess(command, code, None, "\n".join(tail))
    except OSError as exc:
        raise FFmpegError(f"Could not start {command[0]}: {exc}") from exc
    if completed.returncode != 0:
        detail = "\n".join((completed.stderr or completed.stdout or "").splitlines()[-30:])
        message = f"Command failed ({completed.returncode}): {' '.join(command)}"
        if detail:
            message = f"{message}\nLast 30 lines of stderr:\n{detail}"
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
