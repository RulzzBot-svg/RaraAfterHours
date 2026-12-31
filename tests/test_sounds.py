import os
import unittest
from unittest.mock import patch

from ambient_studio.config import ConfigError
from ambient_studio.freesound import CC0, FreesoundError, SoundChoice, search_sounds
from ambient_studio.modular.sounds import find_sound, has_rain, parse_sounds, volumes_for


def sound(sound_id, name, *, duration=90, tags=()):
    return SoundChoice(sound_id, name, "tester", CC0, duration, f"https://freesound.org/s/{sound_id}/", "x", tuple(tags))


class KeywordTests(unittest.TestCase):
    def test_accepts_quoted_and_split_keywords(self):
        self.assertEqual(parse_sounds(["Strong Rain, wind,guitar"]), ["strong rain", "wind", "guitar"])
        self.assertEqual(parse_sounds(["rain", "wind", "rain"]), ["rain", "wind"])
        self.assertEqual(parse_sounds(["strong", "rain", "wind"]), ["strong rain", "wind"])
        self.assertEqual(parse_sounds(["ocean sounds"]), ["ocean"])
        self.assertIsNone(parse_sounds(None))
        for bad in (["", ","], ["strong"], ["a,b,c,d,e,f,g"]):
            with self.assertRaises(ConfigError):
                parse_sounds(bad)

    def test_rain_and_volumes(self):
        self.assertTrue(has_rain(["wind", "strong rain"]))
        self.assertFalse(has_rain(["ocean", "rainforest", "train"]))
        self.assertEqual(volumes_for(["wind", "rain", "thunder"]), {"wind": 0.35, "rain": 0.6, "thunder": 0.22})
        self.assertEqual(volumes_for(["guitar"]), {"guitar": 0.6})

    def pick(self, keyword, results, previous=(), chosen=()):
        with patch("ambient_studio.modular.sounds.search_sounds", return_value=results) as search:
            self.search = search
            return find_sound(keyword, {}, previous=set(previous), chosen=set(chosen)).sound_id

    def test_skips_unrequested_thunder_and_unrelated_titles(self):
        results = [
            sound(1, "Rain with thunder"),
            sound(2, "Heavy rain", tags=["thunderstorm"]),
            sound(3, "Passing Train"),
            sound(4, "8-bit rain"),
            sound(5, "MidwestRain110626"),
        ]
        self.assertEqual(self.pick("rain", results), 5)
        self.assertIn("-thunder", self.search.call_args.args[0])
        self.assertEqual(self.pick("thunder", [sound(1, "Rain and distant thunder")]), 1)
        self.assertEqual(self.pick("chirping", [sound(1, "Birds chirping in the rain"), sound(2, "Birds")]), 2)
        self.assertEqual(self.pick("fireplace", [sound(1, "Music at the fireplace"), sound(2, "Fireplace")]), 2)

    def test_prefers_new_recordings_and_reports_no_match(self):
        results = [sound(1, "wind one"), sound(2, "wind two"), sound(3, "wind three")]
        self.assertEqual(self.pick("wind", results, previous=[1], chosen=[2]), 3)
        self.assertEqual(self.pick("wind", results[:1], previous=[1]), 1)
        with self.assertRaisesRegex(FreesoundError, "wind"):
            self.pick("wind", [sound(9, "window")])

    def test_search_request(self):
        with patch.dict(os.environ, {"FREESOUND_API_KEY": "k"}), patch(
            "ambient_studio.freesound._get_json", return_value={"results": []}
        ) as get:
            search_sounds("wind", min_duration=25, max_duration=600)
            self.assertIn("sort=rating_desc&page_size=15", get.call_args.args[0])
            self.assertNotIn("avg_rating", get.call_args.args[0])
            search_sounds("wind", min_duration=25, max_duration=600, sort="score", page_size=50, min_rating=3.5)
            self.assertIn("avg_rating%3A%5B3.5+TO", get.call_args.args[0])
            self.assertIn("sort=score&page_size=50", get.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
