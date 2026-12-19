import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import degenview_mt5 as core  # noqa: E402
import degenview_mt5_gui as gui  # noqa: E402
import version_info  # noqa: E402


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
        limits = [gui.to_settings(dict(gui.DEFAULTS, history=bars)).history_bars for *_, bars in gui.HISTORY]
        self.assertEqual(limits, [None, 1_000_000, 500_000, 100_000, 50_000])
        # A value the list does not have (a file edited by hand) is the default: all of it.
        self.assertIsNone(gui.to_settings(dict(gui.DEFAULTS, history="abc")).history_bars)

    def test_every_clock_is_a_rule_the_core_knows(self):
        for *_, rule in gui.CLOCKS:
            self.assertTrue(rule == "auto" or core.TimeRule.parse(rule))


class StatusTests(unittest.TestCase):
    def test_a_run_from_connecting_to_live(self):
        status = gui.Status()
        self.assertEqual(status.view(has_token=False)[:2], ("idle", "Not running"))
        self.assertIn("push token", status.view(has_token=False)[2])
        status.started()
        self.assertTrue(status.running)
        self.assertEqual(status.view()[:3], ("busy", "Connecting", "Waiting for MetaTrader 5\u2026"))
        status.event("connected", {})
        status.event("symbols", {"count": 2})
        self.assertIn("symbols", status.view()[2])
        status.event("history", {"symbol": "GBPUSD", "index": 1, "total": 2, "bars": 150_000})
        self.assertEqual(status.view(), ("busy", "Sending history",
                                         "GBPUSD \u00b7 2 of 2 \u00b7 150,000 bars", 0.5))
        status.event("live", {"symbols": 2})
        tone, title, detail, fraction = status.view()
        self.assertEqual((tone, title, fraction), ("live", "Live", None))
        self.assertEqual(detail, "Sending 2 symbols to DegenView")
        status.event("updated", {"bars": 2}, now=0)
        self.assertIn("last update", status.view()[2])

    def test_one_symbol_has_no_progress_bar(self):
        status = gui.Status()
        status.started()
        status.event("history", {"symbol": "EURUSD", "index": 0, "total": 1, "bars": 1})
        self.assertEqual(status.view(), ("busy", "Sending history", "EURUSD \u00b7 1 of 1 \u00b7 1 bar", None))
        status.event("history", {"symbol": "EURUSD", "index": 0, "total": 1, "bars": 0})
        self.assertEqual(status.view()[2], "EURUSD \u00b7 1 of 1")

    def test_degenview_gone_is_waited_for(self):
        status = gui.Status()
        status.started()
        status.event("live", {"symbols": 1})
        status.event("unreachable", {"error": "refused"})
        self.assertEqual(status.view()[:2], ("waiting", "Waiting for DegenView"))
        status.event("live", {"symbols": 1})
        self.assertEqual(status.view()[0], "live")

    def test_what_the_user_must_do_becomes_a_notice(self):
        status = gui.Status()
        status.started()
        status.event("max_bars", {"limit": 100_000})
        status.event("clock_warning", {"text": "shifted"})
        self.assertIn("100,000", status.notices["max_bars"][0])
        self.assertIn("Max bars in chart", status.notices["max_bars"][1])
        self.assertEqual(status.notices["clock"][1], "shifted")
        # A new run starts without the last one's notices.
        status.started()
        self.assertEqual(status.notices, {})

    def test_the_end_of_a_run(self):
        status = gui.Status()
        status.started()
        status.finished("Start MetaTrader first.")
        self.assertFalse(status.running)
        self.assertEqual(status.view(), ("failed", "Stopped", "Start MetaTrader first.", None))
        status.started()
        status.stopping()
        # What a stopping run still reports changes nothing.
        status.event("live", {"symbols": 3})
        self.assertEqual(status.view()[:2], ("busy", "Stopping"))
        status.finished(None)
        self.assertEqual(status.view()[:2], ("idle", "Stopped"))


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

    def test_progress_reaches_the_window(self):
        terminal = mock.Mock(side_effect=core.BridgeError("x"))
        with mock.patch.object(core, "Mt5Terminal", terminal):
            worker = gui.Worker(gui.to_settings(dict(gui.DEFAULTS, token="dvpush_x")))
            worker.run()
        items = []
        while not worker.lines.empty():
            items.append(worker.lines.get_nowait())
        self.assertIn(("event", ("connecting", {})), items)

    def test_a_bug_is_reported_not_swallowed(self):
        with mock.patch.object(core, "Mt5Terminal", side_effect=RuntimeError("boom")):
            worker = gui.Worker(gui.to_settings(dict(gui.DEFAULTS, token="dvpush_x")))
            worker.run()
        kind, message = self.last(worker)
        self.assertEqual(kind, "done")
        self.assertIn("boom", message)


class VersionResourceTests(unittest.TestCase):
    def test_the_exe_carries_the_bridges_version(self):
        import ast
        text = version_info.resource("0.2.0-rc.1")
        call = ast.parse(text, mode="eval").body
        self.assertEqual(call.func.id, "VSVersionInfo")
        self.assertIn("filevers=(0, 2, 0, 0)", text)
        self.assertIn("StringStruct('ProductVersion', '0.2.0-rc.1')", text)
        self.assertIn("StringStruct('FileDescription', 'DegenView MT5 Bridge')", text)


if __name__ == "__main__":
    unittest.main()
