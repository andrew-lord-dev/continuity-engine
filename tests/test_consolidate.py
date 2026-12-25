"""Tests for the consolidation engine. Standard library only.

Run from the repository root:  python -m unittest discover tests
"""

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ENGINE = os.environ.get("ENGINE_DIR") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "engine")
sys.path.insert(0, ENGINE)
import consolidate  # noqa: E402

LIMITS = {"thoughts": 2, "beads": 2, "digests": 2, "ambient": 2}


def bead(n):
    return {"date": "2026-01-01", "title": f"bead {n}", "essence": f"moment {n}", "tag": "test"}


class EngineTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = folder.name
        for name in LIMITS:
            self.put(f"surface_{name}.json", [])
            self.put(f"deep_{name}.json", [])
        self.put("surface_beads.json", [bead(n) for n in (5, 4, 3, 2)])
        self.put("deep_beads.json", [bead(1)])
        self.put("continuity_spine.json", {"day_number": 7})

    def put(self, filename, data):
        with open(os.path.join(self.dir, filename), "w", encoding="utf-8") as f:
            f.write(data if isinstance(data, str) else json.dumps(data))

    def get(self, filename):
        with open(os.path.join(self.dir, filename), encoding="utf-8") as f:
            return json.load(f)

    def everything(self):
        found = {}
        for root, _, files in os.walk(self.dir):
            for filename in files:
                path = os.path.join(root, filename)
                with open(path, "rb") as f:
                    found[os.path.relpath(path, self.dir)] = f.read()
        return found

    def engine(self, dry_run=False):
        config = consolidate.load_config()
        config.update(memory_dir=self.dir, log_dir=os.path.join(self.dir, "logs"),
                      thresholds=dict(LIMITS))
        engine_class = next(c for c in vars(consolidate).values()
                            if isinstance(c, type) and hasattr(c, "run"))
        return engine_class(config, dry_run)

    def titles(self, filename):
        return [entry["title"] for entry in self.get(filename)]

    def assert_stops_before_any_write(self):
        before = self.everything()
        with self.assertRaises(Exception):
            self.engine().run()
        after = self.everything()
        self.assertEqual({name: after.get(name) for name in before}, before)

    def test_overflow_moves_and_order_is_kept(self):
        self.engine().run()
        self.assertEqual(self.titles("surface_beads.json"), ["bead 5", "bead 4"])
        self.assertEqual(self.titles("deep_beads.json"), ["bead 3", "bead 2", "bead 1"])

    def test_day_advances_by_one_session(self):
        self.engine().run()
        self.assertEqual(self.get("continuity_spine.json")["day_number"], 8)

    def test_dry_run_writes_nothing(self):
        before = self.everything()
        self.engine(dry_run=True).run()
        self.assertEqual(self.everything(), before)

    def test_damaged_file_stops_the_run_before_any_write(self):
        self.put("deep_digests.json", "[{ this is not json")
        self.assert_stops_before_any_write()

    def test_wrong_shape_stops_the_run_before_any_write(self):
        self.put("deep_ambient.json", {})
        self.assert_stops_before_any_write()

    def test_an_interrupted_run_loses_no_entry(self):
        real_save = consolidate.save_json
        wanted = {f"bead {n}" for n in range(1, 6)}
        for stop_at in range(1, 20):
            with self.subTest(stop_at=stop_at):
                self.put("surface_beads.json", [bead(n) for n in (5, 4, 3, 2)])
                self.put("deep_beads.json", [bead(1)])
                calls = []

                def failing_save(path, data):
                    calls.append(path)
                    if len(calls) == stop_at:
                        raise OSError("power cut")
                    real_save(path, data)

                with mock.patch.object(consolidate, "save_json", failing_save):
                    try:
                        self.engine().run()
                    except OSError:
                        pass
                kept = set(self.titles("surface_beads.json") + self.titles("deep_beads.json"))
                self.assertEqual(kept, wanted)

    def test_originals_are_backed_up_first(self):
        before = self.everything()
        self.engine().run()
        copies = {os.path.basename(name): data for name, data in self.everything().items()
                  if name.startswith("backups")}
        self.assertEqual(copies, before)

    def test_two_digests_with_one_title_are_both_kept(self):
        self.put("surface_digests.json", [
            {"day": 7, "date": "2026-01-01", "title": "Day 7", "body": "evening"},
            {"day": 7, "date": "2026-01-01", "title": "Day 7", "body": "morning"}])
        self.engine().run()
        self.assertEqual([d["body"] for d in self.get("surface_digests.json")],
                         ["evening", "morning"])

    def test_two_accounts_of_one_event_are_both_kept(self):
        self.put("surface_beads.json", [dict(bead(1), essence="seen from the desk"),
                                        dict(bead(1), essence="seen from the lamp")])
        self.put("deep_beads.json", [])
        self.engine().run()
        self.assertEqual(len(self.get("surface_beads.json")), 2)


if __name__ == "__main__":
    unittest.main()
