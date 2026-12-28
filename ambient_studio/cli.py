"""Command-line entry point."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from ambient_studio.config import ConfigError, load_config
from ambient_studio.envfile import load_env
from ambient_studio.ffmpeg_support import FFmpegError, ffmpeg_version
from ambient_studio.freesound import FreesoundError
from ambient_studio.gemini_images import GeminiError
from ambient_studio.pipeline import automation_root, run_auto
from ambient_studio.render import render_batch, render_config
from ambient_studio.samples import ensure_samples, project_root_from
from ambient_studio.youtube_upload import YouTubeError, login


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Rara After Hours: render a long, sleep-friendly ambient MP4 from a config file.",
    )
    parser.add_argument("--config", default="config.yaml", help="YAML or JSON config file")
    parser.add_argument("--batch", metavar="FOLDER", help="Render every config in a folder")
    parser.add_argument(
        "--test",
        action="store_true",
        help="Render a 15-second preview instead of the full duration",
    )
    parser.add_argument(
        "--make-samples",
        action="store_true",
        help="Generate the starter scene, rain, thunder, and ambient pad",
    )
    parser.add_argument("--check", action="store_true", help="Confirm FFmpeg is available and exit")
    parser.add_argument("--check-keys", action="store_true", help="Show which automation keys are present")
    parser.add_argument(
        "--auto",
        action="store_true",
        help="Use the next saved scene, or Gemini if none are saved, then add rain and render",
    )
    parser.add_argument("--upload", action="store_true", help="Upload the automated full render to YouTube")
    parser.add_argument("--count", type=int, default=1, help="How many automated videos to make")
    parser.add_argument("--youtube-login", action="store_true", help="Sign in to YouTube and save the token")
    parser.add_argument("--verbose", action="store_true", help="Print the FFmpeg command and live stats")
    from ambient_studio.modular.cli import add_arguments

    add_arguments(parser)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        root = project_root_from(Path.cwd())
        from ambient_studio.modular.cli import requested, run_cli

        if requested(args):
            passed = argv if argv is not None else sys.argv[1:]
            return run_cli(args, root, passed)

        load_env(root)

        if args.check:
            print(ffmpeg_version())
            return 0

        if args.check_keys:
            _print_key_status(root)
            return 0

        if args.youtube_login:
            token = login(root)
            print(f"Saved YouTube login to {token}")
            return 0

        if args.auto:
            run_auto(
                automation_root(),
                test=args.test,
                upload=args.upload,
                count=args.count,
                verbose=args.verbose,
            )
            return 0

        passed = argv if argv is not None else sys.argv[1:]
        if args.make_samples:
            written = ensure_samples(root, force=False)
            if written:
                for path in written:
                    print(f"Wrote {path}")
            else:
                print("Sample assets already exist.")
            wants_render = args.test or args.batch or "--config" in passed
            if not wants_render:
                return 0

        if args.batch:
            folder = Path(args.batch)
            if not folder.is_dir():
                raise ConfigError(f"Batch folder not found: {folder}")
            render_batch(folder, test=args.test, verbose=args.verbose)
            return 0

        config = load_config(args.config)
        render_config(config, test=args.test, verbose=args.verbose)
        return 0
    except (
        ConfigError,
        FFmpegError,
        FreesoundError,
        GeminiError,
        YouTubeError,
        OSError,
        RuntimeError,
        ValueError,
    ) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


def _print_key_status(root: Path) -> None:
    checks = {
        "GEMINI_API_KEY": bool(os.environ.get("GEMINI_API_KEY", "").strip()),
        "FREESOUND_API_KEY": bool(os.environ.get("FREESOUND_API_KEY", "").strip()),
        "client_secrets.json": (root / "client_secrets.json").is_file(),
        "token.json": (root / "token.json").is_file(),
    }
    for name, present in checks.items():
        print(f"{name}: {'yes' if present else 'no'}")
