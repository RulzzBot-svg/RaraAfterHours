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

A full render does not redraw every frame of the 3 hours. It encodes one short looping picture, repeats that loop, and mixes the rain audio once. The terminal shows FFmpeg progress while this runs. The first full render of a scene spends a few minutes on the loop. Later renders of the same scene reuse the cached loop.

## Config

All settings for one video live in `config.yaml` (JSON works too):

- `video.scene`: 16:9 still image. JPG, JPEG, PNG, and WebP work.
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

## Automated videos

Put saved scene images in `assets/scenes/`. JPG, JPEG, PNG, and WebP all work. A 16:9 image fits best.

`--auto` makes one new video without editing `config.yaml`:

1. The next unused image in `assets/scenes/` is used, in filename order. Gemini is called only when that folder has no saved images besides the starter `cozy-window.png`.
2. Freesound supplies Creative Commons 0 rain, and thunder when a matching CC0 sound is found. Without a Freesound key, the local sample rain is used.
3. The renderer adds the looping rain overlay and builds the MP4.
4. `--upload` sends that full render to YouTube.

A full render marks that image as used, so the next `--auto` run takes the following image. Previews with `--test` do not mark an image used. To start the folder over, delete `.cache/ambient-studio/used-scenes.json`.

```powershell
python main.py --auto --test
python main.py --auto --count 3 --test
python main.py --auto --upload
```

`--auto --upload` renders the full duration from `automation.yaml` and uploads it as private. You can make the Gemini images yourself and drop them in `assets/scenes/`. The tool uses the next unused image, adds rain, and does not call the Gemini API.

Copy `.env.example` to `.env` and add your keys:

```powershell
copy .env.example .env
```

- `GEMINI_API_KEY`: create a key at [Google AI Studio](https://aistudio.google.com/apikey).
- `FREESOUND_API_KEY`: apply at [https://freesound.org/apiv2/apply](https://freesound.org/apiv2/apply). The pipeline uses the official API and keeps only sounds marked Creative Commons 0. It downloads the high-quality preview, which the API allows with that key.

Check what the project can see:

```powershell
python main.py --check-keys
```

Make a 15-second automated preview. This stays on your computer:

```powershell
python main.py --auto --test
```

The files land in `runs/<timestamp>/`.

### YouTube upload

1. In Google Cloud, create a project, enable **YouTube Data API v3**, and create an OAuth client of type **Desktop**.
2. Download the JSON and save it as `client_secrets.json` in this folder.
3. Sign in once:

```powershell
python main.py --youtube-login
```

4. Render and upload:

```powershell
python main.py --auto --upload
```

If the render finished and the upload failed, upload that same file again without rendering:

```powershell
python main.py --upload-last
```

`automation.yaml` starts with `privacy: private`. Change it to `unlisted` or `public` when you want the video visible. The first Google sign-in can show an unverified-app warning until that Cloud project is verified.

To run this every day, point Windows Task Scheduler at `scripts/daily-upload.ps1`.

## Notes

- Full exports are long. Use `--test` before an overnight render.
- A mostly still 1080p file is often a few GB for several hours. Leave free disk space.
- `encode.preset: veryfast` is the default so multi-hour jobs finish in reasonable time. `medium` makes a smaller file and takes longer.
- Freesound allows free API use for non-commercial purposes. A monetized channel needs their commercial API permission: [https://freesound.org/docs/api/terms_of_use.html](https://freesound.org/docs/api/terms_of_use.html).
- YouTube can treat large batches of very similar generated videos as reused content. Review each upload before making the channel public.
- Sample audio in `assets/` is generated for local testing. Automated videos use the Freesound downloads instead.
