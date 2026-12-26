import base64
import tempfile
import unittest

from ambient_studio.freesound import CC0, _choice_from_result
from ambient_studio.gemini_images import GeminiError, extract_image_bytes
from ambient_studio.youtube_upload import YouTubeError, _upload_chunks
from ambient_studio.pipeline import (
    _file_scene_label,
    _load_automation,
    _scene_label,
    list_local_scenes,
)
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class GeminiParseTests(unittest.TestCase):
    def test_extracts_camel_case_image(self) -> None:
        payload = base64.b64encode(b"png-bytes").decode("ascii")
        body = {
            "candidates": [
                {"content": {"parts": [{"inlineData": {"mimeType": "image/png", "data": payload}}]}}
            ]
        }
        self.assertEqual(extract_image_bytes(body), b"png-bytes")

    def test_missing_image_raises(self) -> None:
        with self.assertRaises(GeminiError):
            extract_image_bytes({"candidates": [{"finishReason": "STOP", "content": {"parts": []}}]})


class FreesoundFilterTests(unittest.TestCase):
    def test_keeps_cc0_preview(self) -> None:
        choice = _choice_from_result(
            {
                "id": 12,
                "name": "Soft rain",
                "username": "fieldrecordist",
                "license": CC0,
                "duration": 40,
                "url": "https://freesound.org/s/12/",
                "previews": {"preview-hq-mp3": "https://cdn.example/rain.mp3"},
            }
        )
        self.assertIsNotNone(choice)
        self.assertEqual(choice.sound_id, 12)

    def test_keeps_cc0_deed_url(self) -> None:
        choice = _choice_from_result(
            {
                "id": 14,
                "name": "Window rain",
                "username": "fieldrecordist",
                "license": "http://creativecommons.org/publicdomain/zero/1.0/",
                "duration": 40,
                "url": "https://freesound.org/s/14/",
                "previews": {"preview-hq-mp3": "https://cdn.example/rain.mp3"},
            }
        )
        self.assertIsNotNone(choice)
        self.assertEqual(choice.license, CC0)

    def test_rejects_other_licenses(self) -> None:
        choice = _choice_from_result(
            {
                "id": 13,
                "name": "Rain",
                "username": "someone",
                "license": "Attribution",
                "duration": 40,
                "previews": {"preview-hq-mp3": "https://cdn.example/rain.mp3"},
            }
        )
        self.assertIsNone(choice)

    def test_rejects_attribution_deed_url(self) -> None:
        choice = _choice_from_result(
            {
                "id": 15,
                "name": "Rain",
                "username": "someone",
                "license": "https://creativecommons.org/licenses/by/4.0/",
                "duration": 40,
                "previews": {"preview-hq-mp3": "https://cdn.example/rain.mp3"},
            }
        )
        self.assertIsNone(choice)


class UploadRetryTests(unittest.TestCase):
    def test_retries_a_dropped_connection(self) -> None:
        request = _FlakyUpload()
        waits: list[float] = []
        response = _upload_chunks(request, attempts=3, sleeper=waits.append)
        self.assertEqual(response["id"], "abc123")
        self.assertEqual(request.calls, 2)
        self.assertEqual(waits, [2])

    def test_gives_up_after_repeated_drops(self) -> None:
        request = _FlakyUpload(failures=5)
        with self.assertRaises(YouTubeError):
            _upload_chunks(request, attempts=2, sleeper=lambda _wait: None)


class _FlakyUpload:
    def __init__(self, failures: int = 1) -> None:
        self.failures = failures
        self.calls = 0

    def next_chunk(self, num_retries: int = 0) -> tuple[None, dict | None]:
        self.calls += 1
        if self.calls <= self.failures:
            raise ConnectionResetError(10054, "An existing connection was forcibly closed by the remote host")
        return None, {"id": "abc123"}


class AutomationConfigTests(unittest.TestCase):
    def test_automation_file_loads(self) -> None:
        settings = _load_automation(ROOT / "automation.yaml")
        self.assertEqual(settings["privacy"], "private")
        self.assertGreaterEqual(len(settings["gemini"]["prompts"]), 1)
        self.assertEqual(settings["freesound"]["license"], CC0)

    def test_scene_label_is_short(self) -> None:
        label = _scene_label("Cozy rainy night viewed from inside a warm room, with a lamp")
        self.assertLessEqual(len(label), 48)

    def test_saved_scenes_are_sorted_and_skip_the_starter(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            folder = Path(raw)
            (folder / "cozy-window.png").write_bytes(b"starter")
            (folder / "b-cabin.JPG").write_bytes(b"jpg")
            (folder / "a-window.webp").write_bytes(b"webp")
            (folder / "notes.txt").write_text("skip", encoding="utf-8")
            (folder / "rain.gif").write_bytes(b"gif")
            names = [path.name for path in list_local_scenes(folder)]
        self.assertEqual(names, ["a-window.webp", "b-cabin.JPG"])

    def test_filename_becomes_the_scene_label(self) -> None:
        self.assertEqual(_file_scene_label(Path("rainy-attic_window.jpg")), "rainy attic window")


if __name__ == "__main__":
    unittest.main()
