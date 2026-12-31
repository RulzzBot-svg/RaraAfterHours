"""Load and validate JSON and YAML batch manifests."""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field, replace
from pathlib import Path

import yaml
from PIL import Image

from ambient_studio.config import ConfigError
from ambient_studio.modular.process import duration_of, probe, stream

ENCODERS = ("libx264", "h264_nvenc", "h264_qsv", "h264_amf", "h264_mf", "h264_videotoolbox")
MOTION_MODES = ("static", "subtle_pan", "rain_overlay")
JOB_FIELDS = {
    "id", "scene_image", "motion_mode", "duration_hours", "rain_stems", "texture_stem",
    "output_name", "rain_overlay", "rain_opacity", "fps", "audio_bitrate", "scene_name",
    "description", "width", "height",
}
DEFAULT_FIELDS = {"fps", "audio_bitrate", "width", "height", "duration_hours"}
SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._ -]*$")
RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


@dataclass
class Stem:
    path: Path
    volume: float = 1.0
    attribution: str = ""
    keyword: str = ""


@dataclass
class Job:
    id: str
    scene_image: Path
    motion_mode: str
    duration_hours: float
    rain_stems: list[Stem]
    texture_stem: Stem | None
    output_name: str
    output_dir: Path
    rain_overlay: Path | None = None
    rain_opacity: float = 0.26
    fps: int = 30
    audio_bitrate: str = "192k"
    width: int = 1920
    height: int = 1080
    encoder: str = "libx264"
    scene_name: str = ""
    description: str = ""
    swap_video: Path | None = None
    info: dict = field(default_factory=dict, repr=False)
    auto_audio: bool = False
    auto_scene: bool = False
    track_scene: bool = False
    scene_name_explicit: bool = False
    # Sounds chosen by keyword, used instead of rain_stems and texture_stem.
    sound_stems: list[Stem] = field(default_factory=list)
    # Show falling rain only when the chosen sounds include rain.
    auto_motion: bool = False

    @property
    def stems(self) -> list[Stem]:
        return [*self.rain_stems, *([self.texture_stem] if self.texture_stem else []), *self.sound_stems]

    @property
    def work_dir(self) -> Path:
        return self.output_dir / self.id

    @property
    def duration(self) -> float:
        return self.duration_hours * 3600

    def inputs(self) -> list[Path]:
        paths = [stem.path for stem in self.stems]
        if self.swap_video:
            paths.append(self.swap_video)
        else:
            paths.append(self.scene_image)
            if self.rain_overlay and self.motion_mode == "rain_overlay":
                paths.append(self.rain_overlay)
        return paths


def number(value, name: str, *, minimum: float = 0, maximum: float | None = None, exclusive: bool = False) -> float:
    if isinstance(value, bool):
        raise ConfigError(f"{name} must be a number")
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{name} must be a number") from exc
    if not math.isfinite(result):
        raise ConfigError(f"{name} must be finite")
    if result < minimum or (exclusive and result == minimum):
        raise ConfigError(f"{name} must be {'greater than' if exclusive else 'at least'} {minimum:g}")
    if maximum is not None and result > maximum:
        raise ConfigError(f"{name} must be at most {maximum:g}")
    return result


def safe_name(value, name: str) -> str:
    if not isinstance(value, str) or not SAFE_NAME.fullmatch(value) or value.endswith((" ", ".")):
        raise ConfigError(f"{name} must be a simple name using letters, numbers, spaces, '.', '_' or '-'")
    if value.split(".")[0].upper() in RESERVED:
        raise ConfigError(f"{name} is a reserved Windows filename: {value}")
    return value


def resolve(base: Path, value, name: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{name} must be a file path")
    path = Path(value).expanduser()
    return (path if path.is_absolute() else base / path).resolve()


def parse_stem(base: Path, value, name: str, default_volume: float) -> Stem:
    if isinstance(value, str):
        return Stem(resolve(base, value, name), default_volume)
    if not isinstance(value, dict):
        raise ConfigError(f"{name} must be a path or an object with a path")
    unknown = set(value) - {"path", "volume", "attribution"}
    if unknown:
        raise ConfigError(f"{name} has unknown fields: {', '.join(sorted(unknown))}")
    attribution = value.get("attribution", "")
    if attribution is None:
        attribution = ""
    if not isinstance(attribution, str):
        raise ConfigError(f"{name}.attribution must be text")
    return Stem(
        resolve(base, value.get("path"), f"{name}.path"),
        number(value.get("volume", default_volume), f"{name}.volume", maximum=2),
        attribution.strip(),
    )


def parse_hours(value, name: str = "duration_hours") -> float:
    if isinstance(value, str) and value.strip().lower().endswith("h"):
        value = value.strip()[:-1]
    # YouTube accepts videos up to 12 hours.
    return number(value, name, maximum=12, exclusive=True)


def load_manifest(path: str | Path) -> list[Job]:
    manifest = Path(path).resolve()
    if not manifest.is_file():
        raise ConfigError(f"Manifest not found: {manifest}")
    try:
        text = manifest.read_text(encoding="utf-8-sig")
        data = json.loads(text) if manifest.suffix.lower() == ".json" else yaml.safe_load(text)
    except (json.JSONDecodeError, yaml.YAMLError) as exc:
        raise ConfigError(f"Could not read {manifest}: {exc}") from exc

    base = manifest.parent
    defaults: dict = {}
    output_dir = (base / "output" / "modular").resolve()
    if isinstance(data, list):
        entries = data
    elif isinstance(data, dict):
        unknown = set(data) - {"jobs", "defaults", "output_dir"}
        if unknown:
            raise ConfigError(f"{manifest.name} has unknown fields: {', '.join(sorted(unknown))}")
        entries = data.get("jobs")
        defaults = data.get("defaults") or {}
        if "output_dir" in data:
            output_dir = resolve(base, data["output_dir"], "output_dir")
    else:
        raise ConfigError("Manifest must contain a list of jobs")
    if not isinstance(entries, list) or not entries:
        raise ConfigError("Manifest must contain at least one job")
    if not isinstance(defaults, dict):
        raise ConfigError("defaults must be an object")
    unknown_defaults = set(defaults) - DEFAULT_FIELDS
    if unknown_defaults:
        raise ConfigError(f"Unknown defaults: {', '.join(sorted(unknown_defaults))}")

    jobs: list[Job] = []
    ids: set[str] = set()
    outputs: set[str] = set()
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise ConfigError(f"Job {index + 1} must be an object")
        label = str(entry.get("id", f"job {index + 1}"))
        try:
            unknown = set(entry) - JOB_FIELDS
            if unknown:
                raise ConfigError(f"Unknown fields: {', '.join(sorted(unknown))}")
            item = {**defaults, **entry}
            job_id = safe_name(item.get("id"), "id")
            mode = item.get("motion_mode", "static")
            if mode not in MOTION_MODES:
                raise ConfigError(f"motion_mode must be one of: {', '.join(MOTION_MODES)}")
            overlay = None
            if item.get("rain_overlay"):
                overlay = resolve(base, item["rain_overlay"], "rain_overlay")
            if mode == "rain_overlay" and overlay is None:
                raise ConfigError("motion_mode rain_overlay requires rain_overlay to point to a rain loop clip")
            texture = item.get("texture_stem")
            rain = item.get("rain_stems", [])
            auto_audio = rain == "auto" or ("rain_stems" not in item and texture is None)
            if auto_audio:
                if texture is not None:
                    raise ConfigError("Automatic Freesound audio already includes thunder; provide rain_stems to use a custom texture_stem")
                rain = []
            if not isinstance(rain, list):
                raise ConfigError("rain_stems must be a list or auto")
            rain_stems = [parse_stem(base, value, f"rain_stems[{i}]", 0.8) for i, value in enumerate(rain)]
            texture_stem = parse_stem(base, texture, "texture_stem", 0.3) if texture is not None else None
            if not auto_audio and not rain_stems and texture_stem is None:
                raise ConfigError("Provide at least one rain stem or a texture_stem")

            scene_value = item.get("scene_image")
            auto_scene = scene_value is None or scene_value == "" or scene_value == "auto"
            if auto_scene:
                scene_image = output_dir / job_id / "automatic-scene.png"
            else:
                scene_image = resolve(base, scene_value, "scene_image")
                given = Path(scene_value)
                if not scene_image.is_file() and not given.is_absolute() and len(given.parts) == 1:
                    from ambient_studio.samples import project_root_from

                    root = project_root_from(base)
                    candidate = root / "assets" / "scenes" / given
                    if candidate.is_file():
                        scene_image = candidate.resolve()
                    else:
                        from ambient_studio.modular.automatic import find_image

                        try:
                            scene_image = find_image(root, scene_value, base)
                        except ConfigError:
                            pass
            output_name = safe_name(item.get("output_name", f"{job_id}.mp4"), "output_name")
            if not output_name.lower().endswith(".mp4"):
                raise ConfigError("output_name must end in .mp4")

            fps = number(item.get("fps", 30), "fps")
            if fps not in (24, 30):
                raise ConfigError("fps must be 24 or 30")
            bitrate = str(item.get("audio_bitrate", "192k"))
            if bitrate not in ("192k", "256k"):
                raise ConfigError("audio_bitrate must be 192k or 256k")
            width = number(item.get("width", 1920), "width", minimum=16)
            height = number(item.get("height", 1080), "height", minimum=16)
            if width != int(width) or height != int(height) or int(width) % 2 or int(height) % 2:
                raise ConfigError("width and height must be even integers")
            if int(width) * 9 != int(height) * 16:
                raise ConfigError("width and height must form a 16:9 frame")

            job = Job(
                id=job_id,
                scene_image=scene_image,
                motion_mode=mode,
                duration_hours=parse_hours(item.get("duration_hours", 10)),
                rain_stems=rain_stems,
                texture_stem=texture_stem,
                output_name=output_name,
                output_dir=output_dir,
                rain_overlay=overlay,
                rain_opacity=number(item.get("rain_opacity", 0.26), "rain_opacity", maximum=1),
                fps=int(fps),
                audio_bitrate=bitrate,
                width=int(width),
                height=int(height),
                scene_name=str(item.get("scene_name") or job_id.replace("_", " ").replace("-", " ")),
                description=str(item.get("description") or ""),
                auto_audio=auto_audio,
                auto_scene=auto_scene,
                scene_name_explicit=bool(item.get("scene_name")),
            )
        except ConfigError as exc:
            raise ConfigError(f"{label}: {exc}") from exc
        if job.id.lower() in ids:
            raise ConfigError(f"Duplicate job id: {job.id}")
        if job.output_name.lower() in outputs:
            raise ConfigError(f"Duplicate output_name: {job.output_name}")
        ids.add(job.id.lower())
        outputs.add(job.output_name.lower())
        jobs.append(job)
    return jobs


def apply_overrides(job: Job, *, hours=None, fps=None, encoder=None, audio_bitrate=None) -> Job:
    changes = {}
    if hours is not None:
        changes["duration_hours"] = parse_hours(hours, "--hours")
    if fps is not None:
        if fps not in (24, 30):
            raise ConfigError("--fps must be 24 or 30")
        changes["fps"] = fps
    if encoder is not None:
        if encoder not in ENCODERS:
            raise ConfigError(f"Unsupported encoder: {encoder}")
        changes["encoder"] = encoder
    if audio_bitrate is not None:
        changes["audio_bitrate"] = audio_bitrate
    return replace(job, **changes, info={})


def validate_job(job: Job) -> None:
    for path in job.inputs():
        if not path.is_file():
            raise ConfigError(f"{job.id}: file not found: {path}")

    for stem in job.stems:
        info = probe(stem.path)
        audio = stream(info, "audio", stem.path)
        duration = duration_of(info, stem.path, "audio")
        try:
            rate = int(audio.get("sample_rate", 0))
            channels = int(audio.get("channels", 0))
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"{job.id}: invalid audio format: {stem.path}") from exc
        if rate <= 0 or channels <= 0:
            raise ConfigError(f"{job.id}: invalid sample rate or channel count: {stem.path}")
        if duration < 0.5:
            raise ConfigError(f"{job.id}: audio must be at least 0.5 seconds: {stem.path}")
        job.info[str(stem.path)] = {"duration": duration, "sample_rate": rate, "channels": channels}
        print(
            f"[{job.id}] Audio {stem.path.name}: {duration:.2f}s, {rate} Hz, "
            f"{channels} channel(s) -> 48000 Hz stereo",
            flush=True,
        )

    if job.swap_video:
        info = probe(job.swap_video)
        video = stream(info, "video", job.swap_video)
        duration = duration_of(info, job.swap_video, "video")
        job.info["swap"] = {"duration": duration}
        print(
            f"[{job.id}] Existing video {job.swap_video.name}: {duration:.2f}s, "
            f"{video.get('width')}x{video.get('height')}, {video.get('codec_name')}; copying video",
            flush=True,
        )
        return

    if job.scene_image.suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"}:
        raise ConfigError(f"{job.id}: scene_image must be JPG, JPEG, PNG, or WebP")
    try:
        with Image.open(job.scene_image) as image:
            width, height = image.size
            image.verify()
    except (OSError, ValueError) as exc:
        raise ConfigError(f"{job.id}: cannot read scene image {job.scene_image}: {exc}") from exc
    print(f"[{job.id}] Scene {job.scene_image.name}: {width}x{height}", flush=True)
    if abs((width / height) / (16 / 9) - 1) > 0.02:
        print(
            f"[{job.id}] Warning: scene is not 16:9; it will be scaled and center-cropped to "
            f"{job.width}x{job.height}.",
            flush=True,
        )
    if job.motion_mode == "rain_overlay" and job.rain_overlay:
        info = probe(job.rain_overlay)
        stream(info, "video", job.rain_overlay)
        duration = duration_of(info, job.rain_overlay, "video")
        job.info["overlay"] = {"duration": duration}
        print(f"[{job.id}] Rain overlay {job.rain_overlay.name}: {duration:.2f}s", flush=True)
