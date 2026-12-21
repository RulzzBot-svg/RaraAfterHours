"""Generate a starter scene, stems, and rain overlay so the first preview can run."""

from __future__ import annotations

import math
import random
import struct
import wave
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

from ambient_studio.ffmpeg_support import find_ffmpeg, run

SAMPLE_SCENE = Path("assets/scenes/cozy-window.png")
SAMPLE_RAIN = Path("assets/audio/rain.wav")
SAMPLE_THUNDER = Path("assets/audio/thunder.wav")
SAMPLE_MUSIC = Path("assets/audio/ambient-pad.wav")
SAMPLE_PATHS = (SAMPLE_SCENE, SAMPLE_RAIN, SAMPLE_THUNDER, SAMPLE_MUSIC)


def project_root_from(config_dir: Path) -> Path:
    """Walk up from a config file until the assets folder is found."""
    current = config_dir.resolve()
    for candidate in (current, *current.parents):
        if (candidate / "assets").is_dir() and (candidate / "main.py").is_file():
            return candidate
    return current


def samples_missing(root: Path) -> bool:
    return any(not (root / path).is_file() for path in SAMPLE_PATHS)


def ensure_samples(root: Path, *, force: bool = False) -> list[Path]:
    root = root.resolve()
    written: list[Path] = []
    scene = root / SAMPLE_SCENE
    rain = root / SAMPLE_RAIN
    thunder = root / SAMPLE_THUNDER
    music = root / SAMPLE_MUSIC
    for path in (scene.parent, rain.parent, root / "assets" / "overlays", root / "output"):
        path.mkdir(parents=True, exist_ok=True)

    if force or not scene.is_file():
        write_scene(scene)
        written.append(scene)
    if force or not rain.is_file():
        write_rain(rain)
        written.append(rain)
    if force or not thunder.is_file():
        write_thunder(thunder)
        written.append(thunder)
    if force or not music.is_file():
        write_music(music)
        written.append(music)
    return written


def write_scene(path: Path, width: int = 1920, height: int = 1080) -> None:
    rng = random.Random(7)
    image = Image.new("RGB", (width, height), (10, 14, 24))
    draw = ImageDraw.Draw(image, "RGBA")

    for y in range(height):
        t = y / max(height - 1, 1)
        color = (
            int(12 + 18 * t),
            int(16 + 14 * t),
            int(28 + 10 * t),
        )
        draw.line([(0, y), (width, y)], fill=color)

    # Distant wet street and soft window lights beyond the glass.
    for _ in range(48):
        x = rng.randint(40, width - 40)
        y = rng.randint(int(height * 0.28), int(height * 0.72))
        radius = rng.randint(8, 28)
        warm = rng.choice([(255, 196, 120), (255, 168, 92), (186, 214, 255)])
        alpha = rng.randint(40, 110)
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=(*warm, alpha))

    image = image.filter(ImageFilter.GaussianBlur(radius=7))
    draw = ImageDraw.Draw(image, "RGBA")

    # Interior wall and a warm lamp pool on the left.
    draw.rectangle((0, 0, int(width * 0.16), height), fill=(28, 20, 18, 255))
    draw.ellipse((-180, 520, 420, 1180), fill=(255, 170, 90, 38))
    draw.rectangle((70, 610, 150, 980), fill=(62, 42, 32, 255))
    draw.polygon([(40, 620), (180, 620), (150, 540), (70, 540)], fill=(214, 168, 112, 255))
    draw.ellipse((78, 500, 142, 560), fill=(255, 214, 150, 230))

    # Window frame.
    frame = (250, 90, 1680, 930)
    draw.rounded_rectangle(frame, radius=8, outline=(48, 36, 30, 255), width=28)
    draw.line((965, 104, 965, 916), fill=(48, 36, 30, 255), width=16)
    draw.line((264, 500, 1666, 500), fill=(48, 36, 30, 255), width=16)

    # Rain beads on the glass.
    glass = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    glass_draw = ImageDraw.Draw(glass, "RGBA")
    for _ in range(420):
        x = rng.randint(280, 1650)
        y = rng.randint(120, 900)
        length = rng.randint(8, 26)
        glass_draw.line((x, y, x + 1, y + length), fill=(210, 226, 240, rng.randint(28, 80)), width=1)
    for _ in range(90):
        x = rng.randint(290, 1640)
        y = rng.randint(130, 890)
        r = rng.randint(2, 5)
        glass_draw.ellipse((x, y, x + r, y + r + 2), fill=(230, 240, 250, rng.randint(50, 120)))
    image = Image.alpha_composite(image.convert("RGBA"), glass).convert("RGB")

    # Soft sill and a folded blanket corner so the frame feels indoor.
    draw = ImageDraw.Draw(image, "RGBA")
    draw.rectangle((230, 900, 1700, 980), fill=(54, 40, 34, 255))
    draw.polygon([(0, 860), (520, 820), (640, 1080), (0, 1080)], fill=(92, 58, 52, 255))
    draw.polygon([(0, 930), (470, 900), (560, 1080), (0, 1080)], fill=(122, 78, 68, 255))

    image = image.filter(ImageFilter.GaussianBlur(radius=0.6))
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, "PNG")


def write_rain(path: Path, seconds: float = 24.0) -> None:
    ffmpeg, _ = find_ffmpeg()
    path.parent.mkdir(parents=True, exist_ok=True)
    run(
        [
            ffmpeg,
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"anoisesrc=color=pink:amplitude=0.45:duration={seconds}:sample_rate=48000",
            "-f",
            "lavfi",
            "-i",
            f"anoisesrc=color=brown:amplitude=0.28:duration={seconds}:sample_rate=48000",
            "-f",
            "lavfi",
            "-i",
            f"anoisesrc=color=white:amplitude=0.08:duration={seconds}:sample_rate=48000",
            "-filter_complex",
            "[0:a]highpass=f=350,lowpass=f=6500,volume=0.9[body];"
            "[1:a]lowpass=f=280,volume=0.85[low];"
            "[2:a]highpass=f=2500,lowpass=f=8000,volume=0.18[spray];"
            "[body][low][spray]amix=inputs=3:normalize=0,volume=1.15,"
            "aformat=sample_fmts=s16:sample_rates=48000:channel_layouts=stereo[out]",
            "-map",
            "[out]",
            str(path),
        ],
        capture=True,
    )


def write_music(path: Path, seconds: float = 32.0) -> None:
    ffmpeg, _ = find_ffmpeg()
    path.parent.mkdir(parents=True, exist_ok=True)
    run(
        [
            ffmpeg,
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=110:sample_rate=48000:duration={seconds}",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=164.81:sample_rate=48000:duration={seconds}",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=196:sample_rate=48000:duration={seconds}",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=246.94:sample_rate=48000:duration={seconds}",
            "-filter_complex",
            "[0:a]volume=0.18[a];"
            "[1:a]volume=0.10[b];"
            "[2:a]volume=0.08[c];"
            "[3:a]volume=0.05[d];"
            "[a][b][c][d]amix=inputs=4:normalize=0,lowpass=f=900,highpass=f=70,"
            "tremolo=f=0.1:d=0.25,volume=0.7,"
            "aformat=sample_fmts=s16:sample_rates=48000:channel_layouts=stereo[out]",
            "-map",
            "[out]",
            str(path),
        ],
        capture=True,
    )


def write_thunder(path: Path, seconds: float = 36.0, sample_rate: int = 48000) -> None:
    rng = random.Random(21)
    total = int(seconds * sample_rate)
    left = [0.0] * total
    right = [0.0] * total
    strikes = (4.5, 13.0, 22.5, 30.0)
    for index, start in enumerate(strikes):
        _add_rumble(left, right, sample_rate, start, rng, pan=-0.25 + 0.15 * index)

    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "w") as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        frames = bytearray()
        for i in range(total):
            frames += struct.pack(
                "<hh",
                _clip_sample(left[i]),
                _clip_sample(right[i]),
            )
        handle.writeframes(frames)


def _add_rumble(
    left: list[float],
    right: list[float],
    sample_rate: int,
    start: float,
    rng: random.Random,
    pan: float,
) -> None:
    length = int(sample_rate * rng.uniform(3.2, 4.6))
    begin = int(start * sample_rate)
    phase = rng.random() * math.tau
    freq = rng.uniform(38.0, 52.0)
    gain_l = 0.55 * (1.0 - pan)
    gain_r = 0.55 * (1.0 + pan)
    noise = 0.0
    for i in range(length):
        pos = begin + i
        if pos >= len(left):
            break
        t = i / sample_rate
        attack = min(1.0, t / 0.18)
        release = math.exp(-t / 1.35)
        envelope = attack * release
        noise = noise * 0.96 + (rng.random() * 2.0 - 1.0) * 0.04
        tone = math.sin(phase + math.tau * freq * t) * 0.55
        sample = (tone + noise) * envelope * 0.7
        left[pos] += sample * gain_l
        right[pos] += sample * gain_r


def _clip_sample(value: float) -> int:
    clipped = max(-0.95, min(0.95, value))
    return int(clipped * 32767)


def write_rain_overlay(path: Path, width: int = 960, height: int = 540, fps: int = 24, seconds: float = 8.0) -> None:
    """Write a seamless rain loop: black background, pale streaks, meant for screen blend."""
    ffmpeg, _ = find_ffmpeg()
    path.parent.mkdir(parents=True, exist_ok=True)
    frames = int(round(fps * seconds))
    rng = random.Random(11)
    drops = []
    for _ in range(140):
        drops.append(
            {
                "x": rng.randint(0, width - 1),
                "y": rng.random() * height,
                "length": rng.randint(10, 28),
                "wraps": rng.choice((1, 1, 2)),
                "shade": rng.randint(150, 230),
            }
        )

    command = [
        ffmpeg,
        "-y",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{width}x{height}",
        "-r",
        str(fps),
        "-i",
        "-",
        "-an",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "18",
        "-pix_fmt",
        "yuv420p",
        str(path),
    ]
    proc_module = __import__("subprocess")
    proc = proc_module.Popen(command, stdin=proc_module.PIPE, stdout=proc_module.DEVNULL, stderr=proc_module.PIPE)
    assert proc.stdin is not None
    try:
        for frame_index in range(frames):
            image = Image.new("RGB", (width, height), (0, 0, 0))
            draw = ImageDraw.Draw(image)
            progress = frame_index / frames
            for drop in drops:
                y = (drop["y"] + drop["wraps"] * height * progress) % height
                x = drop["x"]
                shade = drop["shade"]
                draw.line((x, y, x + 1, y + drop["length"]), fill=(shade, shade, min(255, shade + 12)), width=1)
            proc.stdin.write(image.tobytes())
        proc.stdin.close()
        stderr = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
        code = proc.wait()
    except Exception:
        proc.kill()
        raise
    if code != 0:
        raise RuntimeError(f"Could not write rain overlay:\n{stderr[-2000:]}")
