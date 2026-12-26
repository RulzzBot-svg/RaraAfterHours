"""Build a YouTube-ready MP4 by driving FFmpeg from a config file."""

from __future__ import annotations

import hashlib
import math
from pathlib import Path

from ambient_studio.config import AudioLayer, RenderConfig, fit_fades
from ambient_studio.ffmpeg_support import FFmpegError, find_ffmpeg, probe_duration, run
from ambient_studio.samples import (
    SAMPLE_PATHS,
    ensure_samples,
    project_root_from,
    write_rain_overlay,
)

# Generated rain overlay length. Breath and vignette periods divide the visual loop.
RAIN_LOOP_SECONDS = 8
BREATH_PERIOD = 16
VIGNETTE_PERIOD = 24
# Full renders longer than this reuse one encoded loop instead of redrawing every frame.
LOOP_RENDER_AFTER = 180.0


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

    if duration > LOOP_RENDER_AFTER:
        _render_from_loop(config, duration, output, prepared, overlay, cache, verbose=verbose)
    else:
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
        run(command, capture=False)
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

    filters = [_video_chain(config, duration, overlay_index, cycle_seconds=_motion_cycle(config, overlay))]
    audio_label = _audio_chain(config, duration, layers, filters, start_index=1)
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


def _video_chain(
    config: RenderConfig,
    duration: float,
    overlay_index: int | None,
    *,
    cycle_seconds: float,
    fades: bool = True,
) -> str:
    video = config.video
    fade_in, fade_out = fit_fades(duration, video.fade_in, video.fade_out) if fades else (0.0, 0.0)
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
        cycle = cycle_seconds
        drift = motion.drift
        parts.append(f"scale={scaled_w}:{scaled_h}")
        parts.append(
            "crop="
            f"{width}:{height}:"
            f"x='(iw-ow)/2+(iw-ow)/2*{drift:.4f}*sin(2*PI*t/{cycle:.3f})':"
            f"y='(ih-oh)/2+(ih-oh)/2*{drift:.4f}*cos(2*PI*t/{cycle:.3f})'"
        )
    if motion.enabled and motion.light_breathing > 0:
        breath = motion.light_breathing
        parts.append(
            f"eq=eval=frame:brightness='{breath:.4f}*sin(2*PI*t/{BREATH_PERIOD})':saturation=1.02"
        )
    if motion.enabled and motion.vignette:
        parts.append(f"vignette=angle='PI/5+0.035*sin(2*PI*t/{VIGNETTE_PERIOD})':eval=frame")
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
    *,
    start_index: int = 1,
) -> str:
    fade_in, fade_out = fit_fades(duration, config.audio.fade_in, config.audio.fade_out)
    rate = config.audio.sample_rate
    labels: list[str] = []
    if not layers:
        filters.append(
            f"anullsrc=r={rate}:cl=stereo,atrim=0:{duration:.3f},asetpts=PTS-STARTPTS[silence]"
        )
        labels.append("silence")
    for offset, (layer, _prepared) in enumerate(layers):
        index = start_index + offset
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


def _render_from_loop(
    config: RenderConfig,
    duration: float,
    output: Path,
    layers: list[tuple[AudioLayer, Path]],
    overlay: Path | None,
    cache: Path,
    *,
    verbose: bool,
) -> None:
    loop_seconds = visual_loop_seconds(config, overlay)
    loop_path = _prepare_visual_loop(config, overlay, cache, loop_seconds, verbose=verbose)
    audio_path = cache / f"mix-{output.stem}-{int(duration)}.m4a"
    print(f"Building the {duration:.0f}s audio mix...", flush=True)
    audio_command = _audio_command(config, duration, layers, audio_path)
    if verbose:
        print(" ".join(audio_command), flush=True)
    run(audio_command, capture=False)

    fade_in, fade_out = fit_fades(duration, config.video.fade_in, config.video.fade_out)
    video_path = cache / f"picture-{output.stem}-{int(duration)}.mp4"
    print(f"Repeating the {loop_seconds:.0f}s loop into the full video...", flush=True)
    _assemble_looped_video(
        config,
        loop_path,
        video_path,
        duration=duration,
        loop_seconds=loop_seconds,
        fade_in=fade_in,
        fade_out=fade_out,
        verbose=verbose,
    )
    ffmpeg, _ = find_ffmpeg()
    mux = [
        ffmpeg,
        "-y",
        "-hide_banner",
        "-i",
        str(video_path),
        "-i",
        str(audio_path),
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-c",
        "copy",
        "-t",
        f"{duration:.3f}",
    ]
    if config.encode.faststart:
        mux += ["-movflags", "+faststart"]
    mux.append(str(output))
    print(f"Muxing -> {output}", flush=True)
    run(mux, capture=False)
    audio_path.unlink(missing_ok=True)
    video_path.unlink(missing_ok=True)


def _prepare_visual_loop(
    config: RenderConfig,
    overlay: Path | None,
    cache: Path,
    loop_seconds: float,
    *,
    verbose: bool,
) -> Path:
    video = config.video
    overlay_key = "none"
    if overlay is not None:
        overlay_key = _cache_key(overlay, "overlay")
    key = _cache_key(
        video.scene,
        (
            f"loop:{loop_seconds}:{video.width}x{video.height}:{video.fps}:"
            f"{video.motion}:{overlay_key}:{video.rain_overlay.opacity}:"
            f"{config.encode.preset}:{config.encode.crf}:v2"
        ),
    )
    target = cache / f"loop-{key}.mp4"
    if target.is_file() and target.stat().st_size > 1000:
        print(f"Using cached visual loop {target.name}", flush=True)
        return target

    print(f"Rendering a {loop_seconds:.0f}s visual loop once, then repeating it...", flush=True)
    command = _loop_command(config, loop_seconds, overlay, target)
    if verbose:
        print(" ".join(command), flush=True)
    run(command, capture=False)
    if not target.is_file() or target.stat().st_size < 1000:
        raise FFmpegError("Visual loop render finished without a usable file")
    return target


def _loop_command(
    config: RenderConfig,
    loop_seconds: float,
    overlay: Path | None,
    output: Path,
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
        f"{loop_seconds:.3f}",
        "-i",
        str(video.scene),
    ]
    overlay_index = None
    if overlay is not None:
        overlay_index = 1
        command += ["-stream_loop", "-1", "-i", str(overlay)]
    filters = [
        _video_chain(
            config,
            loop_seconds,
            overlay_index,
            cycle_seconds=loop_seconds,
            fades=False,
        )
    ]
    command += [
        "-filter_complex",
        ";".join(filters),
        "-map",
        "[vout]",
        "-an",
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
        str(video.fps),
        "-keyint_min",
        str(video.fps),
        "-sc_threshold",
        "0",
        "-t",
        f"{loop_seconds:.3f}",
        str(output),
    ]
    return command


def _audio_command(
    config: RenderConfig,
    duration: float,
    layers: list[tuple[AudioLayer, Path]],
    output: Path,
) -> list[str]:
    ffmpeg, _ = find_ffmpeg()
    command = [ffmpeg, "-y", "-hide_banner"]
    for layer, prepared in layers:
        if layer.loop:
            command += ["-stream_loop", "-1"]
        command += ["-i", str(prepared)]
    filters: list[str] = []
    audio_label = _audio_chain(config, duration, layers, filters, start_index=0)
    command += [
        "-filter_complex",
        ";".join(filters),
        "-map",
        f"[{audio_label}]",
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
        str(output),
    ]
    return command


def _assemble_looped_video(
    config: RenderConfig,
    loop_path: Path,
    output: Path,
    *,
    duration: float,
    loop_seconds: float,
    fade_in: float,
    fade_out: float,
    verbose: bool,
) -> None:
    ffmpeg, _ = find_ffmpeg()
    if fade_in <= 0 and fade_out <= 0:
        command = [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-stream_loop",
            "-1",
            "-i",
            str(loop_path),
            "-an",
            "-c:v",
            "copy",
            "-t",
            f"{duration:.3f}",
            str(output),
        ]
        run(command, capture=False)
        return

    work = output.parent / f"{output.stem}-parts"
    work.mkdir(parents=True, exist_ok=True)
    parts: list[Path] = []
    if fade_in > 0:
        head = work / "head.mp4"
        _encode_loop_slice(
            config,
            loop_path,
            head,
            start=0.0,
            duration=fade_in,
            fade=f"fade=t=in:st=0:d={fade_in:.3f}",
            verbose=verbose,
        )
        parts.append(head)

    middle = duration - fade_in - fade_out
    if middle > 0.05:
        body = work / "middle.mp4"
        _copy_loop_slice(
            config,
            loop_path,
            body,
            start=fade_in % loop_seconds,
            duration=middle,
            loop_seconds=loop_seconds,
        )
        parts.append(body)

    if fade_out > 0:
        tail = work / "tail.mp4"
        start = (duration - fade_out) % loop_seconds
        _encode_loop_slice(
            config,
            loop_path,
            tail,
            start=start,
            duration=fade_out,
            fade=f"fade=t=out:st=0:d={fade_out:.3f}",
            verbose=verbose,
        )
        parts.append(tail)

    listing = work / "concat.txt"
    listing.write_text("".join(f"file '{part.resolve().as_posix()}'\n" for part in parts), encoding="utf-8")
    command = [
        ffmpeg,
        "-y",
        "-hide_banner",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        str(listing),
        "-c",
        "copy",
        str(output),
    ]
    if verbose:
        print(" ".join(command), flush=True)
    run(command, capture=False)


def _encode_loop_slice(
    config: RenderConfig,
    loop_path: Path,
    output: Path,
    *,
    start: float,
    duration: float,
    fade: str,
    verbose: bool,
) -> None:
    ffmpeg, _ = find_ffmpeg()
    command = [
        ffmpeg,
        "-y",
        "-hide_banner",
        "-stream_loop",
        "-1",
        "-i",
        str(loop_path),
        "-ss",
        f"{start:.3f}",
        "-t",
        f"{duration:.3f}",
        "-an",
        "-vf",
        fade,
        "-c:v",
        "libx264",
        "-preset",
        config.encode.preset,
        "-crf",
        str(config.encode.crf),
        "-pix_fmt",
        "yuv420p",
        "-r",
        str(config.video.fps),
        "-g",
        str(config.video.fps),
        "-keyint_min",
        str(config.video.fps),
        "-sc_threshold",
        "0",
        str(output),
    ]
    if verbose:
        print(" ".join(command), flush=True)
    run(command, capture=False)


def _copy_loop_slice(
    config: RenderConfig,
    loop_path: Path,
    output: Path,
    *,
    start: float,
    duration: float,
    loop_seconds: float,
) -> None:
    ffmpeg, _ = find_ffmpeg()
    # Re-encoding one rotated loop is cheap and lets the long middle stay a stream copy.
    rotated = output.with_name(output.stem + "-rotated.mp4")
    fps = config.video.fps
    if start > 0.01:
        run(
            [
                ffmpeg,
                "-y",
                "-hide_banner",
                "-stream_loop",
                "-1",
                "-i",
                str(loop_path),
                "-ss",
                f"{start:.3f}",
                "-t",
                f"{loop_seconds:.3f}",
                "-an",
                "-c:v",
                "libx264",
                "-preset",
                config.encode.preset,
                "-crf",
                str(config.encode.crf),
                "-pix_fmt",
                "yuv420p",
                "-r",
                str(fps),
                "-g",
                str(fps),
                "-keyint_min",
                str(fps),
                "-sc_threshold",
                "0",
                str(rotated),
            ],
            capture=False,
        )
        source = rotated
    else:
        source = loop_path
    run(
        [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-stream_loop",
            "-1",
            "-i",
            str(source),
            "-an",
            "-c:v",
            "copy",
            "-t",
            f"{duration:.3f}",
            str(output),
        ],
        capture=False,
    )
    rotated.unlink(missing_ok=True)


def visual_loop_seconds(config: RenderConfig, overlay: Path | None) -> float:
    periods = [2]
    if overlay is not None:
        periods.append(_overlay_period(overlay))
    motion = config.video.motion
    if motion.enabled and motion.light_breathing > 0:
        periods.append(BREATH_PERIOD)
    if motion.enabled and motion.vignette:
        periods.append(VIGNETTE_PERIOD)
    seconds = periods[0]
    for period in periods[1:]:
        seconds = _lcm(seconds, period)
    if motion.enabled and motion.zoom > 1.001:
        cycle = max(1, int(round(motion.cycle_seconds)))
        seconds = ((cycle + seconds - 1) // seconds) * seconds
    return float(seconds)


def _motion_cycle(config: RenderConfig, overlay: Path | None) -> float:
    if config.video.motion.enabled and config.video.motion.zoom > 1.001:
        return visual_loop_seconds(config, overlay)
    return config.video.motion.cycle_seconds


def _overlay_period(overlay: Path) -> int:
    duration = probe_duration(overlay)
    nearest = int(round(duration))
    if nearest >= 1 and abs(duration - nearest) <= 0.08:
        return nearest
    return RAIN_LOOP_SECONDS


def _lcm(left: int, right: int) -> int:
    return abs(left * right) // math.gcd(left, right)


def _preview_path(output: Path) -> Path:
    return output.with_name(f"{output.stem}-preview{output.suffix or '.mp4'}")


def _cache_key(path: Path, extra: str) -> str:
    stat = path.stat()
    payload = f"{path.resolve()}|{stat.st_mtime_ns}|{stat.st_size}|{extra}"
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]


def _even(value: float) -> int:
    rounded = int(round(value))
    return rounded if rounded % 2 == 0 else rounded + 1
