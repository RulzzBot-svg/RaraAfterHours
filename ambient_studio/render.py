"""Build a YouTube-ready MP4 by driving FFmpeg from a config file."""

from __future__ import annotations

import hashlib
from pathlib import Path

from ambient_studio.config import AudioLayer, RenderConfig, fit_fades
from ambient_studio.ffmpeg_support import FFmpegError, find_ffmpeg, probe_duration, run
from ambient_studio.samples import (
    SAMPLE_PATHS,
    ensure_samples,
    project_root_from,
    write_rain_overlay,
)


def render_config(
    config: RenderConfig,
    *,
    test: bool = False,
    verbose: bool = False,
) -> Path:
    root = project_root_from(config.path.parent)
    _ensure_sample_assets(config, root)

    duration = 15.0 if test else config.duration
    if test:
        # Keep the preview long enough to judge the mix, loop, and motion.
        config.video.fade_in = min(config.video.fade_in, 1.2)
        config.video.fade_out = min(config.video.fade_out, 1.8)
        config.audio.fade_in = min(config.audio.fade_in, 1.2)
        config.audio.fade_out = min(config.audio.fade_out, 1.8)
    output = _preview_path(config.output) if test else config.output
    output.parent.mkdir(parents=True, exist_ok=True)

    cache = root / ".cache" / "ambient-studio"
    cache.mkdir(parents=True, exist_ok=True)

    layers = _available_layers(config)
    prepared = [_prepare_layer(layer, config, cache) for layer in layers]
    overlay = _prepare_overlay(config, cache) if config.video.rain_overlay.enabled else None

    command = build_ffmpeg_command(
        config,
        duration=duration,
        output=output,
        layers=prepared,
        overlay=overlay,
    )
    if verbose:
        print(" ".join(command), flush=True)
    print(f"Rendering {duration:.0f}s -> {output}", flush=True)
    run(command, capture=not verbose)
    if not output.is_file() or output.stat().st_size < 1000:
        raise FFmpegError(f"Render finished but {output} is missing or empty")
    print(f"Wrote {output}")
    return output


def render_batch(folder: Path, *, test: bool = False, verbose: bool = False) -> list[Path]:
    configs = sorted(
        path
        for path in folder.iterdir()
        if path.suffix.lower() in {".yaml", ".yml", ".json"} and path.is_file()
    )
    if not configs:
        raise FFmpegError(f"No .yaml or .json configs found in {folder}")

    from ambient_studio.config import load_config

    written: list[Path] = []
    failures: list[str] = []
    for path in configs:
        print(f"\n== {path.name} ==")
        try:
            written.append(render_config(load_config(path), test=test, verbose=verbose))
        except Exception as exc:  # noqa: BLE001 - batch should continue and report every failure
            failures.append(f"{path.name}: {exc}")
            print(f"Failed: {exc}")
    if failures:
        raise FFmpegError("Batch finished with failures:\n" + "\n".join(failures))
    return written


def build_ffmpeg_command(
    config: RenderConfig,
    *,
    duration: float,
    output: Path,
    layers: list[tuple[AudioLayer, Path]],
    overlay: Path | None,
) -> list[str]:
    ffmpeg, _ = find_ffmpeg()
    video = config.video
    command = [
        ffmpeg,
        "-y",
        "-hide_banner",
        "-loop",
        "1",
        "-framerate",
        str(video.fps),
        "-t",
        f"{duration:.3f}",
        "-i",
        str(video.scene),
    ]

    for layer, prepared in layers:
        if layer.loop:
            command += ["-stream_loop", "-1"]
        command += ["-i", str(prepared)]

    overlay_index = None
    if overlay is not None:
        overlay_index = 1 + len(layers)
        command += ["-stream_loop", "-1", "-i", str(overlay)]

    filters = [_video_chain(config, duration, overlay_index)]
    audio_label = _audio_chain(config, duration, layers, filters)
    command += [
        "-filter_complex",
        ";".join(filters),
        "-map",
        "[vout]",
        "-map",
        f"[{audio_label}]",
        "-c:v",
        "libx264",
        "-preset",
        config.encode.preset,
        "-crf",
        str(config.encode.crf),
        "-pix_fmt",
        "yuv420p",
        "-profile:v",
        "high",
        "-r",
        str(video.fps),
        "-g",
        str(video.fps * 2),
        "-keyint_min",
        str(video.fps * 2),
        "-sc_threshold",
        "0",
        "-c:a",
        "aac",
        "-b:a",
        config.audio.bitrate,
        "-ar",
        str(config.audio.sample_rate),
        "-ac",
        "2",
        "-t",
        f"{duration:.3f}",
    ]
    if config.encode.faststart:
        command += ["-movflags", "+faststart"]
    command.append(str(output))
    return command


def _video_chain(config: RenderConfig, duration: float, overlay_index: int | None) -> str:
    video = config.video
    fade_in, fade_out = fit_fades(duration, video.fade_in, video.fade_out)
    width, height = video.width, video.height
    parts = [
        f"scale={width}:{height}:force_original_aspect_ratio=increase",
        f"crop={width}:{height}",
        "setsar=1",
    ]
    motion = video.motion
    if motion.enabled and motion.zoom > 1.001:
        scaled_w = _even(width * motion.zoom)
        scaled_h = _even(height * motion.zoom)
        cycle = motion.cycle_seconds
        drift = motion.drift
        parts.append(f"scale={scaled_w}:{scaled_h}")
        parts.append(
            "crop="
            f"{width}:{height}:"
            f"x='(iw-ow)/2+(iw-ow)/2*{drift:.4f}*sin(2*PI*t/{cycle:.3f})':"
            f"y='(ih-oh)/2+(ih-oh)/2*{drift:.4f}*cos(2*PI*t/{cycle * 1.17:.3f})'"
        )
    if motion.enabled and motion.light_breathing > 0:
        breath = motion.light_breathing
        parts.append(
            f"eq=eval=frame:brightness='{breath:.4f}*sin(2*PI*t/16)':saturation=1.02"
        )
    if motion.enabled and motion.vignette:
        parts.append("vignette=angle='PI/5+0.035*sin(2*PI*t/18)':eval=frame")
    if fade_in > 0:
        parts.append(f"fade=t=in:st=0:d={fade_in:.3f}")
    if fade_out > 0:
        parts.append(f"fade=t=out:st={max(0.0, duration - fade_out):.3f}:d={fade_out:.3f}")
    parts.append("setsar=1")
    if overlay_index is None:
        parts.append("format=yuv420p")
        return "[0:v]" + ",".join(parts) + "[vout]"

    # Screen-blend in gbrp. The same blend on yuv420p drops chroma on this FFmpeg build.
    parts.append("format=gbrp")
    chain = "[0:v]" + ",".join(parts) + "[base]"
    opacity = config.video.rain_overlay.opacity
    overlay = (
        f"[{overlay_index}:v]scale={width}:{height},fps={video.fps},format=gbrp,setsar=1[rainv];"
        f"[base][rainv]blend=all_mode=screen:all_opacity={opacity:.3f}:shortest=1,"
        f"setsar=1,format=yuv420p[vout]"
    )
    return chain + ";" + overlay


def _audio_chain(
    config: RenderConfig,
    duration: float,
    layers: list[tuple[AudioLayer, Path]],
    filters: list[str],
) -> str:
    fade_in, fade_out = fit_fades(duration, config.audio.fade_in, config.audio.fade_out)
    rate = config.audio.sample_rate
    labels: list[str] = []
    if not layers:
        filters.append(
            f"anullsrc=r={rate}:cl=stereo,atrim=0:{duration:.3f},asetpts=PTS-STARTPTS[silence]"
        )
        labels.append("silence")
    for index, (layer, _prepared) in enumerate(layers, start=1):
        label = f"a{index}"
        filters.append(
            f"[{index}:a]apad=whole_dur={duration:.3f},atrim=0:{duration:.3f},asetpts=PTS-STARTPTS,"
            f"aformat=sample_fmts=fltp:sample_rates={rate}:channel_layouts=stereo,"
            f"volume={layer.volume:.4f}[{label}]"
        )
        labels.append(label)

    if len(labels) == 1:
        mixed = labels[0]
    else:
        joined = "".join(f"[{label}]" for label in labels)
        filters.append(
            f"{joined}amix=inputs={len(labels)}:duration=longest:dropout_transition=0:normalize=0[mixed]"
        )
        mixed = "mixed"

    warmth = config.audio.warmth
    steps = [f"[{mixed}]"]
    chain: list[str] = []
    if warmth.enabled:
        chain.append(f"highpass=f={warmth.highpass_hz:.1f}")
        chain.append(f"lowpass=f={warmth.lowpass_hz:.1f}")
        chain.append("equalizer=f=7500:t=q:w=1.1:g=-3.5")
    chain.append("alimiter=limit=0.89:attack=7:release=80")
    if fade_in > 0:
        chain.append(f"afade=t=in:st=0:d={fade_in:.3f}")
    if fade_out > 0:
        chain.append(f"afade=t=out:st={max(0.0, duration - fade_out):.3f}:d={fade_out:.3f}")
    chain.append(f"aformat=sample_fmts=fltp:sample_rates={rate}:channel_layouts=stereo")
    filters.append(steps[0] + ",".join(chain) + "[aout]")
    return "aout"


def _prepare_layer(layer: AudioLayer, config: RenderConfig, cache: Path) -> tuple[AudioLayer, Path]:
    if not layer.loop:
        return layer, _normalize_audio(layer.path, config, cache, looped=False)
    return layer, _normalize_audio(layer.path, config, cache, looped=True)


def _normalize_audio(source: Path, config: RenderConfig, cache: Path, *, looped: bool) -> Path:
    crossfade = config.audio.crossfade
    rate = config.audio.sample_rate
    key = _cache_key(source, f"{looped}:{crossfade}:{rate}")
    target = cache / f"{source.stem}-{key}.wav"
    if target.is_file() and target.stat().st_mtime >= source.stat().st_mtime:
        return target

    ffmpeg, _ = find_ffmpeg()
    if not looped:
        run(
            [
                ffmpeg,
                "-y",
                "-i",
                str(source),
                "-ac",
                "2",
                "-ar",
                str(rate),
                "-c:a",
                "pcm_s16le",
                str(target),
            ],
            capture=True,
        )
        return target

    duration = probe_duration(source)
    fade = min(crossfade, max(0.25, duration / 4.0))
    if duration <= fade * 2 + 0.05:
        raise FFmpegError(
            f"{source.name} is {duration:.2f}s, too short to crossfade a seamless loop. "
            "Use a longer stem or set loop: false."
        )

    # Start after the head, then crossfade the tail into that same head.
    # The cached file can be stream-looped with no click at the join.
    middle_end = duration - fade
    filter_complex = (
        f"[0:a]aformat=sample_fmts=fltp:sample_rates={rate}:channel_layouts=stereo,asplit=3[a][b][c];"
        f"[a]atrim=start={fade:.4f}:end={middle_end:.4f},asetpts=PTS-STARTPTS[mid];"
        f"[b]atrim=start={middle_end:.4f}:end={duration:.4f},asetpts=PTS-STARTPTS[tail];"
        f"[c]atrim=start=0:end={fade:.4f},asetpts=PTS-STARTPTS[head];"
        f"[tail][head]acrossfade=d={fade:.4f}:c1=tri:c2=tri[xf];"
        f"[mid][xf]concat=n=2:v=0:a=1[out]"
    )
    run(
        [
            ffmpeg,
            "-y",
            "-i",
            str(source),
            "-filter_complex",
            filter_complex,
            "-map",
            "[out]",
            "-c:a",
            "pcm_s16le",
            str(target),
        ],
        capture=True,
    )
    return target


def _prepare_overlay(config: RenderConfig, cache: Path) -> Path:
    configured = config.video.rain_overlay.path
    if configured is not None:
        if not configured.is_file():
            raise FFmpegError(f"Rain overlay not found: {configured}")
        return configured
    target = cache / "rain-overlay.mp4"
    if not target.is_file():
        print("Generating a seamless rain overlay...")
        write_rain_overlay(target)
    return target


def _available_layers(config: RenderConfig) -> list[AudioLayer]:
    available: list[AudioLayer] = []
    for layer in config.audio.layers:
        if layer.path.is_file():
            available.append(layer)
            continue
        if layer.optional:
            print(f"Skipping optional audio layer '{layer.name}' (missing {layer.path})")
            continue
        raise FFmpegError(f"Audio layer '{layer.name}' not found: {layer.path}")
    return available


def _ensure_sample_assets(config: RenderConfig, root: Path) -> None:
    expected = {(root / relative).resolve() for relative in SAMPLE_PATHS}
    needed = [config.video.scene, *[layer.path for layer in config.audio.layers if not layer.optional]]
    missing_samples = [path for path in needed if path.resolve() in expected and not path.is_file()]
    optional_samples = [
        layer.path
        for layer in config.audio.layers
        if layer.optional and layer.path.resolve() in expected and not layer.path.is_file()
    ]
    if missing_samples or optional_samples:
        print("Sample assets are missing. Generating the starter scene and stems...")
        ensure_samples(root)
    if not config.video.scene.is_file():
        raise FFmpegError(f"Scene image not found: {config.video.scene}")


def _preview_path(output: Path) -> Path:
    return output.with_name(f"{output.stem}-preview{output.suffix or '.mp4'}")


def _cache_key(path: Path, extra: str) -> str:
    stat = path.stat()
    payload = f"{path.resolve()}|{stat.st_mtime_ns}|{stat.st_size}|{extra}"
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]


def _even(value: float) -> int:
    rounded = int(round(value))
    return rounded if rounded % 2 == 0 else rounded + 1
