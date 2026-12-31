"""Run and print individual FFmpeg commands."""

from __future__ import annotations

import json
import math
import os
import shlex
import subprocess
import sys
import tempfile
from collections import deque
from pathlib import Path

from ambient_studio.ffmpeg_support import FFmpegError, find_ffmpeg


def display_command(command: list[str]) -> str:
    if os.name == "nt":
        parts = []
        for arg in command:
            if arg and all(c.isalnum() or c in "_-./:\\" for c in arg):
                parts.append(arg)
            else:
                parts.append("'" + arg.replace("'", "''") + "'")
        return "& " + " ".join(parts)
    return shlex.join(command)


def execute(command: list[str], *, live: bool = False) -> str:
    tail: deque[str] = deque(maxlen=30)
    collected: list[str] = []
    try:
        with tempfile.TemporaryFile() as stdout:
            proc = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=stdout,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            try:
                assert proc.stderr is not None
                for line in proc.stderr:
                    line = line.rstrip("\r\n")
                    tail.append(line)
                    if not live:
                        collected.append(line)
                    elif line.strip():
                        print(line, file=sys.stderr, flush=True)
                code = proc.wait()
            except BaseException:
                proc.kill()
                proc.wait()
                raise
            finally:
                if proc.stderr is not None:
                    proc.stderr.close()
            stdout.seek(0)
            output = stdout.read().decode("utf-8", errors="replace")
    except OSError as exc:
        raise FFmpegError(f"Could not start {command[0]}: {exc}") from exc
    if code != 0:
        detail = "\n".join(tail)
        raise FFmpegError(
            f"Command failed ({code}): {display_command(command)}\n"
            f"Last 30 lines of stderr:\n{detail}"
        )
    return output if Path(command[0]).stem.lower() == "ffprobe" else "\n".join(collected)


def probe(path: Path) -> dict:
    _, ffprobe = find_ffmpeg()
    raw = execute(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration,format_name:stream=index,codec_type,codec_name,width,height,pix_fmt,"
            "sample_rate,channels,channel_layout,duration,r_frame_rate,nb_frames,color_range",
            "-of",
            "json",
            str(path),
        ]
    )
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise FFmpegError(f"Could not read media information for {path}") from exc


def stream(info: dict, kind: str, path: Path) -> dict:
    for item in info.get("streams", []):
        if item.get("codec_type") == kind:
            return item
    raise FFmpegError(f"{path} has no {kind} stream")


def duration_of(info: dict, path: Path, kind: str | None = None) -> float:
    values = []
    if kind:
        values.append(stream(info, kind, path).get("duration"))
    values.append(info.get("format", {}).get("duration"))
    for value in values:
        try:
            result = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(result) and result > 0:
            return result
    raise FFmpegError(f"{path} has no usable duration")


def ffmpeg_base() -> list[str]:
    ffmpeg, _ = find_ffmpeg()
    return [ffmpeg, "-hide_banner", "-nostdin", "-y", "-loglevel", "warning", "-stats"]


def analysis_base(path: Path) -> list[str]:
    ffmpeg, _ = find_ffmpeg()
    return [ffmpeg, "-hide_banner", "-nostdin", "-nostats", "-i", str(path)]


def partial_path(path: Path) -> Path:
    return path.with_name(f"{path.stem}.partial{path.suffix}")
