"""Turn sound keywords such as "strong rain, wind, guitar" into Freesound choices."""

from __future__ import annotations

import random
import re
import string

from ambient_studio.config import ConfigError
from ambient_studio.freesound import CC0, FreesoundError, SoundChoice, search_sounds

MAX_SOUNDS = 6
MAIN_VOLUME = 0.6
MIN_RATING = 3.5

ADJECTIVES = {"strong", "heavy", "hard", "light", "soft", "gentle", "calm", "slow", "quiet", "distant", "loud"}

RAIN = re.compile(r"\b(rain(?!forest|stick)|drizzl|downpour|thunderstorm|storm\b)")
THUNDER = re.compile(r"\b(thunder|lightning|storm\b)")
OCEAN = re.compile(r"\b(ocean|sea\b|seaside|seashore|waves?\b|surf\b|beach)")
MUSIC = re.compile(r"\b(guitar|jazz|piano|music|lo ?fi|saxophone|sax\b|violin|cello|flute|harp|melody|blues)")

# Search words that return closer matches than the keyword itself.
QUERIES = {
    "strong rain": "heavy rain",
    "hard rain": "heavy rain",
    "thunder": "distant thunder",
    "ocean": "ocean waves",
    "sea": "ocean waves",
    "waves": "ocean waves",
    "beach": "ocean waves",
    "chirping": "birds chirping",
    "birds": "birds chirping",
    "woods": "forest ambience",
    "forest": "forest ambience",
    "guitar": "acoustic guitar",
    "jazz": "jazz piano",
    "piano": "calm piano",
}

LABELS = {
    "ocean": "Ocean Waves",
    "sea": "Ocean Waves",
    "waves": "Ocean Waves",
    "beach": "Ocean Waves",
    "chirping": "Birdsong",
    "birds": "Birdsong",
    "woods": "Forest Sounds",
    "forest": "Forest Sounds",
}

# Words a matching title may use. The first pattern found in the keyword applies.
TITLES = [
    (THUNDER, THUNDER),
    (RAIN, RAIN),
    (OCEAN, OCEAN),
    (re.compile(r"\b(bird|chirp)"), re.compile(r"\b(bird|chirp)")),
    (re.compile(r"\b(woods?\b|woodland|forest)"), re.compile(r"\b(woods\b|woodland|forest)")),
    (re.compile(r"\bwind(s|y)?\b"), re.compile(r"\bwind(s|y)?\b")),
]

UNWANTED = re.compile(
    r"\b(footsteps?|walk(ing)?|talk(ing)?|voices?|speech|people|crowd|traffic|highway|street|train|siren|alarm|"
    r"horror|scary|creepy|creature|monster|dogs?|rooster|cages?|metal|drums?|8 bit|scale|vocals?|dance|happy|"
    r"jets?|airplanes?|cars|city|footprints|steps)\b"
)


def _words(text: str) -> str:
    """Lowercase text with camelCase, digits, and punctuation separated."""
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text)
    text = re.sub(r"(?<=[A-Za-z])(?=\d)|(?<=\d)(?=[A-Za-z])", " ", text)
    return re.sub(r"[\W_]+", " ", text).strip().lower()


def parse_sounds(values: list[str] | None) -> list[str] | None:
    """Accept a quoted comma list or separate words, since PowerShell splits unquoted commas."""
    if values is None:
        return None
    parts = [" ".join(part.lower().split()) for value in values for part in value.split(",")]
    keywords: list[str] = []
    prefix = ""
    for part in parts:
        part = re.sub(r"\s+sounds?$", "", f"{prefix} {part}".strip())
        prefix = ""
        if part in ADJECTIVES:
            prefix = part
        elif part and part not in keywords:
            keywords.append(part)
    if prefix:
        raise ConfigError(f"--sounds: {prefix!r} needs a sound after it, for example \"{prefix} rain\"")
    if not keywords:
        raise ConfigError('--sounds needs at least one keyword, for example --sounds "rain, wind"')
    if len(keywords) > MAX_SOUNDS:
        raise ConfigError(f"--sounds accepts up to {MAX_SOUNDS} keywords")
    return keywords


def has_rain(keywords: list[str]) -> bool:
    return any(RAIN.search(keyword) for keyword in keywords)


def is_music(keyword: str) -> bool:
    return bool(MUSIC.search(_words(keyword)))


def label_for(keyword: str) -> str:
    return LABELS.get(keyword) or string.capwords(keyword)


def volumes_for(keywords: list[str]) -> dict[str, float]:
    """Keep one main sound in front and place the others quietly behind it."""
    main = next((k for k in keywords if RAIN.search(k) or OCEAN.search(k)), keywords[0])
    volumes = {}
    for keyword in keywords:
        if keyword == main:
            volumes[keyword] = MAIN_VOLUME
        elif THUNDER.search(keyword):
            volumes[keyword] = 0.22
        elif RAIN.search(keyword) or OCEAN.search(keyword):
            volumes[keyword] = 0.45
        else:
            volumes[keyword] = 0.35
    return volumes


def _title_pattern(keyword: str) -> re.Pattern:
    for keyword_pattern, title_pattern in TITLES:
        if keyword_pattern.search(keyword):
            return title_pattern
    words = [word for word in _words(keyword).split() if word not in ADJECTIVES] or [_words(keyword)]
    return re.compile(r"\b(" + "|".join(re.escape(word) for word in words) + ")")


def find_sound(keyword: str, settings: dict, *, previous: set[int], chosen: set[int]) -> SoundChoice:
    """Pick a well-rated CC0 recording whose title matches the keyword."""
    query = QUERIES.get(keyword, keyword)
    excluded = []
    if not THUNDER.search(keyword):
        excluded.append(("thunder", THUNDER))
        if not RAIN.search(keyword):
            excluded.append(("rain", RAIN))
    query = " ".join([query, *(f"-{word}" for word, _ in excluded)])
    title = _title_pattern(keyword)

    def suitable(sound: SoundChoice) -> bool:
        name = _words(sound.name)
        details = name + " " + " ".join(_words(tag) for tag in sound.tags)
        if sound.sound_id in chosen or not title.search(name):
            return False
        if any(pattern.search(details) for _, pattern in excluded):
            return False
        if MUSIC.search(name) and not is_music(keyword):
            return False
        return not any(match.group(0) not in keyword for match in UNWANTED.finditer(name))

    matches: list[SoundChoice] = []
    for rating in (MIN_RATING, None):
        results = search_sounds(
            query,
            min_duration=float(settings.get("min_duration", 25)),
            max_duration=float(settings.get("max_duration", 600)),
            license_name=str(settings.get("license", CC0)),
            sort="score",
            page_size=50,
            min_rating=rating,
        )
        known = {sound.sound_id for sound in matches}
        matches += [sound for sound in results if sound.sound_id not in known and suitable(sound)]
        if any(sound.sound_id not in previous for sound in matches):
            break
    if not matches:
        raise FreesoundError(
            f"No Creative Commons 0 recording matched {keyword!r}. Try a simpler or different keyword."
        )
    fresh = [sound for sound in matches if sound.sound_id not in previous] or matches
    # Longer recordings repeat less noticeably overnight.
    longer = [sound for sound in fresh if sound.duration >= 60]
    return random.choice((longer if len(longer) >= 3 else fresh)[:8])
