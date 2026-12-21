# Rara After Hours

Local command-line tool for the Rara After Hours channel. It turns one 16:9 scene and optional ambient stems into a long, sleep-friendly MP4 for YouTube.

Python reads a single config file and hands the heavy work to FFmpeg. A full render stays in FFmpeg, so a 3-hour or 8-hour file does not get built frame by frame in Python.

## Setup

1. Install Python 3.10 or newer.
2. Install FFmpeg and confirm it is on your PATH:

```powershell
ffmpeg -version
```

On Windows, one option is `winget install Gyan.FFmpeg`. Close and reopen the terminal after installing.

3. From this folder, install the Python dependencies:

```powershell
python -m pip install -r requirements.txt
```

4. Check that the tool can see FFmpeg:

```powershell
python main.py --check
```

5. Starter scene and stems are included under `assets/`. To regenerate them:

```powershell
python main.py --make-samples
```

## Preview, then full render

Check balance, looping, and motion with a 15-second preview:

```powershell
python main.py --config config.yaml --test
```

The preview is written to `output/cozy-rain-preview.mp4`.

When the preview looks and sounds right, render the duration in the config:

```powershell
python main.py --config config.yaml
```

The sample config uses `duration: 3h` and writes `output/cozy-rain.mp4`.

## Config

All settings for one video live in `config.yaml` (JSON works too):

- `video.scene`: 16:9 still image
- `duration`: `3h`, `90m`, `1:30:00`, or seconds
- `audio.layers`: rain, thunder, music, or any other stem, each with its own `volume`
- `audio.warmth`: gentle high-cut and low-cut so hiss and rumble stay soft
- `video.motion`: slow zoom and drift, light breathing, vignette
- `video.rain_overlay`: optional looping rain layer. Leave `path` empty to generate one
- `encode`: H.264, `yuv420p`, AAC, 1080p defaults aimed at YouTube

Paths are relative to the config file. Change the scene, stems, volumes, or duration there. The code does not need edits for a new video.

Looped stems are crossfaded once into a seamless cache under `.cache/`, then streamed for the full duration. The mix gets a fade-in, a fade-out, and a limiter so the loop point and sudden peaks stay quiet.

## Batch

Put one config per video in `configs/`, each with its own `output` path, then:

```powershell
python main.py --batch configs --test
python main.py --batch configs
```

## Notes

- Full exports are long. Use `--test` before an overnight render.
- A mostly still 1080p file is often a few GB for several hours. Leave free disk space.
- `encode.preset: veryfast` is the default so multi-hour jobs finish in reasonable time. `medium` makes a smaller file and takes longer.
- YouTube upload, titles, and channel schedule are separate from this renderer. Sample audio is generated for this project; replace it with your own recordings or properly licensed music before publishing.
