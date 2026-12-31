"""Stage 1: convert ambient stems into consistent, seamless WAV files."""

from __future__ import annotations

import math
import re
from pathlib import Path

from ambient_studio.ffmpeg_support import FFmpegError
from ambient_studio.modular.process import analysis_base, duration_of, ffmpeg_base, probe, stream
from ambient_studio.modular.state import Context, write_json

SAMPLE_RATE = 48000
AUDIO_FORMAT = "aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"
SILENCE_DB = -50
SILENCE_SECONDS = 0.2


def stem_path(ctx: Context, index: int) -> Path:
    return ctx.job.work_dir / "audio" / f"stem-{index + 1:02d}.wav"


def audio_fingerprint(ctx: Context) -> dict:
    return {
        "stems": [
            {"path": str(stem.path), "sha256": ctx.input_hash(stem.path)}
            for stem in ctx.job.stems
        ]
    }


def silence_bounds(log: str, duration: float) -> tuple[float, float]:
    intervals: list[tuple[float, float]] = []
    start = None
    for match in re.finditer(r"silence_(start|end):\s*(-?[\d.]+)", log):
        kind, raw = match.groups()
        value = max(0.0, float(raw))
        if kind == "start":
            start = value
        elif start is not None:
            intervals.append((start, value))
            start = None
    if start is not None:
        intervals.append((start, duration))

    begin, end = 0.0, duration
    if intervals and intervals[0][0] <= 0.01:
        begin = intervals[0][1]
    if intervals and intervals[-1][1] >= duration - 0.05:
        end = intervals[-1][0]
    if end - begin < 0.5:
        raise FFmpegError("Audio is silent or contains less than 0.5 seconds of audible sound")
    return begin, end


def parse_loudness(log: str) -> dict:
    summary = log.rsplit("Summary:", 1)[-1]
    integrated = re.findall(r"\bI:\s*(-?inf|-?[\d.]+)\s*LUFS", summary, re.IGNORECASE)
    peaks = re.findall(r"\bPeak:\s*(-?inf|-?[\d.]+)\s*dBFS", summary, re.IGNORECASE)
    if not integrated or not peaks:
        raise FFmpegError("FFmpeg did not report loudness and peak statistics")
    lufs = float(integrated[-1])
    peak = float(peaks[-1])
    return {
        "lufs": lufs if math.isfinite(lufs) else None,
        "true_peak_db": peak if math.isfinite(peak) else None,
    }


def measure(ctx: Context, path: Path, label: str, *, detect_silence: bool = False) -> tuple[dict, str]:
    filters = []
    if detect_silence:
        filters.append(f"silencedetect=noise={SILENCE_DB}dB:d={SILENCE_SECONDS}")
    filters.append("ebur128=peak=true:framelog=quiet")
    command = [
        *analysis_base(path),
        "-map", "0:a:0",
        "-af", ",".join(filters),
        "-f", "null", "-",
    ]
    log = ctx.command(command)
    if ctx.dry_run:
        return {}, log
    stats = parse_loudness(log)
    print(
        f"[{ctx.job.id}] {label}: {stats['lufs']} LUFS, true peak {stats['true_peak_db']} dBFS",
        flush=True,
    )
    return stats, log


def check_wav(path: Path, expected: float | None = None) -> float:
    info = probe(path)
    audio = stream(info, "audio", path)
    if (
        audio.get("codec_name") != "pcm_s16le"
        or str(audio.get("sample_rate")) != "48000"
        or audio.get("channels") != 2
        or audio.get("channel_layout") not in (None, "unknown", "stereo")
    ):
        raise FFmpegError(f"{path} must be 48000 Hz stereo PCM WAV; found {audio}")
    duration = duration_of(info, path, "audio")
    if expected is not None and abs(duration - expected) > 0.01:
        raise FFmpegError(f"{path} is {duration:.3f}s; expected {expected:.3f}s")
    return duration


def normalize_audio(ctx: Context, *, require: bool = False) -> list[Path]:
    job = ctx.job
    outputs = [stem_path(ctx, i) for i in range(len(job.stems))]
    report = job.work_dir / "audio" / "loudness.json"

    def action() -> dict:
        results = []
        for index, stem in enumerate(job.stems):
            source_duration = job.info[str(stem.path)]["duration"]
            source_stats, log = measure(ctx, stem.path, f"{stem.path.name} input", detect_silence=True)
            begin, end = 0.0, source_duration
            gain = 0.0
            if not ctx.dry_run:
                try:
                    begin, end = silence_bounds(log, source_duration)
                except FFmpegError as exc:
                    raise FFmpegError(f"{stem.path}: {exc}") from exc
                lufs = source_stats.get("lufs")
                peak = source_stats.get("true_peak_db")
                if lufs is not None and lufs > -70:
                    gain = max(-12.0, min(18.0, -23.0 - lufs))
                    if peak is not None:
                        gain = min(gain, -3.0 - peak)

            start_sample = round(begin * SAMPLE_RATE)
            end_sample = round(end * SAMPLE_RATE)
            length = end_sample - start_sample
            fade = min(round(1.5 * SAMPLE_RATE), length // 4)
            middle_end = length - fade

            graph = (
                f"[0:a:0]aresample=48000,{AUDIO_FORMAT},"
                f"atrim=start_sample={start_sample}:end_sample={end_sample},"
                f"asetpts=PTS-STARTPTS,volume={gain:.2f}dB,asplit=3[mid_src][tail_src][head_src];"
                f"[mid_src]atrim=start_sample={fade}:end_sample={middle_end},asetpts=PTS-STARTPTS[mid];"
                f"[tail_src]atrim=start_sample={middle_end}:end_sample={length},asetpts=PTS-STARTPTS[tail];"
                f"[head_src]atrim=start_sample=0:end_sample={fade},asetpts=PTS-STARTPTS[head];"
                f"[tail][head]acrossfade=ns={fade}:c1=tri:c2=tri[join];"
                f"[mid][join]concat=n=2:v=0:a=1,"
                f"aformat=sample_fmts=s16:sample_rates=48000:channel_layouts=stereo[out]"
            )
            output = outputs[index]
            ctx.encode(
                [
                    *ffmpeg_base(), "-i", str(stem.path),
                    "-filter_complex", graph,
                    "-map", "[out]", "-vn",
                    "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le",
                ],
                output,
            )
            expected = (length - fade) / SAMPLE_RATE
            if not ctx.dry_run:
                check_wav(output, expected)
            stats, _ = measure(ctx, output, f"{stem.path.name} normalized")
            results.append(
                {
                    "source": str(stem.path),
                    "output": str(output),
                    "trim_start": begin,
                    "trim_end": end,
                    "crossfade_seconds": fade / SAMPLE_RATE,
                    "gain_db": round(gain, 2),
                    "duration": expected,
                    "input": source_stats,
                    "normalized": stats,
                }
            )
        if not ctx.dry_run:
            write_json(report, {"stems": results})
        return {"stems": results}

    ctx.step(
        "normalize_audio",
        audio_fingerprint(ctx),
        lambda: [*outputs, report],
        action,
        require=require,
    )
    return outputs
