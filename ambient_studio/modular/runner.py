"""Coordinate the three independent rendering stages."""

from __future__ import annotations

import sys

from ambient_studio.modular.build_loop import build_loop, check_encoder
from ambient_studio.modular.manifest import Job, validate_job
from ambient_studio.modular.metadata import write_metadata
from ambient_studio.modular.mux_final import mux_final
from ambient_studio.modular.normalize_audio import normalize_audio
from ambient_studio.modular.state import Context


def run_job(
    job: Job,
    *,
    preview: bool = False,
    dry_run: bool = False,
    force: bool = False,
    stage: str | None = None,
) -> None:
    ctx = Context(job, dry_run=dry_run, force=force)
    print(f"\n== {job.id}: {job.duration_hours:g} hours ==", flush=True)
    if not dry_run:
        write_metadata(job)

    stems = normalize_audio(ctx, require=stage in ("build_loop", "mux_final"))
    if stage == "normalize_audio":
        finish(ctx, "normalize_audio completed")
        return

    visual = None
    if not job.swap_video:
        visual, preview_file = build_loop(ctx, stems, require=stage == "mux_final")
        if preview or stage == "build_loop":
            finish(ctx, "build_loop completed")
            if not dry_run:
                print(f"[{job.id}] Preview: {preview_file}", flush=True)
            return

    output = mux_final(ctx, stems, visual)
    finish(ctx, "completed")
    if not dry_run:
        print(f"[{job.id}] Wrote {output}", flush=True)


def finish(ctx: Context, status: str) -> None:
    if not ctx.dry_run:
        ctx.state["status"] = status
        ctx.save()


def run_jobs(
    jobs: list[Job],
    *,
    preview: bool = False,
    dry_run: bool = False,
    force: bool = False,
    stage: str | None = None,
    on_complete=None,
) -> int:
    if dry_run:
        print(
            "Dry run: normalization commands initially show the full input duration and zero gain. "
            "The actual render adjusts trimming and gain after analyzing each audio file.",
            flush=True,
        )
    checked: set[str] = set()
    errors = []
    for job in jobs:
        try:
            validate_job(job)
            if not job.swap_video and job.encoder not in checked:
                check_encoder(job.encoder)
                checked.add(job.encoder)
        except (OSError, RuntimeError, ValueError) as exc:
            errors.append(str(exc))
    if errors:
        raise ValueError("\n".join(errors))

    failed = []
    for job in jobs:
        try:
            run_job(job, preview=preview, dry_run=dry_run, force=force, stage=stage)
            if on_complete is not None and not dry_run and not preview and stage in (None, "mux_final"):
                on_complete(job)
        except (OSError, RuntimeError, ValueError) as exc:
            print(f"Error [{job.id}]: {exc}", file=sys.stderr, flush=True)
            failed.append(job.id)
    if failed:
        print(
            f"Failed jobs: {', '.join(failed)}. Run the same command again to resume completed steps.",
            file=sys.stderr,
        )
        return 1
    if dry_run:
        print("\nDry run completed. No media or state files were written.", flush=True)
    return 0
