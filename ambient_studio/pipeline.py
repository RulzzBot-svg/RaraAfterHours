"""Make videos from saved scenes or Gemini, then add rain and optionally upload."""

from __future__ import annotations

import json
import os
import random
from datetime import datetime
from pathlib import Path

import yaml

from ambient_studio.config import load_config, parse_duration
from ambient_studio.envfile import load_env
from ambient_studio.freesound import FreesoundError, choose_sound, download_wav
from ambient_studio.gemini_images import generate_scene
from ambient_studio.render import render_config
from ambient_studio.samples import SAMPLE_RAIN, SAMPLE_SCENE, SAMPLE_THUNDER, project_root_from
from ambient_studio.youtube_upload import upload_video

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}


def run_auto(
    root: Path,
    *,
    test: bool = False,
    upload: bool = False,
    count: int = 1,
    verbose: bool = False,
) -> list[Path]:
    root = root.resolve()
    load_env(root)
    settings = _load_automation(root / "automation.yaml")
    if count < 1:
        raise ValueError("--count must be at least 1")
    if test and upload:
        raise ValueError("Preview renders stay local. Run --auto --upload without --test.")

    folder = _scenes_dir(root, settings)
    local_scenes = list_local_scenes(folder)
    used = _load_used(root)
    claimed = set(used)
    if local_scenes:
        remaining = [scene for scene in local_scenes if scene.name not in claimed]
        if not remaining:
            raise RuntimeError(
                f"Every saved scene in {folder} has already been used. "
                "Add new images, or delete .cache/ambient-studio/used-scenes.json to start over."
            )
        if count > len(remaining):
            print(f"Only {len(remaining)} unused scene(s) left. Rendering those.")
            count = len(remaining)

    outputs: list[Path] = []
    for index in range(count):
        print(f"\n== automated video {index + 1} of {count} ==")
        scene_path = None
        if local_scenes:
            scene_path = next(scene for scene in local_scenes if scene.name not in claimed)
            claimed.add(scene_path.name)
        outputs.append(
            _run_one(
                root,
                settings,
                scene_path=scene_path,
                test=test,
                upload=upload,
                verbose=verbose,
                used=used,
            )
        )
    return outputs


def _run_one(
    root: Path,
    settings: dict,
    *,
    scene_path: Path | None,
    test: bool,
    upload: bool,
    verbose: bool,
    used: list[str],
) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    run_dir = root / "runs" / stamp
    run_dir.mkdir(parents=True, exist_ok=True)

    prompt = ""
    if scene_path is not None:
        scene_label = _file_scene_label(scene_path)
        print(f"Using saved scene: {scene_path.name}")
    else:
        prompt = random.choice(settings["gemini"]["prompts"])
        scene_label = _scene_label(prompt)
        print("Generating scene with Gemini...")
        scene_path = generate_scene(
            prompt,
            run_dir / "scene.png",
            model=settings["gemini"]["model"],
            aspect_ratio=settings["gemini"]["aspect_ratio"],
            image_size=settings["gemini"]["image_size"],
        )

    rain_path, thunder_path, credits = _rain_tracks(root, run_dir, settings)

    config_path = _write_run_config(
        root,
        run_dir,
        settings,
        scene_path=scene_path,
        rain_path=rain_path,
        thunder_path=thunder_path,
        rain_volume=float(settings["freesound"]["rain_volume"]),
        thunder_volume=float(settings["freesound"]["thunder_volume"]),
    )
    (run_dir / "credits.json").write_text(
        json.dumps(
            {
                "scene": scene_label,
                "scene_file": scene_path.name,
                "prompt": prompt,
                "credits": credits,
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    config = load_config(config_path)
    video = render_config(config, test=test, verbose=verbose)
    if scene_path is not None and not test and scene_path.name not in used:
        used.append(scene_path.name)
        _save_used(root, used)
    if upload:
        youtube = settings["youtube"]
        title = youtube["title"].format(scene=scene_label)
        description = youtube["description"].format(scene=scene_label, credits="\n".join(credits))
        url = upload_video(
            root,
            video,
            title=title,
            description=description,
            tags=list(youtube["tags"]),
            category_id=str(settings["category_id"]),
            privacy=str(settings["privacy"]),
            made_for_kids=bool(settings["made_for_kids"]),
        )
        print(f"Uploaded: {url}")
    return video


def upload_last(root: Path) -> str:
    """Upload the newest finished full render without rendering it again."""
    root = root.resolve()
    load_env(root)
    settings = _load_automation(root / "automation.yaml")
    run_dir, video = _latest_render(root)
    credits_path = run_dir / "credits.json"
    scene_label = run_dir.name
    credits: list[str] = []
    scene_file = ""
    if credits_path.is_file():
        payload = json.loads(credits_path.read_text(encoding="utf-8"))
        scene_label = str(payload.get("scene") or scene_label)
        credits = [str(item) for item in payload.get("credits") or []]
        scene_file = str(payload.get("scene_file") or "")
    youtube = settings["youtube"]
    print(f"Uploading {video}...")
    url = upload_video(
        root,
        video,
        title=youtube["title"].format(scene=scene_label),
        description=youtube["description"].format(scene=scene_label, credits="\n".join(credits)),
        tags=list(youtube["tags"]),
        category_id=str(settings["category_id"]),
        privacy=str(settings["privacy"]),
        made_for_kids=bool(settings["made_for_kids"]),
    )
    if scene_file:
        used = _load_used(root)
        if scene_file not in used:
            used.append(scene_file)
            _save_used(root, used)
    print(f"Uploaded: {url}")
    return url


def _latest_render(root: Path) -> tuple[Path, Path]:
    runs = root / "runs"
    candidates = []
    if runs.is_dir():
        for folder in runs.iterdir():
            video = folder / "video.mp4"
            if folder.is_dir() and video.is_file() and video.stat().st_size > 1000:
                candidates.append(folder)
    if not candidates:
        raise FileNotFoundError("No finished video.mp4 found under runs/. Render one before uploading.")
    newest = max(candidates, key=lambda path: path.stat().st_mtime)
    return newest, newest / "video.mp4"


def _rain_tracks(
    root: Path,
    run_dir: Path,
    settings: dict,
) -> tuple[Path, Path | None, list[str]]:
    freesound = settings["freesound"]
    if not os.environ.get("FREESOUND_API_KEY", "").strip():
        rain_path = root / SAMPLE_RAIN
        thunder_path = root / SAMPLE_THUNDER
        if not rain_path.is_file():
            raise FileNotFoundError(
                "No Freesound key and no local rain audio. Add FREESOUND_API_KEY to .env "
                "or run python main.py --make-samples."
            )
        print("No Freesound key found. Using the local rain audio.")
        credits = ["Local sample rain audio"]
        if thunder_path.is_file():
            credits.append("Local sample thunder audio")
            return rain_path, thunder_path, credits
        return rain_path, None, credits

    print("Searching Freesound for Creative Commons 0 rain...")
    rain = choose_sound(
        freesound["rain_query"],
        min_duration=float(freesound["min_duration"]),
        max_duration=float(freesound["max_duration"]),
        license_name=freesound["license"],
    )
    rain_path = download_wav(rain, run_dir / "rain.wav")
    credits = [rain.credit_line()]

    thunder_path = None
    try:
        print("Searching Freesound for Creative Commons 0 thunder...")
        thunder = choose_sound(
            freesound["thunder_query"],
            min_duration=float(freesound["min_duration"]),
            max_duration=float(freesound["max_duration"]),
            license_name=freesound["license"],
        )
        thunder_path = download_wav(thunder, run_dir / "thunder.wav")
        credits.append(thunder.credit_line())
    except FreesoundError as exc:
        print(f"Thunder skipped: {exc}")
    return rain_path, thunder_path, credits


def _write_run_config(
    root: Path,
    run_dir: Path,
    settings: dict,
    *,
    scene_path: Path,
    rain_path: Path,
    thunder_path: Path | None,
    rain_volume: float,
    thunder_volume: float,
) -> Path:
    base = yaml.safe_load((root / "config.yaml").read_text(encoding="utf-8"))
    base["title"] = run_dir.name
    base["duration"] = settings["duration"]
    base["output"] = str((run_dir / "video.mp4").resolve())
    base["video"]["scene"] = str(scene_path.resolve())
    overlay = base["video"].setdefault("rain_overlay", {})
    overlay["enabled"] = True
    layers = [
        {
            "name": "rain",
            "path": str(rain_path.resolve()),
            "volume": rain_volume,
            "loop": True,
        }
    ]
    if thunder_path is not None:
        layers.append(
            {
                "name": "thunder",
                "path": str(thunder_path.resolve()),
                "volume": thunder_volume,
                "loop": True,
            }
        )
    base["audio"]["layers"] = layers
    config_path = run_dir / "config.yaml"
    config_path.write_text(yaml.safe_dump(base, sort_keys=False), encoding="utf-8")
    return config_path


def list_local_scenes(folder: Path) -> list[Path]:
    if not folder.is_dir():
        return []
    scenes = [
        path
        for path in folder.iterdir()
        if path.is_file()
        and path.suffix.lower() in IMAGE_SUFFIXES
        and path.name.lower() != SAMPLE_SCENE.name.lower()
    ]
    return sorted(scenes, key=lambda path: path.name.lower())


def _scenes_dir(root: Path, settings: dict) -> Path:
    configured = str(settings.get("scenes_dir") or "assets/scenes")
    folder = Path(configured)
    if not folder.is_absolute():
        folder = root / folder
    return folder


def _used_path(root: Path) -> Path:
    return root / ".cache" / "ambient-studio" / "used-scenes.json"


def _load_used(root: Path) -> list[str]:
    path = _used_path(root)
    if not path.is_file():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        return []
    return [str(item) for item in data]


def _save_used(root: Path, used: list[str]) -> None:
    path = _used_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(used, indent=2), encoding="utf-8")


def _load_automation(path: Path) -> dict:
    if not path.is_file():
        raise FileNotFoundError(f"Missing {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("automation.yaml must contain a mapping")
    parse_duration(data.get("duration", "3h"))
    prompts = ((data.get("gemini") or {}).get("prompts")) or []
    if not prompts:
        raise ValueError("automation.yaml needs at least one gemini prompt")
    privacy = str(data.get("privacy") or "private")
    if privacy not in {"private", "unlisted", "public"}:
        raise ValueError("automation.yaml privacy must be private, unlisted, or public")
    data["privacy"] = privacy
    data.setdefault("category_id", "10")
    data.setdefault("made_for_kids", False)
    data.setdefault("scenes_dir", "assets/scenes")
    return data


def _scene_label(prompt: str) -> str:
    words = " ".join(prompt.split())
    return words[:48].rstrip(" ,.")


def _file_scene_label(path: Path) -> str:
    words = path.stem.replace("_", " ").replace("-", " ")
    return _scene_label(words)


def automation_root() -> Path:
    return project_root_from(Path.cwd())
