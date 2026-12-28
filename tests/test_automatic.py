import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ambient_studio.cli import main
from ambient_studio.freesound import CC0, FreesoundError, SoundChoice
from ambient_studio.modular.automatic import find_image
from ambient_studio.pipeline import _load_used

ROOT = Path(__file__).resolve().parents[1]


class AutomaticTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "main.py").write_text("", encoding="utf-8")
        scenes = self.root / "assets" / "scenes"
        scenes.mkdir(parents=True)
        audio = self.root / "assets" / "audio"
        audio.mkdir(parents=True)
        for name in ("a-first.jpeg", "cozy-bed-guitar.jpeg", "z-last.jpg"):
            shutil.copyfile(ROOT / "assets/scenes/cozy-window.png", scenes / name)
        shutil.copyfile(ROOT / "assets/audio/rain.wav", audio / "rain.wav")
        shutil.copyfile(ROOT / "assets/audio/thunder.wav", audio / "thunder.wav")
        self.jobs = []
        self.fail = False

        def fake_run(jobs, **kwargs):
            self.jobs.extend(jobs)
            if self.fail:
                return 1
            if not kwargs.get("dry_run") and not kwargs.get("preview") and kwargs.get("on_complete"):
                for job in jobs:
                    kwargs["on_complete"](job)
            return 0

        def fake_search(query, **kwargs):
            base = 1 if query == "rain" else 10
            return [
                SoundChoice(i, f"{query} {i}", "tester", CC0, 30, f"https://freesound.org/s/{i}/", "https://example.com")
                for i in range(base, base + 3)
            ]

        def fake_download(choice, destination):
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / "assets/audio/rain.wav", destination)
            return destination

        self.patches = [
            patch("ambient_studio.cli.project_root_from", return_value=self.root),
            patch("ambient_studio.modular.runner.run_jobs", side_effect=fake_run),
            patch("ambient_studio.modular.automatic.search_sounds", side_effect=fake_search),
            patch("ambient_studio.modular.automatic.download_wav", side_effect=fake_download),
            patch.dict(os.environ, {"FREESOUND_API_KEY": "test-key"}),
        ]
        mocks = [p.start() for p in self.patches]
        self.download = mocks[3]

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.temp.cleanup()

    def call(self, *args):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = main(list(args))
        self.output = output.getvalue()
        return code

    def test_named_image_downloads_audio_and_reuses_it(self):
        self.assertEqual(self.call("--image", "cozy-bed-guitar.jpeg", "--preview-60s"), 0, self.output)
        preview = self.jobs[-1]
        self.assertEqual(preview.scene_image.name, "cozy-bed-guitar.jpeg")
        self.assertEqual(preview.duration_hours, 8)
        self.assertEqual(self.download.call_count, 2)
        self.assertIn("tester", preview.rain_stems[0].attribution)
        self.assertEqual(_load_used(self.root), [])

        self.assertEqual(self.call("--image", "cozy-bed-guitar", "--hours", "3"), 0, self.output)
        full = self.jobs[-1]
        self.assertEqual(full.duration_hours, 3)
        self.assertEqual(full.rain_stems[0].path, preview.rain_stems[0].path)
        self.assertEqual(self.download.call_count, 2)
        self.assertEqual(_load_used(self.root), ["cozy-bed-guitar.jpeg"])

    def test_next_continues_preview_then_advances(self):
        self.assertEqual(self.call("--image", "z-last.jpg", "--preview-60s"), 0, self.output)
        self.assertEqual(self.call("--next"), 0, self.output)
        self.assertEqual(self.jobs[-1].scene_image.name, "z-last.jpg")

        self.assertEqual(self.call("--next", "--preview-60s"), 0, self.output)
        self.assertEqual(self.jobs[-1].scene_image.name, "a-first.jpeg")

    def test_failed_render_does_not_mark_image_used(self):
        self.fail = True
        self.assertEqual(self.call("--next"), 1)
        self.assertEqual(_load_used(self.root), [])
        self.fail = False
        self.assertEqual(self.call("--next"), 0, self.output)
        self.assertEqual(_load_used(self.root), ["a-first.jpeg"])

    def test_dry_run_does_not_download_or_write(self):
        self.assertEqual(self.call("--next", "--dry-run"), 0, self.output)
        self.download.assert_not_called()
        self.assertFalse((self.root / "output").exists())
        self.assertFalse((self.root / ".cache").exists())

    def test_new_audio_avoids_previous_recordings(self):
        self.assertEqual(self.call("--image", "a-first.jpeg", "--preview-60s"), 0, self.output)
        first = self.jobs[-1].rain_stems[0].path
        self.assertEqual(self.call("--image", "a-first.jpeg", "--preview-60s", "--new-audio"), 0, self.output)
        self.assertNotEqual(first, self.jobs[-1].rain_stems[0].path)

    def test_manifest_accepts_filename_and_automatic_values(self):
        manifest = self.root / "manifest.json"
        manifest.write_text(json.dumps({"jobs": [
            {"id": "named", "scene_image": "z-last.jpg"},
            {"id": "automatic"},
        ]}), encoding="utf-8")
        self.assertEqual(self.call("--manifest", str(manifest), "--preview-60s"), 0, self.output)
        self.assertEqual([j.scene_image.name for j in self.jobs], ["z-last.jpg", "a-first.jpeg"])
        self.assertTrue(all(j.rain_stems for j in self.jobs))

    def test_download_failure_is_reported(self):
        self.download.side_effect = FreesoundError("download failed")
        self.assertEqual(self.call("--next", "--preview-60s"), 1)
        self.assertIn("download failed", self.output)
        self.assertEqual(self.jobs, [])

    def test_missing_image(self):
        self.assertEqual(self.call("--image", "missing.jpeg", "--preview-60s"), 1)
        self.assertIn("Image not found", self.output)
        self.download.assert_not_called()
        self.assertEqual(find_image(self.root, "A-FIRST.JPEG").name, "a-first.jpeg")


if __name__ == "__main__":
    unittest.main()
