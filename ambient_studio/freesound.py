"""Search Freesound for Creative Commons 0 audio and download preview files."""

from __future__ import annotations

import json
import random
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from ambient_studio.envfile import require_env
from ambient_studio.ffmpeg_support import find_ffmpeg, run

CC0 = "Creative Commons 0"
SEARCH_URL = "https://freesound.org/apiv2/search/"


class FreesoundError(RuntimeError):
    pass


@dataclass
class SoundChoice:
    sound_id: int
    name: str
    username: str
    license: str
    duration: float
    page_url: str
    preview_url: str
    tags: tuple[str, ...] = ()

    def credit_line(self) -> str:
        return f'"{self.name}" by {self.username} ({self.page_url}), {self.license}'


def choose_sound(
    query: str,
    *,
    min_duration: float,
    max_duration: float,
    license_name: str = CC0,
) -> SoundChoice:
    if license_name != CC0:
        raise FreesoundError("This pipeline only downloads Creative Commons 0 sounds.")
    results = search_sounds(
        query,
        min_duration=min_duration,
        max_duration=max_duration,
        license_name=license_name,
    )
    if not results:
        raise FreesoundError(f"No Creative Commons 0 sounds matched {query!r}.")
    return random.choice(results[:8])


def search_sounds(
    query: str,
    *,
    min_duration: float,
    max_duration: float,
    license_name: str = CC0,
    sort: str = "rating_desc",
    page_size: int = 15,
    min_rating: float | None = None,
) -> list[SoundChoice]:
    token = require_env("FREESOUND_API_KEY")
    filters = (
        f'license:"{license_name}" '
        f"duration:[{min_duration:.1f} TO {max_duration:.1f}]"
    )
    if min_rating is not None:
        filters += f" avg_rating:[{min_rating:g} TO *]"
    params = {
        "query": query,
        "filter": filters,
        "sort": sort,
        "page_size": str(page_size),
        "fields": "id,name,username,license,duration,previews,url,tags",
        "token": token,
    }
    url = SEARCH_URL + "?" + urllib.parse.urlencode(params)
    payload = _get_json(url)
    choices: list[SoundChoice] = []
    for item in payload.get("results") or []:
        choice = _choice_from_result(item)
        if choice is not None:
            choices.append(choice)
    return choices


def download_wav(choice: SoundChoice, destination: Path) -> Path:
    if choice.license != CC0:
        raise FreesoundError(f"Refusing to download non-CC0 sound {choice.sound_id}.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    preview = destination.with_suffix(".mp3")
    _download_file(choice.preview_url, preview)
    ffmpeg, _ = find_ffmpeg()
    run(
        [
            ffmpeg,
            "-y",
            "-i",
            str(preview),
            "-ac",
            "2",
            "-ar",
            "48000",
            "-c:a",
            "pcm_s16le",
            str(destination),
        ],
        capture=True,
    )
    preview.unlink(missing_ok=True)
    return destination


def _choice_from_result(item: dict) -> SoundChoice | None:
    if not _is_cc0(str(item.get("license") or "")):
        return None
    license_name = CC0
    previews = item.get("previews") or {}
    preview_url = previews.get("preview-hq-mp3") or previews.get("preview-lq-mp3")
    if not preview_url:
        return None
    sound_id = int(item["id"])
    return SoundChoice(
        sound_id=sound_id,
        name=str(item.get("name") or f"sound-{sound_id}"),
        username=str(item.get("username") or "unknown"),
        license=license_name,
        duration=float(item.get("duration") or 0),
        page_url=str(item.get("url") or f"https://freesound.org/s/{sound_id}/"),
        preview_url=str(preview_url),
        tags=tuple(str(tag) for tag in item.get("tags") or []),
    )


def _is_cc0(license_name: str) -> bool:
    """Accept the license name and the deed URL Freesound actually returns."""
    value = license_name.strip().lower().rstrip("/")
    if value == CC0.lower():
        return True
    return value.endswith("creativecommons.org/publicdomain/zero/1.0")


def _get_json(url: str) -> dict:
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise FreesoundError(f"Freesound search failed ({exc.code}): {_redact(detail)}") from exc
    except urllib.error.URLError as exc:
        raise FreesoundError(f"Could not reach Freesound: {exc.reason}") from exc


def _download_file(url: str, destination: Path) -> None:
    token = require_env("FREESOUND_API_KEY")
    request = urllib.request.Request(url, headers={"Authorization": f"Token {token}"})
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            destination.write_bytes(response.read())
    except urllib.error.HTTPError as exc:
        raise FreesoundError(f"Freesound download failed ({exc.code}) for {url}") from exc
    except urllib.error.URLError as exc:
        raise FreesoundError(f"Could not download Freesound preview: {exc.reason}") from exc
    if destination.stat().st_size < 1000:
        raise FreesoundError(f"Downloaded preview is too small: {destination}")


def _redact(text: str) -> str:
    token = ""
    try:
        token = require_env("FREESOUND_API_KEY")
    except RuntimeError:
        return text[-1500:]
    return text.replace(token, "[redacted]")[-1500:]
