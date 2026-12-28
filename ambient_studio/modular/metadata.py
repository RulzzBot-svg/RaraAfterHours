"""Write local YouTube metadata drafts. This module never uploads anything."""

from __future__ import annotations

from pathlib import Path

from ambient_studio.modular.manifest import Job


def render_metadata(job: Job) -> str:
    hours = f"{job.duration_hours:g}"
    scene = job.scene_name.strip()
    scene = scene[:1].upper() + scene[1:]
    sounds = []
    if job.rain_stems:
        sounds.append("Rain")
    if job.texture_stem:
        name = job.texture_stem.path.stem.lower()
        if "fire" in name:
            sounds.append("Crackling Fireplace")
        elif "piano" in name:
            sounds.append("Soft Piano")
        elif "room" in name:
            sounds.append("Room Tone")
        else:
            sounds.append("Gentle Ambience")
    sound_text = " & ".join(sounds)

    titles = []
    if job.duration_hours >= 8:
        titles.append(f"(No Ads) {sound_text} at Night | {hours}-Hour Deep Sleep | {scene}")
    titles.extend(
        [
            f"{scene} | {hours} Hours of {sound_text} for Sleep",
            f"Cozy {scene} Ambience | Relax, Study, and Unwind",
        ]
    )
    titles = [title[:100] for title in titles]

    description = job.description.strip() or (
        f"Settle into {scene} with {sound_text.lower()}. "
        "A quiet place to rest, read, study, or fall asleep."
    )
    credits = []
    for stem in job.stems:
        credit = stem.attribution or f"{stem.path.name} - add the creator, source, and license before publishing"
        credits.append(f"- {credit}")

    lines = [
        "DRAFT - review before scheduling in YouTube Studio. Nothing has been uploaded.",
        f"Job: {job.id}",
        f"Duration: {hours} hours",
        "",
        "TITLE IDEAS",
        *[f"{index}. {title}" for index, title in enumerate(titles, 1)],
    ]
    if job.duration_hours >= 8:
        lines.append("Use the (No Ads) title only after confirming that the video will not show ads.")
    lines += [
        "",
        "DESCRIPTION",
        description,
        "",
        f"Scene: {scene}",
        f"Length: {hours} hours",
        "",
        "Sound credits:",
        *credits,
        "",
        "What cozy scene would you like to hear next?",
        "",
        "Rara After Hours",
        "",
        "#CozyAmbience #SleepSounds #RelaxingSounds",
        "",
        "TAGS",
        "rain sounds, sleep, ambience, cozy rain, relaxing rain, deep sleep, cozy ambience",
        "",
    ]
    return "\n".join(lines)


def write_metadata(job: Job) -> Path:
    path = job.work_dir / "metadata.txt"
    content = render_metadata(job)
    path.parent.mkdir(parents=True, exist_ok=True)
    generated = path.with_name(".metadata-generated.txt")
    if path.exists():
        existing = path.read_text(encoding="utf-8")
        if existing == content:
            print(f"[{job.id}] Metadata: {path}", flush=True)
            return path
        if generated.is_file() and existing == generated.read_text(encoding="utf-8"):
            path.write_text(content, encoding="utf-8")
            generated.write_text(content, encoding="utf-8")
            print(f"[{job.id}] Metadata: {path}", flush=True)
            return path
        # Preserve any edits made during review.
        draft = path.with_name("metadata-draft.txt")
        index = 2
        while draft.exists():
            if draft.read_text(encoding="utf-8") == content:
                print(f"[{job.id}] Kept existing metadata; new draft: {draft}", flush=True)
                return draft
            draft = path.with_name(f"metadata-draft-{index}.txt")
            index += 1
        path = draft
    path.write_text(content, encoding="utf-8")
    if path.name == "metadata.txt":
        generated.write_text(content, encoding="utf-8")
    print(f"[{job.id}] Metadata: {path}", flush=True)
    return path
