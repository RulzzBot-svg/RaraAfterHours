"""Command-line entry point."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ambient_studio.config import ConfigError, load_config
from ambient_studio.ffmpeg_support import FFmpegError, ffmpeg_version
from ambient_studio.render import render_batch, render_config
from ambient_studio.samples import ensure_samples, project_root_from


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
    parser.add_argument("--verbose", action="store_true", help="Print the FFmpeg command and live stats")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.check:
            print(ffmpeg_version())
            return 0

        passed = argv if argv is not None else sys.argv[1:]
        if args.make_samples:
            root = project_root_from(Path.cwd())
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
    except (ConfigError, FFmpegError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
