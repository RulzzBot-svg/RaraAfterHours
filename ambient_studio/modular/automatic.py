"""Create modular jobs from a named image or the next unused scene."""

from __future__ import annotations

import hashlib
import json
import os
import random
import re
from pathlib import Path

import yaml

from ambient_studio.config import ConfigError
from ambient_studio.envfile import load_env
from ambient_studio.freesound import CC0, FreesoundError, download_wav, search_sounds
from ambient_studio.modular.manifest import Job, Stem, parse_hours
from ambient_studio.modular.sounds import find_sound, has_rain, volumes_for
from ambient_studio.modular.state import write_json
from ambient_studio.pipeline import IMAGE_SUFFIXES, _load_used, _save_used, _scenes_dir, list_local_scenes
from ambient_studio.samples import SAMPLE_RAIN, SAMPLE_THUNDER, project_root_from


def settings_for(root: Path) -> dict:
    path = root / "automation.yaml"
    if not path.is_file():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8-sig")) or {}
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must contain a mapping")
    return data


def read_json(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"Could not read {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"Invalid saved state: {path}")
    return data


def scenes_folder(root: Path) -> Path:
    return _scenes_dir(root, settings_for(root)).resolve()


def find_image(root: Path, value: str, base: Path | None = None) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError("Image name must be a filename or path")
    base = base or root
    given = Path(value).expanduser()
    folder = scenes_folder(root)
    candidates = [given] if given.is_absolute() else [base / given, root / given]
    if len(given.parts) == 1:
        candidates.append(folder / given)
    for candidate in candidates:
        if candidate.is_file():
            if candidate.suffix.lower() not in IMAGE_SUFFIXES:
                raise ConfigError(f"Image must be JPG, JPEG, PNG, or WebP: {candidate}")
            return candidate.resolve()

    if len(given.parts) == 1 and folder.is_dir():
        files = [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES]
        matches = [p for p in files if p.name.lower() == given.name.lower()]
        if not matches and not given.suffix:
            matches = [p for p in files if p.stem.lower() == given.name.lower()]
        if len(matches) == 1:
            return matches[0].resolve()
        if len(matches) > 1:
            names = ", ".join(sorted(p.name for p in matches))
            raise ConfigError(f"Several images match {value!r}: {names}. Include the file extension.")
    raise ConfigError(f"Image not found: {value}. Put it in {folder} or provide its full path.")


def pending_path(root: Path) -> Path:
    return root / ".cache" / "ambient-studio" / "automatic-pending.json"


def next_image(root: Path, claimed: set[Path] | None = None, *, use_pending: bool = False) -> Path:
    claimed = claimed or set()
    used = set(_load_used(root))
    folder = scenes_folder(root)
    if use_pending:
        pending = read_json(pending_path(root)).get("scene_image")
        if pending:
            path = Path(pending)
            if path.is_file() and path.resolve() not in claimed and path.name not in used:
                return path.resolve()
    for scene in list_local_scenes(folder):
        scene = scene.resolve()
        if scene.name not in used and scene not in claimed:
            return scene
    raise ConfigError(
        f"No unused images found in {folder}. Add a new image, or choose a specific image with --image FILENAME."
    )


def job_id_for(scene: Path) -> str:
    slug = re.sub(r"[^A-Za-z0-9_-]+", "-", scene.stem).strip("-_")[:60] or "scene"
    suffix = hashlib.sha256(scene.name.lower().encode("utf-8")).hexdigest()[:6]
    return f"auto-{slug}-{suffix}"


def create_jobs(
    root: Path,
    *,
    image: str | None,
    hours: float,
    count: int = 1,
) -> list[Job]:
    if count < 1:
        raise ConfigError("--count must be at least 1")
    if image and count != 1:
        raise ConfigError("Use --count only when choosing images automatically")
    jobs = []
    claimed: set[Path] = set()
    for index in range(count):
        try:
            scene = find_image(root, image) if image else next_image(root, claimed, use_pending=index == 0)
        except ConfigError:
            if jobs:
                print(f"Only {len(jobs)} unused image(s) left. Rendering those.")
                break
            raise
        claimed.add(scene)
        job_id = job_id_for(scene)
        overlay = root / "assets" / "examples" / "rain-loop.mp4"
        duration_label = f"{hours:g}".replace(".", "-")
        jobs.append(
            Job(
                id=job_id,
                scene_image=scene,
                motion_mode="rain_overlay" if overlay.is_file() else "subtle_pan",
                duration_hours=parse_hours(hours),
                rain_stems=[],
                texture_stem=None,
                output_name=f"{job_id}-{duration_label}h.mp4",
                output_dir=(root / "output" / "modular").resolve(),
                rain_overlay=overlay.resolve() if overlay.is_file() else None,
                scene_name=scene.stem.replace("_", " ").replace("-", " "),
                auto_audio=True,
                track_scene=True,
                auto_motion=True,
            )
        )
    return jobs


def saved_audio(job: Job) -> dict:
    return read_json(job.work_dir / "auto-audio.json")


def saved_keywords(saved: dict) -> list[str] | None:
    return [str(entry["keyword"]) for entry in saved.get("sounds") or []] or None


def apply_saved(job: Job, saved: dict) -> bool:
    keywords = saved_keywords(saved)
    if keywords:
        entries = saved["sounds"]
        if not all(Path(entry["path"]).is_file() for entry in entries):
            return False
        job.rain_stems = []
        job.texture_stem = None
        job.sound_stems = [
            Stem(Path(entry["path"]), float(entry["volume"]), str(entry.get("attribution", "")), str(entry["keyword"]))
            for entry in entries
        ]
        if job.auto_motion and not has_rain(keywords):
            job.motion_mode = "subtle_pan"
            job.rain_overlay = None
        return True

    rain = saved.get("rain")
    if not isinstance(rain, dict):
        return False
    entries = [rain]
    texture = saved.get("texture")
    if texture:
        entries.append(texture)
    for entry in entries:
        if not Path(entry["path"]).is_file():
            return False
    job.rain_stems = [Stem(Path(rain["path"]), float(rain["volume"]), str(rain.get("attribution", "")))]
    if texture:
        job.texture_stem = Stem(
            Path(texture["path"]), float(texture["volume"]), str(texture.get("attribution", ""))
        )
    return True


def _previous_sounds(job: Job, root: Path) -> set[int]:
    found: set[int] = set()
    folders = {job.output_dir, root / "output" / "modular"}
    for folder in folders:
        if folder.is_dir():
            for path in folder.glob("*/auto-audio.json"):
                saved = read_json(path)
                for entry in (saved.get("rain") or {}, saved.get("texture") or {}, *(saved.get("sounds") or [])):
                    if entry.get("sound_id") is not None:
                        found.add(int(entry["sound_id"]))
    return found


def _prepare_keywords(
    job: Job, root: Path, keywords: list[str], saved: dict, *, dry_run: bool, new_audio: bool
) -> bool:
    kept = {}
    if not new_audio:
        kept = {
            entry["keyword"]: entry
            for entry in saved.get("sounds") or []
            if entry["keyword"] in keywords and Path(entry["path"]).is_file()
        }
    missing = [keyword for keyword in keywords if keyword not in kept]
    if missing and dry_run:
        print(f"[{job.id}] Dry run: would download from Freesound: {', '.join(missing)}.")
        return False

    choices = {}
    if missing:
        load_env(root)
        if not os.environ.get("FREESOUND_API_KEY", "").strip():
            raise ConfigError("--sounds needs FREESOUND_API_KEY in your .env file to look up sounds on Freesound")
        settings = settings_for(root).get("freesound") or {}
        previous = _previous_sounds(job, root)
        chosen = {int(entry["sound_id"]) for entry in kept.values()}
        # Match every keyword before downloading, so a bad keyword stops early.
        for keyword in missing:
            print(f"[{job.id}] Searching Freesound for Creative Commons 0 {keyword}...", flush=True)
            choices[keyword] = find_sound(keyword, settings, previous=previous, chosen=chosen)
            chosen.add(choices[keyword].sound_id)

    volumes = volumes_for(keywords)
    entries = []
    for keyword in keywords:
        if keyword in kept:
            entry = {**kept[keyword], "volume": volumes[keyword]}
        else:
            choice = choices[keyword]
            slug = re.sub(r"[^a-z0-9]+", "-", keyword).strip("-") or "sound"
            destination = job.work_dir / "source-audio" / f"{slug[:40]}-{choice.sound_id}.wav"
            if not destination.is_file():
                download_wav(choice, destination)
            entry = {
                "keyword": keyword,
                "path": str(destination.resolve()),
                "volume": volumes[keyword],
                "attribution": choice.credit_line(),
                "sound_id": choice.sound_id,
            }
        entries.append(entry)
        print(f"[{job.id}] {keyword}: {entry['attribution']}", flush=True)

    data = {"scene_image": str(job.scene_image), "sounds": entries}
    if not dry_run:
        write_json(job.work_dir / "auto-audio.json", data)
    return apply_saved(job, data)


def prepare_audio(
    job: Job,
    root: Path,
    *,
    dry_run: bool = False,
    new_audio: bool = False,
    sounds: list[str] | None = None,
) -> bool:
    """Attach saved or newly downloaded audio. Return False if a dry run has no audio yet."""
    if not job.auto_audio:
        return True
    saved = saved_audio(job)
    previous_keywords = saved_keywords(saved)
    unchanged = sounds is None or sorted(sounds) == sorted(previous_keywords or [])
    if unchanged and not new_audio and apply_saved(job, saved):
        print(f"[{job.id}] Using saved audio: " + ", ".join(s.path.name for s in job.stems), flush=True)
        return True
    keywords = sounds or previous_keywords
    if keywords:
        return _prepare_keywords(job, root, keywords, saved, dry_run=dry_run, new_audio=new_audio)

    load_env(root)
    settings = settings_for(root).get("freesound") or {}
    has_key = bool(os.environ.get("FREESOUND_API_KEY", "").strip())
    if dry_run:
        if has_key:
            print(f"[{job.id}] Dry run: would download Creative Commons 0 rain and thunder from Freesound.")
        else:
            print(f"[{job.id}] Dry run: no Freesound key found; would use local sample audio.")
        return False

    folder = job.work_dir / "source-audio"
    if has_key:
        previous = _previous_sounds(job, root)

        def download(kind: str, query: str, volume: float) -> dict:
            print(f"[{job.id}] Searching Freesound for Creative Commons 0 {kind}...", flush=True)
            results = search_sounds(
                query,
                min_duration=float(settings.get("min_duration", 25)),
                max_duration=float(settings.get("max_duration", 600)),
                license_name=str(settings.get("license", CC0)),
            )
            if not results:
                raise FreesoundError(f"No Creative Commons 0 sounds matched {query!r}.")
            fresh = [sound for sound in results if sound.sound_id not in previous]
            choice = random.choice((fresh or results)[:8])
            destination = folder / f"{kind}-{choice.sound_id}.wav"
            if not destination.is_file():
                download_wav(choice, destination)
            previous.add(choice.sound_id)
            return {
                "path": str(destination.resolve()),
                "volume": volume,
                "attribution": choice.credit_line(),
                "sound_id": choice.sound_id,
            }

        rain = download("rain", str(settings.get("rain_query", "rain")), 0.6)
        texture = None
        try:
            texture = download("thunder", str(settings.get("thunder_query", "distant thunder")), 0.22)
        except FreesoundError as exc:
            print(f"[{job.id}] Thunder skipped: {exc}", flush=True)
    else:
        print(
            f"[{job.id}] Warning: FREESOUND_API_KEY was not found. Using local generated sample audio, "
            "which may sound like static.",
            flush=True,
        )
        rain_path = root / SAMPLE_RAIN
        if not rain_path.is_file():
            raise ConfigError("No Freesound key and no local rain audio were found.")
        rain = {"path": str(rain_path.resolve()), "volume": 0.6, "attribution": "Local sample rain audio"}
        thunder_path = root / SAMPLE_THUNDER
        texture = (
            {"path": str(thunder_path.resolve()), "volume": 0.22, "attribution": "Local sample thunder audio"}
            if thunder_path.is_file()
            else None
        )

    data = {"scene_image": str(job.scene_image), "rain": rain, "texture": texture}
    write_json(job.work_dir / "auto-audio.json", data)
    apply_saved(job, data)
    return True


def resolve_manifest_jobs(jobs: list[Job], manifest: Path) -> None:
    root = project_root_from(manifest.resolve().parent)
    folder = scenes_folder(root)
    claimed: set[Path] = set()

    # Reserve explicitly selected images before assigning automatic ones.
    for job in jobs:
        if not job.auto_scene:
            claimed.add(job.scene_image.resolve())

    for job in jobs:
        if not job.auto_scene:
            continue
        assignment = job.work_dir / "auto-scene.json"
        saved = read_json(assignment).get("scene_image")
        if saved and Path(saved).is_file():
            scene = Path(saved).resolve()
        else:
            scene = next_image(root, claimed)
        job.scene_image = scene
        job.track_scene = scene.parent == folder
        claimed.add(scene)
        if not job.scene_name_explicit:
            job.scene_name = scene.stem.replace("_", " ").replace("-", " ")


def save_assignment(root: Path, job: Job, *, pending: bool) -> None:
    if job.auto_scene:
        write_json(job.work_dir / "auto-scene.json", {"scene_image": str(job.scene_image)})
    if pending:
        write_json(pending_path(root), {"scene_image": str(job.scene_image)})


def complete_scene(root: Path, job: Job) -> None:
    if not job.track_scene:
        return
    scene = job.scene_image.resolve()
    if scene.parent == scenes_folder(root):
        used = _load_used(root)
        if scene.name not in used:
            used.append(scene.name)
            _save_used(root, used)
    path = pending_path(root)
    pending = read_json(path).get("scene_image")
    if pending and Path(pending).resolve() == scene:
        path.unlink(missing_ok=True)
