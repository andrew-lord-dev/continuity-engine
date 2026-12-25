"""Tests for the salience gate and the dream pass. No model, screen or key needed."""

import json
import os
import random
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "engine"))
import dream  # noqa: E402
import salience_gate as gate  # noqa: E402
from consolidate import ConsolidationError, load_config  # noqa: E402

DAY = "2026-01-08"
DREAM = """The greenhouse was underwater and nobody minded.

MOTIF: Patient Tap -- water that waits to be asked
PLACE: The Drowned Greenhouse -- green light, slow leaves
TITLE: Low Tide Indoors"""


class StoreTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = folder.name
        self.config = load_config()
        self.config.update(memory_dir=self.dir, log_dir=os.path.join(self.dir, "logs"))
        self.put("surface_ambient.json", [
            {"time": f"{DAY} 07:42", "diff_pct": 12.4, "observation": "Door opened early."},
            {"time": f"{DAY} 07:50", "diff_pct": 9.0, "observation": gate.PRIVATE},
            {"time": "2026-01-02 09:00", "diff_pct": 9.0, "observation": "Another day entirely."}])
        self.put("surface_beads.json", [{"date": DAY, "title": "The Greenhouse Question",
                                         "essence": "x", "tag": "milestone"}])
        self.put("surface_thoughts.json", [{"thought": "Check Bach.", "context": "Day 6"}])
        self.put("motifs.json", [{"title": "Warm Glass", "essence": "holding heat for others"}])
        self.put("dreams.json", [])
        self.put("continuity_spine.json", {"agent_name": "Iris", "day_number": 6})

    def path(self, name):
        return os.path.join(self.dir, name)

    def put(self, name, data):
        with open(self.path(name), "w", encoding="utf-8") as f:
            f.write(data if isinstance(data, str) else json.dumps(data))

    def get(self, name):
        with open(self.path(name), encoding="utf-8") as f:
            return json.load(f)


class GateTest(StoreTest):
    def test_scores_are_read_as_written(self):
        for text, expected in (("SALIENCE: 4", 4), ("SALIENCE: 4/10", 4), ("**SALIENCE:** 7 (0-10)", 7),
                               ("SALIENCE: 10", 10), ("salience: 99", 10), ("no score at all", 0)):
            with self.subTest(text=text):
                self.assertEqual(gate.parse_reply("A desk.\n" + text)[1], expected)

    def test_private_screens_are_blanked_whatever_else_was_said(self):
        self.assertEqual(gate.parse_reply("PRIVATE SCREEN, balance is 500\nSALIENCE: 9"), (gate.PRIVATE, 0))

    def test_only_looks_that_matter_are_remembered(self):
        eyes = gate.Gate(self.config, "Iris")
        eyes.handle("Same page as before.\nSALIENCE: 2", 3.0)
        eyes.handle("A new page.\nSALIENCE: 6", 40.0)
        self.assertEqual([e["observation"] for e in self.get("surface_ambient.json")][:2],
                         ["A new page.", "Door opened early."])
        with open(eyes.log, encoding="utf-8") as f:
            self.assertEqual(len(f.readlines()), 2)

    def test_a_damaged_file_is_left_alone_and_the_look_waits(self):
        eyes, good = gate.Gate(self.config, "Iris"), self.get("surface_ambient.json")
        self.put("surface_ambient.json", "[{ broken")
        eyes.handle("First.\nSALIENCE: 5", 40.0)
        with open(self.path("surface_ambient.json"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "[{ broken")
        self.put("surface_ambient.json", good)
        eyes.handle("Second.\nSALIENCE: 5", 40.0)
        self.assertEqual([e["observation"] for e in self.get("surface_ambient.json")][:3],
                         ["Second.", "First.", "Door opened early."])
        self.assertFalse(os.path.exists(eyes.waiting))

    def test_notices_are_capped_per_hour(self):
        eyes = gate.Gate(self.config, "Iris")
        entry = {"time": "now", "salience": 9, "observation": "Smoke."}
        self.assertEqual([eyes.notify(entry, now=t) for t in (0, 10, 20, 3700)], [True, True, False, True])

    def test_the_wait_grows_when_nothing_happens(self):
        self.assertEqual([gate.next_interval(n, 20, 120) for n in (0, 2, 3, 6, 9, 30)],
                         [20, 20, 40, 80, 120, 120])


class DreamTest(StoreTest):
    def test_the_prompt_uses_this_day_and_nothing_private(self):
        store = dream.read_store(self.config)
        prompt = dream.build_prompt(store, DAY, dream.gather(store, DAY, random.Random(1)))
        self.assertIn("Door opened early.", prompt)
        self.assertIn("Warm Glass", prompt)
        self.assertNotIn("Another day entirely.", prompt)
        self.assertNotIn("private screen", prompt)

    def test_a_dream_is_filed_as_a_dream(self):
        title, _ = dream.dream(self.config, DAY, ask=lambda *_: DREAM)
        self.assertEqual(title, "Low Tide Indoors")
        self.assertEqual(self.get("dreams.json")[0]["dream"], DREAM)
        self.assertIn("not a lived event", self.get("surface_thoughts.json")[0]["context"])
        self.assertEqual([m["title"] for m in self.get("motifs.json")],
                         ["Patient Tap", "The Drowned Greenhouse", "Warm Glass"])
        self.assertEqual(self.get("motifs.json")[1]["kind"], "place")
        self.assertEqual(self.get("continuity_spine.json")["last_dream"]["line"],
                         "The greenhouse was underwater and nobody minded.")
        self.assertEqual(len(self.get("surface_beads.json")), 1)

    def test_a_plain_dream_needs_no_labels(self):
        title, _ = dream.dream(self.config, DAY, ask=lambda *_: "Only rain.")
        self.assertEqual(title, f"Dream of {DAY}")
        self.assertEqual(len(self.get("motifs.json")), 1)

    def test_one_dream_per_day(self):
        dream.dream(self.config, DAY, ask=lambda *_: DREAM)
        with self.assertRaises(ConsolidationError):
            dream.dream(self.config, DAY, ask=lambda *_: DREAM)
        self.assertEqual(len(self.get("dreams.json")), 1)

    def test_a_damaged_file_stops_the_dream_before_the_model_is_asked(self):
        self.put("motifs.json", "[{ broken")
        with self.assertRaises(ConsolidationError):
            dream.dream(self.config, DAY, ask=lambda *_: self.fail("the model was asked"))

    def test_a_dream_that_cannot_be_filed_is_kept(self):
        def ask(*_):
            self.put("dreams.json", "[{ broken")
            return DREAM
        with self.assertRaises(ConsolidationError):
            dream.dream(self.config, DAY, ask=ask)
        aside = [n for n in os.listdir(self.path("logs")) if n.startswith("dream_set_aside")]
        with open(os.path.join(self.path("logs"), aside[0]), encoding="utf-8") as f:
            self.assertEqual(f.read(), DREAM)


if __name__ == "__main__":
    unittest.main()
