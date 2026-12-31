"""Stage 2: build and validate the 60-second audio and visual loop."""

from __future__ import annotations

import math
from pathlib import Path

from ambient_studio.config import (
    AudioConfig, EncodeConfig, MotionConfig, RainOverlayConfig, RenderConfig, VideoConfig,
)
from ambient_studio.ffmpeg_support import FFmpegError, find_ffmpeg
from ambient_studio.modular.manifest import Job
from ambient_studio.modular.normalize_audio import AUDIO_FORMAT, SAMPLE_RATE, check_wav, measure
from ambient_studio.modular.process import duration_of, ffmpeg_base, probe, stream
from ambient_studio.modular.state import Context
from ambient_studio.visuals import video_chain

LOOP_SECONDS = 60


def visual_path(ctx: Context) -> Path:
    return ctx.job.work_dir / "visual-loop.mp4"


def audio_loop_path(ctx: Context) -> Path:
    return ctx.job.work_dir / "audio-loop.wav"


def preview_path(ctx: Context) -> Path:
    return ctx.job.work_dir / "preview-60s.mp4"


def check_encoder(encoder: str) -> None:
    if encoder not in available_encoders():
        raise FFmpegError(f"This FFmpeg installation does not provide the {encoder} encoder")


def available_encoders() -> set[str]:
    import subprocess

    ffmpeg, _ = find_ffmpeg()
    command = [ffmpeg, "-hide_banner", "-encoders"]
    try:
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace")
    except OSError as exc:
        raise FFmpegError(f"Could not start {ffmpeg}: {exc}") from exc
    if result.returncode:
        tail = "\n".join(result.stderr.splitlines()[-30:])
        raise FFmpegError(f"Command failed ({result.returncode}): {' '.join(command)}\n{tail}")
    names = set()
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2:
            names.add(parts[1])
    return names


def video_encoding(job: Job) -> list[str]:
    encoder = job.encoder
    args = ["-c:v", encoder]
    if encoder == "libx264":
        args += ["-preset", "veryfast", "-crf", "21"]
    elif encoder == "h264_nvenc":
        args += ["-preset", "p4", "-rc", "vbr", "-cq", "21", "-b:v", "4000k"]
    elif encoder == "h264_qsv":
        args += ["-preset", "veryfast", "-b:v", "4000k"]
    elif encoder == "h264_amf":
        args += ["-quality", "balanced", "-rc", "vbr_peak", "-b:v", "4000k"]
    else:
        args += ["-b:v", "4000k"]
    args += [
        "-maxrate", "6000k", "-bufsize", "12000k",
        "-pix_fmt", "yuv420p", "-profile:v", "high",
        "-r", str(job.fps),
        "-g", str(job.fps * 2),
        "-bf", "0",
    ]
    return args


def audio_encoding(job: Job) -> list[str]:
    return ["-c:a", "aac", "-b:a", job.audio_bitrate, "-ar", "48000", "-ac", "2"]


def mix_arguments(ctx: Context, stems: list[Path], duration: float, *, seamless: bool = False, fades: bool = False) -> list[str]:
    job = ctx.job
    args: list[str] = []
    filters: list[str] = []
    fade_samples = SAMPLE_RATE if seamless else 0
    target = round(duration * SAMPLE_RATE)
    source_samples = target + fade_samples

    rain_count = len(job.rain_stems)
    rain_scale = 1 / math.sqrt(rain_count) if rain_count else 1.0
    for index, (path, stem) in enumerate(zip(stems, job.stems)):
        args += ["-stream_loop", "-1", "-i", str(path)]
        volume = stem.volume * (rain_scale if index < rain_count else 1.0)
        filters.append(
            f"[{index}:a]aresample=48000,{AUDIO_FORMAT},"
            f"atrim=end_sample={source_samples},asetpts=PTS-STARTPTS,volume={volume:.5f}[a{index}]"
        )
    labels = "".join(f"[a{i}]" for i in range(len(stems)))
    mix = (
        f"{labels}amix=inputs={len(stems)}:duration=longest:dropout_transition=0:normalize=0,"
        if len(stems) > 1
        else f"{labels}anull,"
    )
    mix += "alimiter=limit=0.89:level=false:latency=true," + AUDIO_FORMAT
    if fades:
        fade_in = min(3.0, duration / 4)
        fade_out = min(6.0, duration / 4)
        mix += (
            f",afade=t=in:st=0:d={fade_in:.3f},"
            f"afade=t=out:st={duration - fade_out:.3f}:d={fade_out:.3f}"
        )
    if seamless:
        filters.append(mix + ",asplit=3[mid_src][tail_src][head_src]")
        filters.append(
            f"[mid_src]atrim=start_sample={fade_samples}:end_sample={target},asetpts=PTS-STARTPTS[mid]"
        )
        filters.append(
            f"[tail_src]atrim=start_sample={target}:end_sample={source_samples},asetpts=PTS-STARTPTS[tail]"
        )
        filters.append(
            f"[head_src]atrim=start_sample=0:end_sample={fade_samples},asetpts=PTS-STARTPTS[head]"
        )
        filters.append(f"[tail][head]acrossfade=ns={fade_samples}:c1=tri:c2=tri[join]")
        filters.append(
            f"[mid][join]concat=n=2:v=0:a=1,atrim=end_sample={target},{AUDIO_FORMAT}[aout]"
        )
    else:
        filters.append(mix + f",atrim=end_sample={target}[aout]")
    return [*args, "-filter_complex", ";".join(filters), "-map", "[aout]"]


def short_size(job: Job) -> tuple[int, int]:
    """Vertical 9:16 frame for YouTube Shorts, matching the long video's pixel count on each side."""
    return job.height, job.width


def short_preview_filter(job: Job) -> str:
    """Keep the full scene visible in the middle of a 9:16 frame, with a blurred copy behind it."""
    width, height = short_size(job)
    return (
        f"[0:v]split=2[short_bg][short_fg];"
        f"[short_bg]scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},boxblur=20:2,eq=brightness=-0.06,setsar=1[short_back];"
        f"[short_fg]scale={width}:-2,setsar=1[short_front];"
        f"[short_back][short_front]overlay=(W-w)/2:(H-h)/2,format=yuv420p,setsar=1[vshort]"
    )


def check_video(
    path: Path,
    job: Job,
    expected: float,
    *,
    audio: bool,
    exact_frames: bool = False,
    size: tuple[int, int] | None = None,
) -> None:
    info = probe(path)
    video = stream(info, "video", path)
    expected_size = size or (job.width, job.height)
    if (video.get("width"), video.get("height")) != expected_size:
        raise FFmpegError(f"{path} has unexpected dimensions: {video.get('width')}x{video.get('height')}")
    if video.get("codec_name") != "h264" or video.get("pix_fmt") != "yuv420p":
        raise FFmpegError(f"{path} must be H.264 yuv420p")
    rate = video.get("r_frame_rate", "0/1")
    try:
        num, den = rate.split("/")
        fps = float(num) / float(den)
    except (ValueError, ZeroDivisionError) as exc:
        raise FFmpegError(f"{path} has an invalid frame rate: {rate}") from exc
    if abs(fps - job.fps) > 0.01:
        raise FFmpegError(f"{path} is {fps:g} fps; expected {job.fps}")
    duration = duration_of(info, path, "video")
    tolerance = 2 / job.fps + 0.05
    if abs(duration - expected) > tolerance:
        raise FFmpegError(f"{path} video is {duration:.3f}s; expected {expected:.3f}s")
    if exact_frames:
        frames = video.get("nb_frames")
        if frames not in (None, "N/A") and int(frames) != round(expected * job.fps):
            raise FFmpegError(f"{path} has {frames} frames; expected {round(expected * job.fps)}")
    if audio:
        check_aac(info, path, expected)


def check_aac(info: dict, path: Path, expected: float) -> None:
    audio = stream(info, "audio", path)
    if (
        audio.get("codec_name") != "aac"
        or str(audio.get("sample_rate")) != "48000"
        or audio.get("channels") != 2
    ):
        raise FFmpegError(f"{path} must contain 48000 Hz stereo AAC audio")
    duration = duration_of(info, path, "audio")
    if abs(duration - expected) > 0.15:
        raise FFmpegError(f"{path} audio is {duration:.3f}s; expected {expected:.3f}s")


def mix_settings(ctx: Context) -> dict:
    return {
        "audio": ctx.fingerprints["normalize_audio"],
        "volumes": [stem.volume for stem in ctx.job.stems],
        "rain_count": len(ctx.job.rain_stems),
    }


def build_loop(ctx: Context, stems: list[Path], *, require: bool = False) -> tuple[Path, Path]:
    job = ctx.job
    visual = visual_path(ctx)
    audio = audio_loop_path(ctx)
    preview = preview_path(ctx)

    def make_visual() -> dict:
        overlay = job.rain_overlay if job.motion_mode == "rain_overlay" else None
        config = RenderConfig(
            path=job.work_dir / "manifest",
            title=job.id,
            output=visual,
            duration=LOOP_SECONDS,
            video=VideoConfig(
                scene=job.scene_image,
                width=job.width,
                height=job.height,
                fps=job.fps,
                fade_in=0,
                fade_out=0,
                motion=MotionConfig(
                    enabled=job.motion_mode == "subtle_pan",
                    zoom=1.04,
                    drift=0.35,
                    cycle_seconds=LOOP_SECONDS,
                    light_breathing=0,
                    vignette=False,
                ),
                rain_overlay=RainOverlayConfig(
                    enabled=overlay is not None,
                    path=overlay,
                    opacity=job.rain_opacity,
                ),
            ),
            audio=AudioConfig(),
            encode=EncodeConfig(),
        )
        args = [
            *ffmpeg_base(),
            "-loop", "1", "-framerate", str(job.fps), "-t", str(LOOP_SECONDS),
            "-i", str(job.scene_image),
        ]
        if overlay:
            args += ["-stream_loop", "-1", "-i", str(overlay)]
        graph = video_chain(
            config,
            LOOP_SECONDS,
            1 if overlay else None,
            cycle_seconds=LOOP_SECONDS,
            fades=False,
            seamless_overlay=overlay is not None,
        )
        # JPEG images are full range. Convert them to standard limited-range video.
        graph += ";[vout]scale=in_range=auto:out_range=tv,format=yuv420p,setparams=range=limited[vfinal]"
        ctx.encode(
            [
                *args, "-filter_complex", graph, "-map", "[vfinal]", "-an",
                *video_encoding(job), "-color_range", "tv",
                "-frames:v", str(LOOP_SECONDS * job.fps),
                "-movflags", "+faststart",
            ],
            visual,
        )
        if not ctx.dry_run:
            check_video(visual, job, LOOP_SECONDS, audio=False, exact_frames=True)
        return {}

    def make_audio() -> dict:
        ctx.encode(
            [
                *ffmpeg_base(),
                *mix_arguments(ctx, stems, LOOP_SECONDS, seamless=True),
                "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le",
            ],
            audio,
        )
        if not ctx.dry_run:
            check_wav(audio, LOOP_SECONDS)
        stats, _ = measure(ctx, audio, "60-second audio loop")
        return {"loudness": stats}

    def make_preview() -> dict:
        # The long video stays 16:9. Only the 60-second preview is vertical for Shorts.
        ctx.encode(
            [
                *ffmpeg_base(),
                "-i", str(visual), "-i", str(audio),
                "-filter_complex", short_preview_filter(job),
                "-map", "[vshort]", "-map", "1:a:0",
                *video_encoding(job), "-color_range", "tv",
                *audio_encoding(job),
                "-t", str(LOOP_SECONDS), "-movflags", "+faststart",
            ],
            preview,
        )
        if not ctx.dry_run:
            check_video(preview, job, LOOP_SECONDS, audio=True, exact_frames=True, size=short_size(job))
        # Decode the complete preview to catch damaged streams before a long render.
        ctx.command(
            [*ffmpeg_base(), "-xerror", "-i", str(preview), "-map", "0:v:0", "-map", "0:a:0", "-f", "null", "-"]
        )
        if not ctx.dry_run:
            print(f"[{job.id}] Validated 60-second loop: {preview}", flush=True)
        return {}

    ctx.step(
        "build_loop.visual",
        {
            "scene": ctx.input_hash(job.scene_image),
            "motion": job.motion_mode,
            "overlay": ctx.input_hash(job.rain_overlay) if job.motion_mode == "rain_overlay" and job.rain_overlay else None,
            "opacity": job.rain_opacity if job.motion_mode == "rain_overlay" else None,
            "fps": job.fps,
            "width": job.width,
            "height": job.height,
            "encoder": job.encoder,
        },
        lambda: [visual],
        make_visual,
        require=require,
    )
    ctx.step(
        "build_loop.audio",
        mix_settings(ctx),
        lambda: [audio],
        make_audio,
        require=require,
    )
    ctx.step(
        "build_loop.preview",
        {
            "visual": ctx.fingerprints["build_loop.visual"],
            "audio": ctx.fingerprints["build_loop.audio"],
            "bitrate": job.audio_bitrate,
            "format": "9:16",
            "short": short_size(job),
        },
        lambda: [preview],
        make_preview,
        require=require,
    )
    return visual, preview
