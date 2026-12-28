"""Generate local metadata drafts for a batch manifest without rendering or uploading."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ambient_studio.modular.cli import select_jobs
from ambient_studio.modular.manifest import apply_overrides, load_manifest
from ambient_studio.modular.metadata import write_metadata


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", nargs="?", default="batch.yaml")
    parser.add_argument("--job", action="append", help="Generate metadata only for this job")
    parser.add_argument("--hours", help="Override duration for the metadata draft")
    args = parser.parse_args()
    try:
        jobs = select_jobs(load_manifest(args.manifest), args.job)
        for job in jobs:
            write_metadata(apply_overrides(job, hours=args.hours))
    except (OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
