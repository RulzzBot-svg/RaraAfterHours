import contextlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ambient_studio.config import ConfigError
from ambient_studio.ffmpeg_support import FFmpegError, run
from ambient_studio.modular.manifest import load_manifest, validate_job
from ambient_studio.modular.metadata import render_metadata, write_metadata
from ambient_studio.modular.normalize_audio import silence_bounds
from ambient_studio.modular.process import duration_of, execute, probe, stream
from ambient_studio.modular.runner import run_job, run_jobs

ROOT = Path(__file__).resolve().parents[1]


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def write(self, jobs, defaults=None):
        path = self.base / "manifest.json"
        path.write_text(json.dumps({"jobs": jobs, "defaults": defaults or {}}), encoding="utf-8")
        return path

    def job(self, **changes):
        data = {
            "id": "cabin",
            "scene_image": str(ROOT / "assets/scenes/cozy-window.png"),
            "motion_mode": "static",
            "rain_stems": [{"path": str(ROOT / "assets/audio/rain.wav"), "attribution": "Rain by Tester, CC0"}],
            "output_name": "cabin.mp4",
        }
        data.update(changes)
        return data

    def test_examples_include_flagship_and_companion(self):
        jobs = load_manifest(ROOT / "batch.yaml")
        self.assertEqual([job.duration_hours for job in jobs], [10, 3])
        self.assertEqual(jobs[0].id, "cabin-fireplace-10h")

    def test_defaults_and_json(self):
        job = load_manifest(self.write([self.job(texture_stem=str(ROOT / "assets/audio/thunder.wav"))]))[0]
        self.assertEqual(job.duration_hours, 10)
        self.assertEqual((job.width, job.height, job.fps), (1920, 1080, 30))
        self.assertEqual(job.texture_stem.volume, 0.3)

    def test_rejects_invalid_jobs(self):
        for changes in (
            {"motion_mode": "rain_overlay"},
            {"duration_hours": 0},
            {"duration_hours": 13},
            {"fps": 60},
            {"output_name": "../escape.mp4"},
            {"audio_bitrate": "64k"},
        ):
            with self.subTest(changes=changes), self.assertRaises(ConfigError):
                load_manifest(self.write([self.job(**changes)]))
        with self.assertRaises(ConfigError):
            load_manifest(self.write([self.job(), self.job()]))

    def test_trims_only_leading_and_trailing_silence(self):
        log = (
            "silence_start: 0\nsilence_end: 1.2 | silence_duration: 1.2\n"
            "silence_start: 3\nsilence_end: 4 | silence_duration: 1\n"
            "silence_start: 8\nsilence_end: 10 | silence_duration: 2\n"
        )
        self.assertEqual(silence_bounds(log, 10), (1.2, 8))
        with self.assertRaises(FFmpegError):
            silence_bounds("silence_start: 0\n", 10)

    def test_metadata_preserves_review_edits(self):
        long_job = load_manifest(self.write([self.job()]))[0]
        short_job = load_manifest(self.write([self.job(duration_hours=3)]))[0]
        self.assertIn("(No Ads)", render_metadata(long_job))
        self.assertNotIn("(No Ads)", render_metadata(short_job))
        with contextlib.redirect_stdout(io.StringIO()):
            path = write_metadata(long_job)
            self.assertIn("Rain by Tester, CC0", path.read_text(encoding="utf-8"))
            write_metadata(short_job)
            self.assertNotIn("(No Ads)", path.read_text(encoding="utf-8"))
            path.write_text("My edited draft", encoding="utf-8")
            other = write_metadata(long_job)
        self.assertEqual(path.read_text(encoding="utf-8"), "My edited draft")
        self.assertNotEqual(path, other)

    def test_failures_report_last_thirty_lines(self):
        command = [
            sys.executable, "-c",
            "import sys\nfor i in range(40): print('line-%02d' % i, file=sys.stderr)\nsys.exit(3)",
        ]
        for runner in (execute, run, lambda cmd: run(cmd, capture=True)):
            with self.subTest(runner=runner), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(FFmpegError) as caught:
                    runner(command)
                message = str(caught.exception)
                self.assertIn("line-10", message)
                self.assertIn("line-39", message)
                self.assertNotIn("line-09", message)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg is required")
    def test_dry_run_writes_nothing_and_checks_missing_files(self):
        job = load_manifest(self.write([self.job()]))[0]
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(run_jobs([job], dry_run=True), 0)
        self.assertIn("-c:v copy", output.getvalue())
        self.assertFalse(job.output_dir.exists())
        job.scene_image = self.base / "missing.png"
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(ValueError):
            run_jobs([job], dry_run=True)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg is required")
class ModularRenderTests(unittest.TestCase):
    def test_preview_resume_failure_and_audio_swap(self):
        with tempfile.TemporaryDirectory() as raw:
            base = Path(raw)
            manifest = base / "manifest.json"
            manifest.write_text(json.dumps({
                "defaults": {"width": 320, "height": 180, "fps": 24},
                "jobs": [{
                    "id": "rain",
                    "scene_image": str(ROOT / "assets/scenes/cozy-window.png"),
                    "motion_mode": "rain_overlay",
                    "rain_overlay": str(ROOT / "assets/examples/rain-loop.mp4"),
                    "rain_stems": [str(ROOT / "assets/audio/rain.wav")],
                    "texture_stem": str(ROOT / "assets/audio/ambient-pad.wav"),
                    "duration_hours": 0.02,
                }],
            }), encoding="utf-8")
            job = load_manifest(manifest)[0]
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                validate_job(job)
                run_job(job, preview=True)
                preview = job.work_dir / "preview-60s.mp4"
                preview_video = stream(probe(preview), "video", preview)
                self.assertEqual((preview_video["width"], preview_video["height"]), (180, 320))
                self.assertAlmostEqual(duration_of(probe(preview), preview, "video"), 60, places=2)
                self.assertFalse((job.output_dir / "rain.mp4").exists())

                with patch("ambient_studio.modular.runner.mux_final", side_effect=FFmpegError("simulated failure")):
                    with self.assertRaises(FFmpegError):
                        run_job(job)

                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    run_job(job)
                self.assertIn("Resume: build_loop.visual already completed", output.getvalue())
                final = job.output_dir / "rain.mp4"
                info = probe(final)
                final_video = stream(info, "video", final)
                self.assertEqual((final_video["width"], final_video["height"]), (320, 180))
                self.assertAlmostEqual(duration_of(info, final, "video"), 72, delta=0.1)
                self.assertEqual(stream(info, "audio", final)["sample_rate"], "48000")

                job.swap_video = final
                validate_job(job)
                run_job(job)
                swapped = job.work_dir / "rain-audio-swap.mp4"
                self.assertTrue(swapped.is_file())

            def video_hash(path):
                return subprocess.run(
                    ["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:v:0", "-c", "copy", "-f", "md5", "-"],
                    check=True, capture_output=True, text=True,
                ).stdout

            self.assertEqual(video_hash(final), video_hash(swapped))
            state = json.loads((job.work_dir / "resume_state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["steps"]["mux_final.final"]["status"], "completed")


    def test_jpeg_scene_produces_standard_yuv420p(self):
        from PIL import Image

        with tempfile.TemporaryDirectory() as raw:
            base = Path(raw)
            image = base / "cozy-bed-guitar.jpeg"
            with Image.open(ROOT / "assets/scenes/cozy-window.png") as source:
                source.convert("RGB").resize((320, 180)).save(image, "JPEG")
            manifest = base / "manifest.json"
            manifest.write_text(json.dumps({
                "defaults": {"width": 320, "height": 180, "fps": 24},
                "jobs": [{
                    "id": "jpeg",
                    "scene_image": str(image),
                    "motion_mode": "subtle_pan",
                    "rain_stems": [str(ROOT / "assets/audio/rain.wav")],
                }],
            }), encoding="utf-8")
            job = load_manifest(manifest)[0]
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                validate_job(job)
                run_job(job, preview=True)
            preview = job.work_dir / "preview-60s.mp4"
            video = stream(probe(preview), "video", preview)
            self.assertEqual(video["pix_fmt"], "yuv420p")
            self.assertEqual(video.get("color_range"), "tv")


if __name__ == "__main__":
    unittest.main()
