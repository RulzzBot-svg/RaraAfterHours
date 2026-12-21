"""Load and validate a single video config."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


class ConfigError(ValueError):
    pass


_DURATION_RE = re.compile(
    r"^\s*(?:(\d+(?:\.\d+)?)\s*h)?\s*(?:(\d+(?:\.\d+)?)\s*m)?\s*(?:(\d+(?:\.\d+)?)\s*s)?\s*$",
    re.IGNORECASE,
)


def parse_duration(value: Any) -> float:
    if isinstance(value, (int, float)):
        seconds = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if re.fullmatch(r"\d+(?:\.\d+)?", text):
            seconds = float(text)
        elif re.fullmatch(r"\d+:\d{2}(?::\d{2})?", text):
            parts = [float(part) for part in text.split(":")]
            if len(parts) == 2:
                seconds = parts[0] * 60 + parts[1]
            else:
                seconds = parts[0] * 3600 + parts[1] * 60 + parts[2]
        else:
            match = _DURATION_RE.fullmatch(text)
            if not match or not any(match.groups()):
                raise ConfigError(f"Could not parse duration: {value!r}")
            hours, minutes, secs = (float(part) if part else 0.0 for part in match.groups())
            seconds = hours * 3600 + minutes * 60 + secs
    else:
        raise ConfigError(f"Could not parse duration: {value!r}")
    if seconds <= 0:
        raise ConfigError("Duration must be greater than zero")
    return seconds


def _as_float(data: dict, key: str, default: float) -> float:
    if key not in data or data[key] is None:
        return default
    try:
        return float(data[key])
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{key} must be a number") from exc


def _as_bool(data: dict, key: str, default: bool) -> bool:
    if key not in data or data[key] is None:
        return default
    value = data[key]
    if isinstance(value, bool):
        return value
    raise ConfigError(f"{key} must be true or false")


def _resolve(base: Path, value: str | None) -> Path | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    path = Path(text)
    if not path.is_absolute():
        path = (base / path).resolve()
    return path


@dataclass
class MotionConfig:
    enabled: bool = True
    zoom: float = 1.06
    drift: float = 0.45
    cycle_seconds: float = 110.0
    light_breathing: float = 0.012
    vignette: bool = True


@dataclass
class RainOverlayConfig:
    enabled: bool = True
    path: Path | None = None
    opacity: float = 0.26


@dataclass
class VideoConfig:
    scene: Path
    width: int = 1920
    height: int = 1080
    fps: int = 30
    fade_in: float = 4.0
    fade_out: float = 8.0
    motion: MotionConfig = field(default_factory=MotionConfig)
    rain_overlay: RainOverlayConfig = field(default_factory=RainOverlayConfig)


@dataclass
class WarmthConfig:
    enabled: bool = True
    highpass_hz: float = 40.0
    lowpass_hz: float = 9000.0


@dataclass
class AudioLayer:
    name: str
    path: Path
    volume: float = 1.0
    loop: bool = True
    optional: bool = False


@dataclass
class AudioConfig:
    sample_rate: int = 48000
    bitrate: str = "192k"
    crossfade: float = 3.0
    fade_in: float = 6.0
    fade_out: float = 12.0
    warmth: WarmthConfig = field(default_factory=WarmthConfig)
    layers: list[AudioLayer] = field(default_factory=list)


@dataclass
class EncodeConfig:
    preset: str = "veryfast"
    crf: int = 20
    faststart: bool = True


@dataclass
class RenderConfig:
    path: Path
    title: str
    output: Path
    duration: float
    video: VideoConfig
    audio: AudioConfig
    encode: EncodeConfig


def _load_mapping(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        data = json.loads(text)
    else:
        data = yaml.safe_load(text)
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must contain a mapping")
    return data


def load_config(path: str | Path) -> RenderConfig:
    config_path = Path(path).resolve()
    if not config_path.is_file():
        raise ConfigError(f"Config file not found: {config_path}")
    data = _load_mapping(config_path)
    base = config_path.parent

    video_data = data.get("video") or {}
    if not isinstance(video_data, dict):
        raise ConfigError("video must be a mapping")
    scene = _resolve(base, video_data.get("scene"))
    if scene is None:
        raise ConfigError("video.scene is required")

    motion_data = video_data.get("motion") or {}
    overlay_data = video_data.get("rain_overlay") or {}
    if not isinstance(motion_data, dict) or not isinstance(overlay_data, dict):
        raise ConfigError("video.motion and video.rain_overlay must be mappings")

    width = int(_as_float(video_data, "width", 1920))
    height = int(_as_float(video_data, "height", 1080))
    fps = int(_as_float(video_data, "fps", 30))
    if width < 16 or height < 16 or width % 2 or height % 2:
        raise ConfigError("video width and height must be even and at least 16")
    if fps < 1 or fps > 60:
        raise ConfigError("video.fps must be between 1 and 60")

    motion = MotionConfig(
        enabled=_as_bool(motion_data, "enabled", True),
        zoom=_as_float(motion_data, "zoom", 1.06),
        drift=_as_float(motion_data, "drift", 0.45),
        cycle_seconds=_as_float(motion_data, "cycle_seconds", 110.0),
        light_breathing=_as_float(motion_data, "light_breathing", 0.012),
        vignette=_as_bool(motion_data, "vignette", True),
    )
    if motion.zoom < 1.0 or motion.zoom > 1.25:
        raise ConfigError("video.motion.zoom must be between 1.0 and 1.25")
    if motion.drift < 0 or motion.drift > 0.9:
        raise ConfigError("video.motion.drift must be between 0 and 0.9")
    if motion.cycle_seconds < 8:
        raise ConfigError("video.motion.cycle_seconds must be at least 8")
    if motion.light_breathing < 0 or motion.light_breathing > 0.08:
        raise ConfigError("video.motion.light_breathing must be between 0 and 0.08")

    overlay = RainOverlayConfig(
        enabled=_as_bool(overlay_data, "enabled", True),
        path=_resolve(base, overlay_data.get("path")),
        opacity=_as_float(overlay_data, "opacity", 0.26),
    )
    if overlay.opacity < 0 or overlay.opacity > 1:
        raise ConfigError("video.rain_overlay.opacity must be between 0 and 1")

    video = VideoConfig(
        scene=scene,
        width=width,
        height=height,
        fps=fps,
        fade_in=_as_float(video_data, "fade_in", 4.0),
        fade_out=_as_float(video_data, "fade_out", 8.0),
        motion=motion,
        rain_overlay=overlay,
    )

    audio_data = data.get("audio") or {}
    if not isinstance(audio_data, dict):
        raise ConfigError("audio must be a mapping")
    warmth_data = audio_data.get("warmth") or {}
    if not isinstance(warmth_data, dict):
        raise ConfigError("audio.warmth must be a mapping")
    layers_data = audio_data.get("layers") or []
    if not isinstance(layers_data, list):
        raise ConfigError("audio.layers must be a list")

    layers: list[AudioLayer] = []
    for index, item in enumerate(layers_data):
        if not isinstance(item, dict):
            raise ConfigError(f"audio.layers[{index}] must be a mapping")
        layer_path = _resolve(base, item.get("path"))
        if layer_path is None:
            raise ConfigError(f"audio.layers[{index}].path is required")
        name = str(item.get("name") or layer_path.stem)
        volume = _as_float(item, "volume", 1.0)
        if volume < 0 or volume > 2:
            raise ConfigError(f"audio layer {name} volume must be between 0 and 2")
        layers.append(
            AudioLayer(
                name=name,
                path=layer_path,
                volume=volume,
                loop=_as_bool(item, "loop", True),
                optional=_as_bool(item, "optional", False),
            )
        )

    audio = AudioConfig(
        sample_rate=int(_as_float(audio_data, "sample_rate", 48000)),
        bitrate=str(audio_data.get("bitrate") or "192k"),
        crossfade=_as_float(audio_data, "crossfade", 3.0),
        fade_in=_as_float(audio_data, "fade_in", 6.0),
        fade_out=_as_float(audio_data, "fade_out", 12.0),
        warmth=WarmthConfig(
            enabled=_as_bool(warmth_data, "enabled", True),
            highpass_hz=_as_float(warmth_data, "highpass_hz", 40.0),
            lowpass_hz=_as_float(warmth_data, "lowpass_hz", 9000.0),
        ),
        layers=layers,
    )
    if audio.sample_rate < 8000:
        raise ConfigError("audio.sample_rate is too low")
    if audio.crossfade < 0.25 or audio.crossfade > 12:
        raise ConfigError("audio.crossfade must be between 0.25 and 12 seconds")

    encode_data = data.get("encode") or {}
    if not isinstance(encode_data, dict):
        raise ConfigError("encode must be a mapping")
    encode = EncodeConfig(
        preset=str(encode_data.get("preset") or "veryfast"),
        crf=int(_as_float(encode_data, "crf", 20)),
        faststart=_as_bool(encode_data, "faststart", True),
    )
    if encode.crf < 14 or encode.crf > 32:
        raise ConfigError("encode.crf must be between 14 and 32")

    output = _resolve(base, data.get("output") or f"output/{data.get('title') or 'ambient'}.mp4")
    if output is None:
        raise ConfigError("output path is required")

    duration = parse_duration(data.get("duration", "3h"))
    title = str(data.get("title") or config_path.stem)

    return RenderConfig(
        path=config_path,
        title=title,
        output=output,
        duration=duration,
        video=video,
        audio=audio,
        encode=encode,
    )


def fit_fades(duration: float, fade_in: float, fade_out: float) -> tuple[float, float]:
    """Keep fades inside the clip, including the 15s preview."""
    fade_in = max(0.0, fade_in)
    fade_out = max(0.0, fade_out)
    budget = max(0.0, duration - 0.2)
    total = fade_in + fade_out
    if total <= budget or total == 0:
        return fade_in, fade_out
    scale = budget / total
    return fade_in * scale, fade_out * scale
