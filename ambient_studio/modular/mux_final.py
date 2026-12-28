"""Stage 3: create the full audio track and mux it with copied video."""

from __future__ import annotations

from pathlib import Path

from ambient_studio.ffmpeg_support import FFmpegError
from ambient_studio.modular.build_loop import audio_encoding, check_aac, check_video, mix_arguments, mix_settings
from ambient_studio.modular.process import duration_of, ffmpeg_base, probe, stream
from ambient_studio.modular.state import Context, digest


def available_output(ctx: Context) -> Path:
    job = ctx.job
    if job.swap_video:
        preferred = job.work_dir / f"{job.swap_video.stem}-audio-swap.mp4"
    else:
        preferred = job.output_dir / job.output_name
    inputs = {path.resolve() for path in job.inputs()}
    candidate = preferred
    index = 2
    while candidate.exists() or candidate.resolve() in inputs:
        candidate = preferred.with_name(f"{preferred.stem}-v{index}{preferred.suffix}")
        index += 1
    return candidate


def mux_final(ctx: Context, stems: list[Path], visual: Path | None) -> Path:
    job = ctx.job
    swapping = job.swap_video is not None
    prefix = "swap" if swapping else "mux_final"
    duration = job.info["swap"]["duration"] if swapping else job.duration
    audio = job.work_dir / ("swap-audio.m4a" if swapping else "full-audio.m4a")

    def make_audio() -> dict:
        ctx.encode(
            [
                *ffmpeg_base(),
                *mix_arguments(ctx, stems, duration, fades=True),
                *audio_encoding(job),
            ],
            audio,
        )
        if not ctx.dry_run:
            check_aac(probe(audio), audio, duration)
        return {}

    audio_settings = {
        **mix_settings(ctx),
        "duration": duration,
        "bitrate": job.audio_bitrate,
    }
    audio_step = f"{prefix}.audio"
    ctx.step(audio_step, audio_settings, lambda: [audio], make_audio)

    if swapping:
        source = job.swap_video
        assert source is not None
        visual_key = {"swap": str(source), "sha256": ctx.input_hash(source)}
    else:
        if visual is None:
            raise ValueError("mux_final requires a validated visual loop")
        source = visual
        visual_key = {"visual": ctx.fingerprints["build_loop.visual"]}

    final_step = f"{prefix}.final"
    settings = {
        **visual_key,
        "audio": ctx.fingerprints[audio_step],
        "duration": duration,
        "output_name": job.output_name,
    }
    fingerprint = digest({"version": 1, **settings})
    if not ctx.force and ctx.valid(final_step, fingerprint):
        output = Path(ctx.record(final_step)["data"]["output"])
    else:
        output = available_output(ctx)

    def make_final() -> dict:
        args = [*ffmpeg_base()]
        if not swapping:
            args += ["-stream_loop", "-1"]
        args += [
            "-i", str(source),
            "-i", str(audio),
            "-map", "0:v:0", "-map", "1:a:0",
            "-c:v", "copy", "-c:a", "copy",
            "-t", f"{duration:.6f}",
            "-movflags", "+faststart",
        ]
        ctx.encode(args, output)
        if not ctx.dry_run:
            if swapping:
                info = probe(output)
                original = stream(probe(source), "video", source)
                copied = stream(info, "video", output)
                if copied.get("codec_name") != original.get("codec_name"):
                    raise FFmpegError(f"{output} video codec changed during audio swap")
                actual = duration_of(info, output, "video")
                if abs(actual - duration) > 0.2:
                    raise FFmpegError(f"{output} video is {actual:.3f}s; expected {duration:.3f}s")
                check_aac(info, output, duration)
            else:
                check_video(output, job, duration, audio=True)
        return {"output": str(output)}

    ctx.step(final_step, settings, lambda: [output], make_final)
    return output
