"""Command-line options for the modular batch pipeline."""

from __future__ import annotations

import argparse
from pathlib import Path

from ambient_studio.config import ConfigError


def add_arguments(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group("modular overnight pipeline")
    group.add_argument("--manifest", metavar="FILE", help="Render jobs from a manifest.json or batch.yaml file")
    group.add_argument("--job", action="append", metavar="ID", help="Run only this manifest job; repeat to select several")
    group.add_argument("--preview-60s", action="store_true", help="Build and validate only the 60-second preview")
    group.add_argument("--hours", metavar="HOURS", help="Override job duration, for example 3, 10, or 8.5")
    group.add_argument("--dry-run", action="store_true", help="Validate inputs and print FFmpeg commands without encoding")
    group.add_argument("--encoder", choices=["libx264", "h264_nvenc", "h264_qsv", "h264_amf", "h264_mf", "h264_videotoolbox"],
                       help="Video encoder for modular jobs (default: libx264)")
    group.add_argument("--fps", type=int, choices=[24, 30], help="Frame rate for modular jobs")
    group.add_argument("--audio-bitrate", choices=["192k", "256k"], help="AAC bitrate for modular jobs")
    group.add_argument("--stage", choices=["normalize_audio", "build_loop", "mux_final"], help="Run one modular stage")
    group.add_argument("--force", action="store_true", help="Rebuild modular steps instead of resuming them")
    group.add_argument("--audio-only-swap", metavar="VIDEO", help="Replace the audio of an existing video, copying its video stream")
    group.add_argument("--audio", action="append", metavar="FILE", help="Replacement audio for --audio-only-swap; repeat to mix files")


def is_manifest_batch(args: argparse.Namespace) -> bool:
    return bool(args.batch and Path(args.batch).suffix.lower() in {".json", ".yaml", ".yml"} and not Path(args.batch).is_dir())


def requested(args: argparse.Namespace) -> bool:
    return bool(
        args.manifest
        or is_manifest_batch(args)
        or args.job
        or args.preview_60s
        or args.hours is not None
        or args.dry_run
        or args.encoder
        or args.fps
        or args.audio_bitrate
        or args.stage
        or args.force
        or args.audio_only_swap
        or args.audio
    )


def select_jobs(jobs, selected):
    if not selected:
        return jobs
    known = {job.id for job in jobs}
    missing = [item for item in selected if item not in known]
    if missing:
        raise ConfigError(f"Unknown job id: {', '.join(missing)}")
    return [job for job in jobs if job.id in selected]


def run_cli(args: argparse.Namespace, root: Path, passed: list[str]) -> int:
    from ambient_studio.modular.manifest import Job, Stem, apply_overrides, load_manifest
    from ambient_studio.modular.runner import run_jobs

    conflicts = []
    for name in ("auto", "upload", "test", "make_samples", "check", "check_keys", "youtube_login"):
        if getattr(args, name):
            conflicts.append("--" + name.replace("_", "-"))
    if any(arg == "--config" or arg.startswith("--config=") for arg in passed):
        conflicts.append("--config")
    if conflicts:
        raise ConfigError(f"Modular pipeline options cannot be combined with {', '.join(conflicts)}")
    if args.manifest and args.batch:
        raise ConfigError("Use either --manifest or --batch")
    if args.batch and not is_manifest_batch(args):
        raise ConfigError("Use --manifest FILE or --batch FILE.yaml for the modular pipeline")
    if args.preview_60s and args.stage:
        raise ConfigError("Use either --preview-60s or --stage")
    if args.force and args.stage in ("build_loop", "mux_final"):
        raise ConfigError("--force with a single stage is supported only for normalize_audio; omit --stage to rebuild all stages")

    manifest = args.manifest or (args.batch if is_manifest_batch(args) else None)
    swap = Path(args.audio_only_swap).expanduser().resolve() if args.audio_only_swap else None

    if args.audio and not swap:
        raise ConfigError("--audio requires --audio-only-swap VIDEO")
    if swap:
        if args.preview_60s or args.hours is not None:
            raise ConfigError("--audio-only-swap keeps the existing video's duration; remove --preview-60s or --hours")
        if args.stage not in (None, "normalize_audio", "mux_final"):
            raise ConfigError("--audio-only-swap supports only normalize_audio and mux_final stages")
        if args.encoder or args.fps:
            raise ConfigError("--audio-only-swap copies the existing video; remove --encoder or --fps")

    if swap and args.audio:
        if manifest or args.job:
            raise ConfigError("Choose replacement audio from either --audio or --manifest")
        stems = [Stem(Path(path).expanduser().resolve(), 0.8) for path in args.audio]
        jobs = [
            Job(
                id="audio-swap",
                scene_image=swap,
                motion_mode="static",
                duration_hours=10,
                rain_stems=stems,
                texture_stem=None,
                output_name="audio-swap.mp4",
                output_dir=(root / "output" / "modular").resolve(),
                scene_name=swap.stem,
            )
        ]
    else:
        if not manifest:
            candidates = [root / "batch.yaml", root / "manifest.json"]
            found = next((path for path in candidates if path.is_file()), None)
            if found is None:
                raise ConfigError("Specify --manifest batch.yaml or --manifest manifest.json")
            manifest = str(found)
        jobs = select_jobs(load_manifest(manifest), args.job)

    if swap:
        if len(jobs) != 1:
            raise ConfigError("Select one job with --job ID when using --audio-only-swap")
        jobs[0].swap_video = swap

    jobs = [
        apply_overrides(
            job,
            hours=args.hours,
            fps=args.fps,
            encoder=args.encoder,
            audio_bitrate=args.audio_bitrate,
        )
        for job in jobs
    ]
    return run_jobs(
        jobs,
        preview=args.preview_60s,
        dry_run=args.dry_run,
        force=args.force,
        stage=args.stage,
    )
