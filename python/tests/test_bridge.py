"""Tests for the bridge, against a stand-in for DegenView's push API and a scripted terminal.

    python -m unittest discover -s python/tests -v
"""

import calendar
import json
import os
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import degenview_mt5 as bridge  # noqa: E402

TOKEN = "dvpush_test"


def utc(year, month, day, hour=0, minute=0):
    return calendar.timegm((year, month, day, hour, minute, 0))


class PushServer(ThreadingHTTPServer):
    """The parts of the push API the bridge uses, with its rules for the same errors."""

    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.symbols = {}
        self.observations = {}
        self.requests = []
        self.refuse = False
        self.rate_limited = 0
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server_address[1]}"

    def posted(self, code):
        return self.observations.get(code, {})


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, status, body, headers=()):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(raw)

    def error(self, status, code, message="", **extra):
        self.reply(status, {"error": {"code": code, "message": message}}, **extra)

    def handle_any(self):
        server = self.server
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length)) if length else None
        if server.refuse:
            self.connection.close()
            return
        server.requests.append((self.command, self.path, body))
        if self.headers.get("Authorization") != f"Bearer {TOKEN}":
            return self.error(401, "unauthorized")
        if server.rate_limited:
            server.rate_limited -= 1
            return self.reply(429, {"error": {"code": "rate_limited", "message": ""}},
                              headers=[("Retry-After", "1")])
        parts = self.path.strip("/").split("/")
        if self.command == "PUT" and parts[:2] == ["v1", "symbols"] and len(parts) == 3:
            held = server.symbols.get(parts[2])
            if held and body.get("resolution") not in (None, held.get("resolution")):
                return self.error(409, "symbol_fixed", "the candle length of a series cannot change")
            server.symbols[parts[2]] = {**(held or {}), **body}
            # As DegenView answers: 201 for a series it did not have.
            return self.reply(200 if held else 201, {"symbol": f"CUSTOM:{parts[2]}"})
        if self.command == "GET" and parts[:2] == ["v1", "symbols"] and parts[-1] == "availability":
            code = parts[2]
            if code not in server.symbols:
                return self.error(404, "unknown_symbol")
            held = server.posted(code)
            if not held:
                return self.reply(200, {"symbol": f"CUSTOM:{code}", "count": 0})
            return self.reply(200, {"symbol": f"CUSTOM:{code}", "count": len(held),
                                    "first": min(held), "last": max(held)})
        if self.command == "POST" and parts == ["v1", "observations"]:
            code = body["symbol"]
            if code not in server.symbols:
                return self.error(404, "unknown_symbol")
            if len(body["observations"]) > 10_000:
                return self.error(413, "too_many_observations")
            held = server.observations.setdefault(code, {})
            for observation in body["observations"]:
                if observation["time"] < 100_000_000_000:
                    return self.error(400, "invalid_observation", "not milliseconds")
                held[observation["time"]] = observation
            return self.reply(200, {"symbol": f"CUSTOM:{code}", "accepted": len(body["observations"])})
        return self.error(404, "not_found")

    do_GET = do_PUT = do_POST = handle_any


class FakeTerminal(bridge.Terminal):
    def __init__(self, bars=None, ticks=None):
        self.bars = bars or {}
        self.ticks = ticks or {}
        self.infos = {
            name: bridge.SymbolInfo(name, f"{name} description", "Forex\\Majors", 5, 0.00001, "USD")
            for name in self.bars
        }

    def market_watch(self):
        return list(self.bars)

    def symbol(self, name):
        return self.infos.get(name)

    def last_tick_time(self, name):
        return self.ticks.get(name)

    def newest(self, name, timeframe, count):
        return self.bars[name][-count:]

    def before(self, name, timeframe, server_s, count):
        return [bar for bar in self.bars[name] if server_s is None or bar.time < server_s][-count:]

    def since(self, name, timeframe, from_server_s):
        return [bar for bar in self.bars[name] if bar.time >= from_server_s]


def minute_bars(first_server_s, count, base=1.1):
    return [
        bridge.Bar(first_server_s + 60 * i, base + i * 1e-4, base + i * 1e-4 + 5e-5,
                   base + i * 1e-4 - 5e-5, base + i * 1e-4 + 1e-5, 10 + i, 0)
        for i in range(count)
    ]


def info(name, path, description=None):
    return bridge.SymbolInfo(name, description or f"{name} desc", path, 5, 0.00001, "USD")


class CategoryTests(unittest.TestCase):
    def test_the_top_of_the_path_names_the_group(self):
        self.assertEqual(bridge.category_of(info("EURUSD", "Forex\\Majors")), "Forex")
        self.assertEqual(bridge.category_of(info("BTCUSD", "Crypto\\BTC")), "Crypto")
        self.assertEqual(bridge.category_of(info("AAPL", "Stocks/NASDAQ/US")), "Stocks")

    def test_aliases_fold_into_one_category(self):
        self.assertEqual(bridge.category_of(info("XAUUSD", "Metals")), "Commodities")
        self.assertEqual(bridge.category_of(info("USOIL", "Energy")), "Commodities")
        self.assertEqual(bridge.category_of(info("BTCUSD", "Cryptocurrency")), "Crypto")
        self.assertEqual(bridge.category_of(info("SP500", "Index")), "Indices")

    def test_an_unknown_group_keeps_its_name_and_no_path_is_other(self):
        self.assertEqual(bridge.category_of(info("ODD", "Options")), "Options")
        self.assertEqual(bridge.category_of(info("X", "")), "Other")

    def test_groups_are_ordered_with_known_first_and_sorted_within(self):
        groups = bridge.group_symbols([
            info("ZECUSD", "Crypto"), info("BTCUSD", "Crypto"), info("EURUSD", "Forex\\Majors"),
            info("XAUUSD", "Metals"), info("AAA", "Options"), info("B", "binary"),
        ])
        self.assertEqual(list(groups), ["Forex", "Commodities", "Crypto", "binary", "Options"])
        self.assertEqual([s.name for s in groups["Crypto"]], ["BTCUSD", "ZECUSD"])

    def test_list_symbols_opens_and_closes_a_terminal(self):
        infos = [info("EURUSD", "Forex\\Majors")]
        calls = {"closed": False}

        class Stub(bridge.Mt5Terminal):
            def __init__(self, path=None):
                self.mt5 = None

            def close(self):
                calls["closed"] = True

            def all_symbols(self):
                return infos

        with mock.patch.object(bridge, "Mt5Terminal", Stub):
            self.assertEqual(bridge.list_symbols(None), infos)
        self.assertTrue(calls["closed"])

    def test_a_name_with_spaces_is_one_name_when_the_terminal_has_it(self):
        known = ["EURUSD", "GBPUSD", "US 30"]
        self.assertEqual(bridge.expand_names(["US 30", "EURUSD GBPUSD", " XAUUSD "], known),
                         ["US 30", "EURUSD", "GBPUSD", "XAUUSD"])


class TimeRuleTests(unittest.TestCase):
    def convert(self, spec, *server):
        return bridge.TimeRule.parse(spec).to_utc(utc(*server))

    def test_ny_close_follows_us_daylight_saving(self):
        self.assertEqual(self.convert("ny-close", 2026, 1, 15, 12), utc(2026, 1, 15, 10))
        self.assertEqual(self.convert("ny-close", 2026, 7, 15, 12), utc(2026, 7, 15, 9))

    def test_the_weeks_between_the_us_and_european_changes_differ(self):
        # The US changed on 2026-03-08, Europe on 2026-03-29.
        self.assertEqual(self.convert("ny-close", 2026, 3, 15, 12), utc(2026, 3, 15, 9))
        self.assertEqual(self.convert("eu", 2026, 3, 15, 12), utc(2026, 3, 15, 10))
        # Europe changed back on 2026-10-25, the US on 2026-11-01.
        self.assertEqual(self.convert("ny-close", 2026, 10, 28, 12), utc(2026, 10, 28, 9))
        self.assertEqual(self.convert("eu", 2026, 10, 28, 12), utc(2026, 10, 28, 10))

    def test_other_rules(self):
        self.assertEqual(self.convert("utc", 2026, 7, 15, 12), utc(2026, 7, 15, 12))
        self.assertEqual(self.convert("+3", 2026, 1, 15, 12), utc(2026, 1, 15, 9))
        self.assertEqual(self.convert("-5", 2026, 1, 15, 12), utc(2026, 1, 15, 17))
        self.assertEqual(self.convert("+5.5", 2026, 1, 15, 12), utc(2026, 1, 15, 6, 30))
        self.assertEqual(self.convert("eu:+0", 2026, 7, 15, 12), utc(2026, 7, 15, 11))
        self.assertEqual(self.convert("us:+2", 2026, 7, 15, 12), utc(2026, 7, 15, 9))

    def test_a_round_trip_returns_the_same_moment_all_year(self):
        for spec in ("ny-close", "eu", "utc", "+3", "eu:+0", "us:+2"):
            rule = bridge.TimeRule.parse(spec)
            for day in range(0, 366, 1):
                # Noon UTC of every day: no repeated or skipped hour is involved.
                moment = utc(2026, 1, 1, 12) + day * 86400
                self.assertEqual(rule.to_utc(rule.to_server(moment)), moment, (spec, day))

    def test_a_rule_that_is_not_one_is_refused(self):
        for spec in ("", "new-york", "us:", "3h", "gmt+2"):
            with self.assertRaises(ValueError, msg=spec):
                bridge.TimeRule.parse(spec)


class NamingTests(unittest.TestCase):
    def test_codes(self):
        self.assertEqual(bridge.dv_code("EURUSD"), "EURUSD")
        self.assertEqual(bridge.dv_code("EURUSD.r"), "EURUSD_R")
        self.assertEqual(bridge.dv_code("#AAPL"), "AAPL")
        self.assertEqual(bridge.dv_code("US30.cash"), "US30_CASH")
        self.assertEqual(bridge.dv_code("XAUUSD", prefix="mt5_"), "MT5_XAUUSD")
        self.assertEqual(bridge.dv_code("XAUUSD.r", overrides={"XAUUSD.r": "gold"}), "GOLD")

    def test_a_name_that_cannot_be_a_code_is_refused(self):
        for name in ("", "...", "A" * 33, "ÄÖÜ"):
            with self.assertRaises(ValueError, msg=name):
                bridge.dv_code(name)


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.server = PushServer()
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.server_close)
        self.logs = []

    def make(self, terminal, rule="utc", **options):
        built = bridge.Bridge(terminal, bridge.Client(self.server.url, TOKEN, timeout=5),
                              bridge.TimeRule.parse(rule), log=self.logs.append, **options)
        built.add_symbols(terminal.market_watch())
        return built

    def test_the_first_run_registers_and_sends_the_history(self):
        start = utc(2026, 1, 15, 12)
        terminal = FakeTerminal({"EURUSD.r": minute_bars(start, 12_000)})
        built = self.make(terminal, "ny-close", prefix="MT5_")
        built.step()
        self.assertEqual(list(self.server.symbols), ["MT5_EURUSD_R"])
        self.assertEqual(self.server.symbols["MT5_EURUSD_R"], {
            "kind": "candles", "resolution": "1m", "name": "EURUSD.r description",
            "description": "EURUSD.r from MetaTrader 5", "class": "price", "calendar": "forex",
            "decimals": 5, "has_volume": True, "min_tick": 0.00001, "currency": "USD",
        })
        sent = self.server.posted("MT5_EURUSD_R")
        self.assertEqual(len(sent), 12_000)
        # Server time is two hours ahead of UTC in January.
        self.assertEqual(min(sent), (start - 7200) * 1000)
        first = sent[min(sent)]
        for name, value in (("open", 1.1), ("high", 1.10005), ("low", 1.09995), ("close", 1.10001),
                            ("volume", 10)):
            self.assertAlmostEqual(first[name], value, places=9, msg=name)

    def test_history_goes_in_requests_the_api_takes(self):
        terminal = FakeTerminal({"EURUSD": minute_bars(utc(2026, 1, 15), 12_000)})
        self.make(terminal).step()
        sizes = [len(body["observations"]) for method, path, body in self.server.requests
                 if path == "/v1/observations"]
        self.assertEqual(sizes, [5000, 5000, 2000])

    def test_history_is_as_long_as_asked(self):
        terminal = FakeTerminal({"EURUSD": minute_bars(utc(2026, 1, 15), 1000)})
        self.make(terminal, history_bars=300).step()
        self.assertEqual(len(self.server.posted("EURUSD")), 300)

    def test_a_restart_sends_only_what_is_missing(self):
        start = utc(2026, 1, 15)
        terminal = FakeTerminal({"EURUSD": minute_bars(start, 100)})
        self.make(terminal).step()
        self.server.requests.clear()
        terminal.bars["EURUSD"] = minute_bars(start, 130)
        self.make(terminal).step()
        sent = [body for method, path, body in self.server.requests if path == "/v1/observations"]
        # The three bars behind the newest DegenView held, that one, and the thirty new ones.
        self.assertEqual(sum(len(body["observations"]) for body in sent), 34)
        self.assertEqual(len(self.server.posted("EURUSD")), 130)

    def test_all_the_history_is_sent_a_page_at_a_time_newest_first(self):
        first = utc(2026, 1, 15, 10)
        terminal = FakeTerminal({"EURUSD": minute_bars(first, 500)})
        with mock.patch.object(bridge, "HISTORY_PAGE", 200), mock.patch.object(bridge, "BATCH", 150):
            self.make(terminal).step()
        sent = [body["observations"] for method, _, body in self.server.requests if method == "POST"]
        self.assertEqual(len(self.server.posted("EURUSD")), 500)
        # Each request is older than the one before, so what is held never has a hole in it.
        for newer, older in zip(sent, sent[1:]):
            self.assertEqual(older[-1]["time"] + 60_000, newer[0]["time"])

    def test_history_the_terminal_has_since_gained_is_sent_on_the_next_run(self):
        first = utc(2026, 1, 15, 10)
        everything = minute_bars(first, 500)
        terminal = FakeTerminal({"EURUSD": everything[400:]})
        self.make(terminal).step()
        terminal.bars["EURUSD"] = everything + minute_bars(first + 60 * 500, 2)
        self.server.requests.clear()
        self.make(terminal).step()
        held = self.server.posted("EURUSD")
        self.assertEqual((len(held), min(held)), (502, first * 1000))
        sent = sum(len(body["observations"]) for method, _, body in self.server.requests
                   if method == "POST")
        # The 400 older ones, the two new ones and the few held bars sent again.
        self.assertLess(sent, 410)

    def test_the_forming_bar_is_corrected_and_a_new_one_added(self):
        start = utc(2026, 1, 15)
        terminal = FakeTerminal({"EURUSD": minute_bars(start, 10)})
        built = self.make(terminal)
        built.step()
        built.step()
        self.server.requests.clear()
        # Nothing changed: nothing is sent.
        built.step()
        self.assertEqual([r for r in self.server.requests if r[1] == "/v1/observations"], [])
        # The newest bar moves.
        last = terminal.bars["EURUSD"][-1]
        terminal.bars["EURUSD"][-1] = bridge.Bar(last.time, last.open, last.high + 1e-3, last.low,
                                                 last.close + 5e-4, last.tick_volume + 7, 0)
        built.step()
        newest = self.server.posted("EURUSD")[last.time * 1000]
        self.assertEqual(newest["high"], last.high + 1e-3)
        self.assertEqual(len(self.server.posted("EURUSD")), 10)
        # A new bar opens.
        terminal.bars["EURUSD"] += minute_bars(start + 600, 2)
        built.step()
        self.assertEqual(len(self.server.posted("EURUSD")), 12)

    def test_real_volume_is_sent_when_asked_for(self):
        bars = [bridge.Bar(utc(2026, 1, 15), 1, 2, 0.5, 1.5, 10, 3)]
        self.make(FakeTerminal({"EURUSD": bars}), volume="real").step()
        self.assertEqual(self.server.posted("EURUSD")[utc(2026, 1, 15) * 1000]["volume"], 3)

    def test_unknown_and_clashing_symbols_are_skipped_and_said(self):
        terminal = FakeTerminal({"EURUSD": minute_bars(utc(2026, 1, 15), 2),
                                 "EURUSD.r": minute_bars(utc(2026, 1, 15), 2)})
        built = bridge.Bridge(terminal, bridge.Client(self.server.url, TOKEN),
                              bridge.TimeRule.parse("utc"), log=self.logs.append,
                              overrides={"EURUSD.r": "EURUSD"})
        built.add_symbols(["EURUSD", "EURUSD.r", "NOPE"])
        self.assertEqual([s.broker_name for s in built.series], ["EURUSD"])
        self.assertTrue(any("NOPE" in line for line in self.logs))
        self.assertTrue(any("already EURUSD" in line for line in self.logs))

    def test_a_closed_degenview_is_waited_for_and_then_caught_up(self):
        start = utc(2026, 1, 15)
        terminal = FakeTerminal({"EURUSD": minute_bars(start, 10)})
        built = self.make(terminal)
        self.server.refuse = True
        steps = []

        def sleep(seconds):
            steps.append(seconds)
            if len(steps) == 2:
                # DegenView opens again while the bridge waits, and more bars have formed.
                self.server.refuse = False
                terminal.bars["EURUSD"] = minute_bars(start, 25)

        built.run(interval=1, sleep=sleep, keep_going=lambda: len(steps) < 4)
        self.assertEqual(steps[:2], [1.0, 2.0])
        self.assertEqual(len(self.server.posted("EURUSD")), 25)
        self.assertTrue(any("not reachable" in line for line in self.logs))
        self.assertTrue(any("is back" in line for line in self.logs))

    def test_stopping_does_not_wait_out_a_retry(self):
        built = self.make(FakeTerminal({"EURUSD": minute_bars(utc(2026, 1, 15), 3)}))
        self.server.refuse = True
        stop_at = time.monotonic() + 0.3
        started = time.monotonic()
        built.run(interval=1, keep_going=lambda: time.monotonic() < stop_at)
        # The first retry is a second away; stopping ends the wait instead.
        self.assertLess(time.monotonic() - started, 0.8)

    def test_once_stops_when_degenview_is_closed(self):
        self.server.refuse = True
        built = self.make(FakeTerminal({"EURUSD": minute_bars(utc(2026, 1, 15), 3)}))
        with self.assertRaises(bridge.BridgeError) as stopped:
            built.run(interval=1, once=True)
        self.assertIn("not listening", str(stopped.exception))

    def test_a_wrong_token_is_an_api_error(self):
        built = bridge.Bridge(FakeTerminal({"EURUSD": minute_bars(utc(2026, 1, 15), 3)}),
                              bridge.Client(self.server.url, "wrong"), bridge.TimeRule.parse("utc"),
                              log=self.logs.append)
        built.add_symbols(["EURUSD"])
        with self.assertRaises(bridge.ApiError) as refused:
            built.step()
        self.assertEqual((refused.exception.status, refused.exception.code), (401, "unauthorized"))

    def test_a_rate_limit_is_waited_out(self):
        self.server.rate_limited = 2
        built = self.make(FakeTerminal({"EURUSD": minute_bars(utc(2026, 1, 15), 3)}))
        with mock.patch.object(bridge.time, "sleep") as slept:
            built.step()
        self.assertEqual(slept.call_count, 2)
        self.assertEqual(len(self.server.posted("EURUSD")), 3)

    def test_a_series_with_another_candle_length_is_refused(self):
        terminal = FakeTerminal({"EURUSD": minute_bars(utc(2026, 1, 15), 3)})
        self.make(terminal, timeframe="M1").step()
        with self.assertRaises(bridge.ApiError) as refused:
            self.make(terminal, timeframe="M5").step()
        self.assertEqual(refused.exception.code, "symbol_fixed")

    def test_the_clock_check_notices_a_wrong_rule(self):
        now = int(bridge.time.time())
        rule = bridge.TimeRule.parse("utc")
        terminal = FakeTerminal({"EURUSD": minute_bars(utc(2026, 1, 15), 3)},
                                ticks={"EURUSD": now + 3 * 3600})
        built = self.make(terminal, "utc")
        self.assertIn("shifted", built.check_clock())
        terminal.ticks["EURUSD"] = now + rule.offset_at_utc(now) + 20
        self.assertIsNone(built.check_clock())
        # A tick a day old is a closed market, not a clock.
        terminal.ticks["EURUSD"] = now - 20 * 3600
        self.assertIsNone(built.check_clock())


class DetectTests(unittest.TestCase):
    def fits(self, now_utc, offset_h, stale_s=0):
        now = bridge.TimeRule.parse("utc").to_utc(now_utc)
        terminal = FakeTerminal({"EURUSD": []}, {"EURUSD": now + int(offset_h * 3600) - stale_s})
        return bridge.detect_rules(terminal, ["EURUSD"], now)

    def test_winter_clock_fits_ny_close_and_eu(self):
        self.assertEqual(self.fits(utc(2026, 1, 15, 12), 2), ["ny-close", "eu"])

    def test_the_weeks_the_clocks_disagree_tell_them_apart(self):
        # 2026-03-20: Europe is still on winter time, the US already on summer time.
        self.assertEqual(self.fits(utc(2026, 3, 20, 12), 3), ["ny-close"])
        self.assertEqual(self.fits(utc(2026, 3, 20, 12), 2), ["eu"])

    def test_utc_is_found(self):
        self.assertEqual(self.fits(utc(2026, 1, 15, 12), 0), ["utc"])

    def test_a_stale_tick_is_not_a_clock(self):
        self.assertEqual(self.fits(utc(2026, 1, 17, 12), 2, stale_s=20 * 3600), [])

    def test_no_ticks_no_answer(self):
        self.assertEqual(bridge.detect_rules(FakeTerminal({"EURUSD": []}), ["EURUSD"]), [])

    def test_the_newest_tick_counts(self):
        now = utc(2026, 1, 15, 12)
        terminal = FakeTerminal({"A": [], "B": []}, {"A": now + 7200, "B": now + 7200 - 36000})
        self.assertEqual(bridge.detect_rules(terminal, ["A", "B"], now), ["ny-close", "eu"])


class StartTests(unittest.TestCase):
    def setUp(self):
        self.server = PushServer()
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.server_close)
        self.logs = []

    def settings(self, **changes):
        base = dict(url=self.server.url, token=TOKEN, server_time="utc", once=True)
        base.update(changes)
        return bridge.Settings(**base)

    def test_sends_the_market_watch_and_stops(self):
        terminal = FakeTerminal({"EURUSD": minute_bars(utc(2026, 1, 15), 10)})
        bridge.start(self.settings(), self.logs.append, terminal=terminal)
        self.assertEqual(len(self.server.posted("EURUSD")), 10)

    def test_auto_reads_the_clock_from_a_live_tick(self):
        now = int(time.time())
        offset = bridge.TimeRule.parse("ny-close").offset_at_utc(now)
        terminal = FakeTerminal({"EURUSD": minute_bars(utc(2026, 1, 15), 3)}, {"EURUSD": now + offset})
        bridge.start(self.settings(server_time="auto"), self.logs.append, terminal=terminal)
        self.assertTrue(any(line.startswith("Broker clock: ny-close") for line in self.logs))

    def test_auto_with_a_closed_market_asks_the_user(self):
        terminal = FakeTerminal({"EURUSD": minute_bars(utc(2026, 1, 15), 3)})
        with self.assertRaises(bridge.BridgeError) as stopped:
            bridge.start(self.settings(server_time="auto"), self.logs.append, terminal=terminal)
        self.assertIn("closed", str(stopped.exception))
        self.assertEqual(self.server.requests, [])

    def test_no_token_is_said_in_words(self):
        with self.assertRaises(bridge.BridgeError) as stopped:
            bridge.start(self.settings(token="  "), self.logs.append,
                         terminal=FakeTerminal({"EURUSD": []}))
        self.assertIn("push token", str(stopped.exception))

    def test_a_wrong_token_says_so(self):
        terminal = FakeTerminal({"EURUSD": minute_bars(utc(2026, 1, 15), 3)})
        with self.assertRaises(bridge.BridgeError) as stopped:
            bridge.start(self.settings(token="wrong"), self.logs.append, terminal=terminal)
        self.assertIn("refused the token", str(stopped.exception))

    def test_stop_ends_the_loop(self):
        terminal = FakeTerminal({"EURUSD": minute_bars(utc(2026, 1, 15), 3)})
        calls = []
        def keep_going():
            calls.append(1)
            return len(calls) < 4
        bridge.start(self.settings(once=False, interval=0), self.logs.append, keep_going, terminal)
        self.assertEqual(len(calls), 4)

    def test_progress_is_reported_for_a_window(self):
        terminal = FakeTerminal({"EURUSD": minute_bars(utc(2026, 1, 15), 120_000),
                                 "GBPUSD": minute_bars(utc(2026, 1, 15), 10)})
        events = []
        bridge.start(self.settings(), self.logs.append, terminal=terminal,
                     report=lambda kind, data: events.append((kind, data)))
        kinds = [kind for kind, _ in events]
        self.assertEqual(kinds[:2], ["connected", "symbols"])
        self.assertEqual(events[1][1], {"count": 2})
        history = [data for kind, data in events if kind == "history"]
        # Each symbol says when it starts, then after every page, with the bars sent so far.
        self.assertEqual([(h["symbol"], h["index"], h["total"], h["bars"]) for h in history], [
            ("EURUSD", 0, 2, 0), ("EURUSD", 0, 2, 50_000), ("EURUSD", 0, 2, 100_000),
            ("EURUSD", 0, 2, 120_000), ("GBPUSD", 1, 2, 0), ("GBPUSD", 1, 2, 10)])
        self.assertEqual(events[-1], ("live", {"symbols": 2}))

    def test_a_closed_degenview_is_reported_and_its_return_too(self):
        terminal = FakeTerminal({"EURUSD": minute_bars(utc(2026, 1, 15), 3)})
        events = []
        built = bridge.Bridge(terminal, bridge.Client(self.server.url, TOKEN, timeout=5),
                              bridge.TimeRule.parse("utc"), log=self.logs.append,
                              report=lambda kind, data: events.append(kind))
        built.add_symbols(["EURUSD"])
        self.server.refuse = True
        naps = []
        def sleep(seconds):
            naps.append(seconds)
            self.server.refuse = len(naps) < 2
        built.run(0, sleep=sleep, keep_going=lambda: len(naps) < 3)
        self.assertEqual([kind for kind in events if kind != "history"], ["unreachable", "live"])

    def test_the_max_bars_limit_is_said_only_when_it_cuts_the_history(self):
        class Limited(FakeTerminal):
            def max_bars(self):
                return 100_000
        def reported(history_bars):
            events = []
            terminal = Limited({"EURUSD": minute_bars(utc(2026, 1, 15), 3)})
            bridge.start(self.settings(history_bars=history_bars), self.logs.append,
                         terminal=terminal, report=lambda kind, data: events.append((kind, data)))
            return [data for kind, data in events if kind == "max_bars"]
        self.assertEqual(reported(None), [{"limit": 100_000}])
        self.assertEqual(reported(500_000), [{"limit": 100_000}])
        self.assertEqual(reported(50_000), [])

    def test_names_with_spaces_and_old_lists_written_with_spaces(self):
        terminal = FakeTerminal({"US 30": minute_bars(utc(2026, 1, 15), 3),
                                 "EURUSD": minute_bars(utc(2026, 1, 15), 3),
                                 "GBPUSD": minute_bars(utc(2026, 1, 15), 3)})
        bridge.start(self.settings(symbols=["US 30", "EURUSD GBPUSD"]), self.logs.append,
                     terminal=terminal)
        self.assertEqual(sorted(self.server.symbols), ["EURUSD", "GBPUSD", "US_30"])

    def test_named_symbols_win_over_the_market_watch(self):
        terminal = FakeTerminal({"EURUSD": minute_bars(utc(2026, 1, 15), 3),
                                 "GBPUSD": minute_bars(utc(2026, 1, 15), 3)})
        bridge.start(self.settings(symbols=["GBPUSD"]), self.logs.append, terminal=terminal)
        self.assertEqual(self.server.posted("EURUSD"), {})
        self.assertEqual(len(self.server.posted("GBPUSD")), 3)


if __name__ == "__main__":
    unittest.main()
