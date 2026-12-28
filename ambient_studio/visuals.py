"""Video filters shared by the original and modular renderers."""

from __future__ import annotations

from ambient_studio.config import RenderConfig, fit_fades

BREATH_PERIOD = 16
VIGNETTE_PERIOD = 24


def _even(value: float) -> int:
    rounded = int(round(value))
    return rounded if rounded % 2 == 0 else rounded + 1


def video_chain(
    config: RenderConfig,
    duration: float,
    overlay_index: int | None,
    *,
    cycle_seconds: float,
    fades: bool = True,
    seamless_overlay: bool = False,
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
    if seamless_overlay:
        fps = video.fps
        total = int(round(duration * fps))
        fade = fps
        overlay_start = (
            f"[{overlay_index}:v]scale={width}:{height},fps={fps},"
            f"trim=end_frame={total + fade},setpts=PTS-STARTPTS,format=gbrp,setsar=1,"
            "split=3[rain_mid_src][rain_tail_src][rain_head_src];"
            f"[rain_mid_src]trim=start_frame={fade}:end_frame={total},setpts=PTS-STARTPTS[rain_mid];"
            f"[rain_tail_src]trim=start_frame={total}:end_frame={total + fade},setpts=PTS-STARTPTS[rain_tail];"
            f"[rain_head_src]trim=start_frame=0:end_frame={fade},setpts=PTS-STARTPTS[rain_head];"
            "[rain_tail][rain_head]xfade=transition=fade:duration=1:offset=0[rain_join];"
            "[rain_mid][rain_join]concat=n=2:v=1:a=0,setpts=PTS-STARTPTS[rainv];"
        )
    else:
        overlay_start = f"[{overlay_index}:v]scale={width}:{height},fps={video.fps},format=gbrp,setsar=1[rainv];"
    overlay = (
        overlay_start
        + f"[base][rainv]blend=all_mode=screen:all_opacity={opacity:.3f}:shortest=1,"
        "setsar=1,format=yuv420p[vout]"
    )
    return chain + ";" + overlay
