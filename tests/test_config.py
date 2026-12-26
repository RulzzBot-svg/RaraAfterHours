import unittest
from pathlib import Path

from ambient_studio.config import ConfigError, fit_fades, load_config, parse_duration
from ambient_studio.render import visual_loop_seconds


ROOT = Path(__file__).resolve().parents[1]


class DurationTests(unittest.TestCase):
    def test_named_units(self) -> None:
        self.assertEqual(parse_duration("3h"), 10800)
        self.assertEqual(parse_duration("15s"), 15)
        self.assertEqual(parse_duration("1h 30m"), 5400)
        self.assertEqual(parse_duration("90m"), 5400)

    def test_clock_and_seconds(self) -> None:
        self.assertEqual(parse_duration("1:30:00"), 5400)
        self.assertEqual(parse_duration(45), 45)

    def test_rejects_empty(self) -> None:
        with self.assertRaises(ConfigError):
            parse_duration("soon")


class FadeTests(unittest.TestCase):
    def test_preview_fades_fit(self) -> None:
        fade_in, fade_out = fit_fades(15, 6, 12)
        self.assertLessEqual(fade_in + fade_out, 14.8)
        self.assertGreater(fade_in, 0)
        self.assertGreater(fade_out, 0)

    def test_long_fades_unchanged(self) -> None:
        self.assertEqual(fit_fades(10800, 6, 12), (6, 12))


class ConfigFileTests(unittest.TestCase):
    def test_sample_config_loads(self) -> None:
        config = load_config(ROOT / "config.yaml")
        self.assertEqual(config.duration, 10800)
        self.assertEqual(config.video.width, 1920)
        self.assertEqual(config.video.height, 1080)
        self.assertTrue(config.video.scene.name.endswith(".png"))
        self.assertGreaterEqual(len(config.audio.layers), 2)
        names = [layer.name for layer in config.audio.layers]
        self.assertIn("rain", names)
        self.assertEqual(visual_loop_seconds(config, None), 144.0)


if __name__ == "__main__":
    unittest.main()
