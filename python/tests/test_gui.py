import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import degenview_mt5 as core  # noqa: E402
import degenview_mt5_gui as gui  # noqa: E402


class SettingsFileTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, "nested", "settings.json")

    def test_missing_file_is_the_defaults(self):
        self.assertEqual(gui.load(self.path), gui.DEFAULTS)

    def test_round_trip_creates_the_folder(self):
        values = dict(gui.DEFAULTS, token="dvpush_x", clock="eu", symbols="EURUSD, XAUUSD")
        gui.save(self.path, values)
        self.assertEqual(gui.load(self.path), values)

    def test_a_file_edited_in_notepad_has_a_bom(self):
        os.makedirs(os.path.dirname(self.path))
        with open(self.path, "w", encoding="utf-8-sig") as handle:
            json.dump({"token": "dvpush_x"}, handle)
        self.assertEqual(gui.load(self.path)["token"], "dvpush_x")

    def test_damaged_file_is_the_defaults(self):
        os.makedirs(os.path.dirname(self.path))
        with open(self.path, "w") as handle:
            handle.write("{not json")
        self.assertEqual(gui.load(self.path), gui.DEFAULTS)

    def test_unknown_and_non_text_values_are_ignored(self):
        os.makedirs(os.path.dirname(self.path))
        with open(self.path, "w") as handle:
            json.dump({"token": 5, "clock": "utc", "extra": "x"}, handle)
        loaded = gui.load(self.path)
        self.assertEqual(loaded["token"], "")
        self.assertEqual(loaded["clock"], "utc")
        self.assertNotIn("extra", loaded)


class LogFileTests(unittest.TestCase):
    def test_lines_append_and_a_big_file_starts_over(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "deeper", "bridge.log")
            gui.append_log(path, "one")
            gui.append_log(path, "two")
            self.assertEqual([l.split("  ", 1)[1] for l in open(path).read().splitlines()], ["one", "two"])
            gui.append_log(path, "three", limit=5)
            self.assertEqual(len(open(path).read().splitlines()), 1)


class ConversionTests(unittest.TestCase):
    def test_symbols_split_on_commas_spaces_and_semicolons(self):
        self.assertEqual(gui.symbol_list("EURUSD, XAUUSD;GBPUSD  US30"),
                         ["EURUSD", "XAUUSD", "GBPUSD", "US30"])
        self.assertEqual(gui.symbol_list("  "), [])

    def test_settings_from_the_window(self):
        built = gui.to_settings(dict(gui.DEFAULTS, token=" dvpush_x ", symbols="EURUSD", url=" "))
        self.assertEqual(built.token, "dvpush_x")
        self.assertEqual(built.symbols, ["EURUSD"])
        self.assertEqual(built.url, core.DEFAULT_URL)
        self.assertEqual(built.server_time, "auto")
        self.assertEqual(built.prefix, "MT5_")

    def test_every_history_choice_reaches_the_bridge(self):
        limits = [gui.to_settings(dict(gui.DEFAULTS, history=bars)).history_bars for _, bars in gui.HISTORY]
        self.assertEqual(limits, [None, 1_000_000, 500_000, 100_000, 50_000])
        # A value the list does not have (a file edited by hand) is the default: all of it.
        self.assertIsNone(gui.to_settings(dict(gui.DEFAULTS, history="abc")).history_bars)

    def test_every_clock_is_a_rule_the_core_knows(self):
        for _, rule in gui.CLOCKS:
            self.assertTrue(rule == "auto" or core.TimeRule.parse(rule))


class WorkerTests(unittest.TestCase):
    @staticmethod
    def last(worker):
        items = []
        while not worker.lines.empty():
            items.append(worker.lines.get_nowait())
        return items[-1]

    def test_a_problem_ends_the_run_in_words(self):
        with mock.patch.object(core, "Mt5Terminal", side_effect=core.BridgeError("Start MetaTrader first.")):
            worker = gui.Worker(gui.to_settings(dict(gui.DEFAULTS, token="dvpush_x")))
            worker.run()
        self.assertEqual(self.last(worker), ("done", "Start MetaTrader first."))

    def test_a_bug_is_reported_not_swallowed(self):
        with mock.patch.object(core, "Mt5Terminal", side_effect=RuntimeError("boom")):
            worker = gui.Worker(gui.to_settings(dict(gui.DEFAULTS, token="dvpush_x")))
            worker.run()
        kind, message = self.last(worker)
        self.assertEqual(kind, "done")
        self.assertIn("boom", message)


if __name__ == "__main__":
    unittest.main()
