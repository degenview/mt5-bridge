#!/usr/bin/env python3
"""Sends MetaTrader 5 candles to DegenView's push API.

The bridge reads bars from a running, logged-in MetaTrader 5 terminal (the `MetaTrader5`
package, Windows only) and writes them to a DegenView push source, where they are charted as
`CUSTOM:<NAME>` symbols. DegenView and the terminal must run on the same computer: the push
API listens on 127.0.0.1 only.

    set DEGENVIEW_TOKEN=dvpush_...
    python degenview_mt5.py --server-time ny-close --symbols EURUSD,XAUUSD

Everything here is standard library except the terminal bindings, which are imported only when
a terminal is opened, so the logic runs (and is tested) anywhere.
"""

from __future__ import annotations

import argparse
import calendar
import dataclasses
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

__version__ = "0.2.0"

DEFAULT_URL = "http://127.0.0.1:8766"
# The API takes 10,000 observations a request; this keeps a request well under its 4 MiB.
BATCH = 5000
# Bars re-sent behind the newest one DegenView holds, so a half-finished bar is completed.
OVERLAP_BARS = 3
# What a terminal that is still downloading history is given to answer, in seconds.
HISTORY_WAIT = 20.0
HISTORY_PAGE = 50_000  # bars read from the terminal at a time
OLDER_WAIT = 2.0  # given to the terminal to fetch older bars before there are taken to be none
UNLIMITED_BARS = 100_000_000  # what "Max bars in chart: Unlimited" reads as


# ---------------------------------------------------------------------------------------------
# Server time
# ---------------------------------------------------------------------------------------------


def _sunday(year: int, month: int, which: int) -> int:
    """The day of the month of the `which`-th Sunday (1-based), or the last one for -1."""
    days = [week[calendar.SUNDAY] for week in calendar.monthcalendar(year, month) if week[calendar.SUNDAY]]
    return days[-1] if which < 0 else days[which - 1]


def _utc(year: int, month: int, day: int, hour: int) -> int:
    return calendar.timegm((year, month, day, hour, 0, 0))


class TimeRule:
    """How a broker's server clock relates to UTC.

    MetaTrader 5 stamps every bar with the broker's server time as if it were UTC. Brokers differ
    in what that clock is, and nothing in the terminal says which, so it is stated by the user:

    - `utc`: server time is UTC.
    - `ny-close`: GMT+2, GMT+3 while the US is on daylight saving time (a New York close at 17:00
      is midnight). Most forex brokers.
    - `eu`: GMT+2, GMT+3 while Europe is on daylight saving time (EET/EEST).
    - `us:+N` and `eu:+N`: GMT+N, one hour more while the US or Europe is on daylight saving.
    - `+N`, `-N`: GMT+N all year; N may be fractional.
    """

    def __init__(self, spec: str, standard_hours: float, daylight: Optional[str]) -> None:
        self.spec = spec
        self.standard = int(round(standard_hours * 3600))
        self.daylight = daylight

    @classmethod
    def parse(cls, text: str) -> "TimeRule":
        spec = text.strip().lower()
        if spec == "utc":
            return cls(spec, 0, None)
        if spec == "ny-close":
            return cls(spec, 2, "us")
        if spec == "eu":
            return cls(spec, 2, "eu")
        zoned = re.fullmatch(r"(us|eu):([+-]?\d+(?:\.\d+)?)", spec)
        if zoned:
            return cls(spec, float(zoned.group(2)), zoned.group(1))
        if re.fullmatch(r"[+-]?\d+(?:\.\d+)?", spec):
            return cls(spec, float(spec), None)
        raise ValueError(
            f"unknown server time {text!r}: use utc, ny-close, eu, us:+N, eu:+N or a fixed +N"
        )

    def _in_daylight(self, utc_s: int) -> bool:
        year = dt.datetime.fromtimestamp(utc_s, dt.timezone.utc).year
        if self.daylight == "us":
            # 02:00 New York: 07:00 UTC going in, 06:00 UTC coming out.
            begin = _utc(year, 3, _sunday(year, 3, 2), 7)
            end = _utc(year, 11, _sunday(year, 11, 1), 6)
        elif self.daylight == "eu":
            begin = _utc(year, 3, _sunday(year, 3, -1), 1)
            end = _utc(year, 10, _sunday(year, 10, -1), 1)
        else:
            return False
        return begin <= utc_s < end

    def offset_at_utc(self, utc_s: int) -> int:
        """Seconds the server clock is ahead of UTC at a moment given in UTC."""
        return self.standard + (3600 if self._in_daylight(utc_s) else 0)

    def to_utc(self, server_s: int) -> int:
        """UTC seconds for a server timestamp. An hour a clock change repeats is read as the
        first, and one it skips as standard time; bars are not made then (markets are shut)."""
        for offset in sorted({self.standard, self.standard + 3600} if self.daylight else {self.standard}):
            utc_s = server_s - offset
            if self.offset_at_utc(utc_s) == offset:
                return utc_s
        return server_s - self.standard

    def to_server(self, utc_s: int) -> int:
        return utc_s + self.offset_at_utc(utc_s)


# ---------------------------------------------------------------------------------------------
# Names and timeframes
# ---------------------------------------------------------------------------------------------

CODE = re.compile(r"[A-Z0-9_]{1,32}")


def dv_code(broker_name: str, prefix: str = "", overrides: Optional[Dict[str, str]] = None) -> str:
    """The DegenView code of a broker's symbol: `EURUSD.r` is `EURUSD_R`, `#AAPL` is `AAPL`.

    Codes are letters, digits and underscores, at most 32, and are identity: charts, alerts and
    scripts keep them, so the same name always gives the same code."""
    if overrides and broker_name in overrides:
        code = overrides[broker_name]
    else:
        code = prefix + re.sub(r"[^A-Za-z0-9]+", "_", broker_name).strip("_")
    code = code.upper()
    if not CODE.fullmatch(code):
        raise ValueError(
            f"{broker_name!r} cannot be named {code!r}: a code is 1 to 32 letters, digits or _; "
            "name it with --map"
        )
    return code


# MetaTrader name -> DegenView candle length. Only lengths DegenView builds longer candles from
# matter, so M1 serves every chart; the rest are for markets whose history is only kept coarse.
TIMEFRAMES: Dict[str, str] = {
    **{f"M{n}": f"{n}m" for n in (1, 2, 3, 4, 5, 6, 10, 12, 15, 20, 30)},
    **{f"H{n}": f"{n}h" for n in (1, 2, 3, 4, 6, 8, 12)},
    "D1": "1D",
    "W1": "1W",
    "MN1": "1M",
}


# ---------------------------------------------------------------------------------------------
# The terminal
# ---------------------------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Bar:
    """One bar as the terminal gives it: the open time in server seconds."""

    time: int
    open: float
    high: float
    low: float
    close: float
    tick_volume: float
    real_volume: float


@dataclasses.dataclass(frozen=True)
class SymbolInfo:
    name: str
    description: str
    path: str
    digits: int
    tick_size: float
    currency: str


# Instrument groups for choosing symbols. A terminal's symbol path is hierarchical
# ("Forex\\Majors\\EURUSD") and its first part names the group; brokers name them
# differently, so several spellings fold into one group.
CATEGORY_ALIASES = {
    "forex": "Forex", "fx": "Forex", "currencies": "Forex",
    "metals": "Commodities", "metal": "Commodities",
    "commodities": "Commodities", "commodity": "Commodities",
    "energy": "Commodities", "oil": "Commodities",
    "crypto": "Crypto", "cryptocurrency": "Crypto", "cryptocurrencies": "Crypto",
    "stocks": "Stocks", "stock": "Stocks", "shares": "Stocks",
    "equities": "Stocks", "equity": "Stocks",
    "etf": "ETF", "etfs": "ETF",
    "indices": "Indices", "index": "Indices",
    "futures": "Futures", "future": "Futures",
    "bonds": "Bonds", "bond": "Bonds",
}
CATEGORY_ORDER = ("Forex", "Commodities", "Crypto", "Indices", "Stocks", "ETF", "Futures",
                  "Bonds", "Other")


def category_of(info: SymbolInfo) -> str:
    """The group of a symbol from its terminal path: 'Forex\\Majors' is Forex, 'Metals' is
    Commodities. A group not known here keeps its own name; no path is Other."""
    top = info.path.replace("/", "\\").split("\\")[0].strip()
    return CATEGORY_ALIASES.get(top.lower(), top or "Other")


def group_symbols(infos: Iterable[SymbolInfo]) -> Dict[str, List[SymbolInfo]]:
    """Symbols by group: the known groups in a fixed order, then the others by name, each
    group's symbols by name."""
    bucket: Dict[str, List[SymbolInfo]] = {}
    for info in infos:
        bucket.setdefault(category_of(info), []).append(info)
    known = [name for name in CATEGORY_ORDER if name in bucket]
    others = sorted((name for name in bucket if name not in CATEGORY_ORDER), key=str.lower)
    return {name: sorted(bucket[name], key=lambda i: i.name.lower()) for name in known + others}


def expand_names(names: Sequence[str], known: Iterable[str]) -> List[str]:
    """Symbol names as the user gave them. A name with spaces in it ("US 30", "Volatility 75
    Index") is one name when the terminal has it; otherwise it is a list written with spaces
    ("EURUSD GBPUSD", how older versions were told to accept them)."""
    have = set(known)
    expanded: List[str] = []
    for name in names:
        name = name.strip()
        if not name:
            continue
        if name in have or len(name.split()) == 1:
            expanded.append(name)
        else:
            expanded.extend(name.split())
    return list(dict.fromkeys(expanded))


class Terminal:
    """What the bridge needs from MetaTrader 5. [`Mt5Terminal`] is the real one."""

    def market_watch(self) -> List[str]:
        raise NotImplementedError

    def all_symbols(self) -> List[SymbolInfo]:
        """Every symbol the terminal knows, the Market Watch among them, to choose from."""
        return [info for info in (self.symbol(name) for name in self.market_watch()) if info]

    def symbol(self, name: str) -> Optional[SymbolInfo]:
        raise NotImplementedError

    def last_tick_time(self, name: str) -> Optional[int]:
        """The server time of the symbol's newest tick, if it has one."""
        raise NotImplementedError

    def newest(self, name: str, timeframe: str, count: int) -> List[Bar]:
        """The newest `count` bars, oldest first."""
        raise NotImplementedError

    def before(self, name: str, timeframe: str, server_s: Optional[int], count: int) -> List[Bar]:
        """The newest `count` bars opening before `server_s` (None: the newest of all), oldest
        first. Fewer or none where the terminal has no more."""
        raise NotImplementedError

    def max_bars(self) -> Optional[int]:
        """The most bars the terminal keeps of a chart, if it says."""
        return None

    def since(self, name: str, timeframe: str, from_server_s: int) -> List[Bar]:
        """The bars opening at or after `from_server_s`, oldest first."""
        raise NotImplementedError


class Mt5Terminal(Terminal):
    """The `MetaTrader5` package. It talks to a terminal on this computer."""

    def __init__(self, path: Optional[str] = None) -> None:
        try:
            import MetaTrader5 as mt5  # type: ignore[import-not-found]
        except ImportError as error:
            raise BridgeError(
                f"The MetaTrader5 package could not be loaded ({error}). It exists for Windows "
                "only; from a command line: pip install MetaTrader5"
            )
        self.mt5 = mt5
        # A terminal that never answers must end in an error, not hang: 30 s, not the default 60.
        if not (mt5.initialize(path, timeout=30_000) if path else mt5.initialize(timeout=30_000)):
            raise BridgeError(f"Cannot reach the MetaTrader 5 terminal: {mt5.last_error()}. "
                              "Start it, log in to an account (File > Login to Trade Account) "
                              "and try again. With several MetaTrader 5 programs installed, "
                              "name the one to use.")

    def close(self) -> None:
        self.mt5.shutdown()

    def _timeframe(self, name: str) -> int:
        return getattr(self.mt5, f"TIMEFRAME_{name}")

    def market_watch(self) -> List[str]:
        return [s.name for s in (self.mt5.symbols_get() or []) if s.visible]

    def all_symbols(self) -> List[SymbolInfo]:
        return [SymbolInfo(name=s.name, description=s.description, path=s.path, digits=s.digits,
                           tick_size=s.trade_tick_size or s.point, currency=s.currency_profit)
                for s in (self.mt5.symbols_get() or [])]

    def symbol(self, name: str) -> Optional[SymbolInfo]:
        if not self.mt5.symbol_select(name, True):
            return None
        info = self.mt5.symbol_info(name)
        if info is None:
            return None
        return SymbolInfo(
            name=info.name,
            description=info.description,
            path=info.path,
            digits=info.digits,
            tick_size=info.trade_tick_size or info.point,
            currency=info.currency_profit,
        )

    def last_tick_time(self, name: str) -> Optional[int]:
        tick = self.mt5.symbol_info_tick(name)
        return int(tick.time) if tick else None

    @staticmethod
    def _bars(rows) -> List[Bar]:
        if rows is None:
            return []
        return [
            Bar(int(r["time"]), float(r["open"]), float(r["high"]), float(r["low"]),
                float(r["close"]), float(r["tick_volume"]), float(r["real_volume"]))
            for r in rows
        ]

    def _wait_for(self, fetch: Callable[[], object], wait: float = HISTORY_WAIT) -> List[Bar]:
        """A symbol never opened has no history until the terminal has downloaded it: ask again."""
        deadline = time.monotonic() + wait
        while True:
            bars = self._bars(fetch())
            if bars or time.monotonic() >= deadline:
                return bars
            time.sleep(0.5)

    def newest(self, name: str, timeframe: str, count: int) -> List[Bar]:
        tf = self._timeframe(timeframe)
        return self._wait_for(lambda: self.mt5.copy_rates_from_pos(name, tf, 0, count))

    def before(self, name: str, timeframe: str, server_s: Optional[int], count: int) -> List[Bar]:
        if server_s is None:
            return self.newest(name, timeframe, count)
        tf = self._timeframe(timeframe)
        bars = self._wait_for(lambda: self.mt5.copy_rates_from(name, tf, server_s - 1, count),
                              OLDER_WAIT)
        return [bar for bar in bars if bar.time < server_s]

    def max_bars(self) -> Optional[int]:
        info = self.mt5.terminal_info()
        return info.maxbars if info else None

    def since(self, name: str, timeframe: str, from_server_s: int) -> List[Bar]:
        # Plain integers, never datetimes: the package converts those with the computer's time
        # zone, and the bars carry server time.
        tf = self._timeframe(timeframe)
        # Server clocks run at most 14 hours ahead of UTC: two days past now takes in every bar.
        until = int(time.time()) + 2 * 24 * 3600
        return self._wait_for(lambda: self.mt5.copy_rates_range(name, tf, from_server_s, until))


# ---------------------------------------------------------------------------------------------
# DegenView
# ---------------------------------------------------------------------------------------------


class BridgeError(Exception):
    """Something the user can fix, in words for the user. The command line prints it; the window
    shows it."""


class Unreachable(Exception):
    """DegenView is not listening: closed, or the push source is switched off."""


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, details: object = None) -> None:
        super().__init__(f"{status} {code}: {message}")
        self.status = status
        self.code = code
        self.message = message
        self.details = details


class Client:
    def __init__(self, url: str, token: str, timeout: float = 30.0) -> None:
        self.url = url.rstrip("/")
        self.token = token
        self.timeout = timeout

    def call(self, method: str, path: str, body: Optional[dict] = None) -> dict:
        data = None if body is None else json.dumps(body, separators=(",", ":")).encode()
        for _ in range(8):
            request = urllib.request.Request(
                self.url + path,
                data=data,
                method=method,
                headers={
                    "Authorization": f"Bearer {self.token}",
                    "Content-Type": "application/json",
                    "User-Agent": f"degenview-mt5-bridge/{__version__}",
                },
            )
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as answer:
                    return json.loads(answer.read() or b"{}")
            except urllib.error.HTTPError as error:
                raw = error.read()
                if error.code == 429:
                    time.sleep(max(1, int(error.headers.get("Retry-After", "1"))))
                    continue
                try:
                    detail = json.loads(raw)["error"]
                    raise ApiError(error.code, detail.get("code", ""), detail.get("message", ""),
                                   detail.get("details")) from None
                except (ValueError, KeyError, AttributeError):
                    raise ApiError(error.code, "", raw.decode(errors="replace")[:200]) from None
            except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as error:
                raise Unreachable(str(getattr(error, "reason", error))) from None
        raise ApiError(429, "rate_limited", "DegenView kept asking to wait")


# ---------------------------------------------------------------------------------------------
# The bridge
# ---------------------------------------------------------------------------------------------


@dataclasses.dataclass
class Series:
    broker_name: str
    code: str
    info: SymbolInfo
    synced: bool = False
    last_sent: Optional[Bar] = None


class Bridge:
    def __init__(
        self,
        terminal: Terminal,
        client: Client,
        rule: TimeRule,
        timeframe: str = "M1",
        history_bars: Optional[int] = None,
        volume: str = "tick",
        prefix: str = "",
        overrides: Optional[Dict[str, str]] = None,
        log: Callable[[str], None] = print,
        report: Optional[Callable[[str, dict], None]] = None,
    ) -> None:
        if timeframe not in TIMEFRAMES:
            raise ValueError(f"unknown timeframe {timeframe}: {', '.join(TIMEFRAMES)}")
        self.terminal = terminal
        self.client = client
        self.rule = rule
        self.timeframe = timeframe
        self.history_bars = history_bars
        self.volume = volume
        self.prefix = prefix
        self.overrides = overrides or {}
        self.log = log
        self.report = report or _ignore
        self.series: List[Series] = []

    # -- setup ------------------------------------------------------------------------------

    def add_symbols(self, names: Iterable[str]) -> None:
        taken: Dict[str, str] = {s.code: s.broker_name for s in self.series}
        for name in names:
            if any(s.broker_name == name for s in self.series):
                continue
            info = self.terminal.symbol(name)
            if info is None:
                self.log(f"skipped {name}: the terminal does not have this symbol")
                continue
            try:
                code = dv_code(name, self.prefix, self.overrides)
            except ValueError as error:
                self.log(f"skipped {name}: {error}")
                continue
            if code in taken:
                self.log(f"skipped {name}: {taken[code]} is already {code}; name one with --map")
                continue
            taken[code] = name
            self.series.append(Series(name, code, info))

    def check_clock(self) -> Optional[str]:
        """A warning when a live tick says the server clock is not what the rule says. Only a
        guess while the market is open: a stale tick (a weekend) reads as a different clock."""
        for series in self.series:
            tick = self.terminal.last_tick_time(series.broker_name)
            if tick is None:
                continue
            now = int(time.time())
            expected = self.rule.offset_at_utc(now)
            measured = tick - now
            if abs(measured) > 14 * 3600:
                continue
            if abs(measured - expected) >= 1800:
                return (
                    f"{series.broker_name}'s newest tick is {measured / 3600:+.1f} h from UTC but "
                    f"the broker clock {self.rule.spec} says {expected / 3600:+.1f} h. If the market "
                    "is open, every bar is shifted: check the broker clock (see the README)."
                )
            return None
        return None

    # -- sending ----------------------------------------------------------------------------

    def _definition(self, series: Series) -> dict:
        info = series.info
        forex = info.path.lower().startswith("forex")
        definition: Dict[str, object] = {
            "kind": "candles",
            "resolution": TIMEFRAMES[self.timeframe],
            "name": (info.description or series.broker_name)[:80],
            "description": f"{series.broker_name} from MetaTrader 5",
            "class": "price",
            "calendar": "forex" if forex else "continuous",
            "decimals": info.digits,
            "has_volume": True,
        }
        if info.tick_size > 0:
            definition["min_tick"] = info.tick_size
        if info.currency:
            definition["currency"] = info.currency
        return definition

    def _observation(self, bar: Bar) -> dict:
        volume = bar.real_volume if self.volume == "real" else bar.tick_volume
        return {
            "time": self.rule.to_utc(bar.time) * 1000,
            "open": bar.open,
            "high": bar.high,
            "low": bar.low,
            "close": bar.close,
            "volume": volume,
        }

    def _post(self, series: Series, bars: Sequence[Bar]) -> None:
        self.client.call("POST", "/v1/observations", {
            "symbol": series.code,
            "observations": [self._observation(bar) for bar in bars],
        })

    def _send(self, series: Series, bars: Sequence[Bar]) -> None:
        for start in range(0, len(bars), BATCH):
            self._post(series, bars[start:start + BATCH])
        if bars:
            series.last_sent = bars[-1]

    def _send_older(self, series: Series, before: Optional[int], room: Optional[int],
                    keep_going: Callable[[], bool]) -> int:
        """Sends the bars opening before `before`, all the terminal has or `room` of them, newest
        first: what DegenView holds stays one piece, so a run cut short is carried on from there."""
        sent = 0
        self._report_history(series, 0)
        while keep_going() and (room is None or sent < room):
            size = HISTORY_PAGE if room is None else min(HISTORY_PAGE, room - sent)
            page = self.terminal.before(series.broker_name, self.timeframe, before, size)
            if not page:
                break
            for end in range(len(page), 0, -BATCH):
                self._post(series, page[max(end - BATCH, 0):end])
            if before is None:
                series.last_sent = page[-1]
            before = page[0].time
            sent += len(page)
            self._report_history(series, sent)
        return sent

    def _report_history(self, series: Series, bars: int) -> None:
        self.report("history", {"symbol": series.broker_name, "index": self.series.index(series),
                                "total": len(self.series), "bars": bars})

    def sync(self, series: Series, keep_going: Callable[[], bool] = lambda: True) -> None:
        """Registers the series and brings DegenView level with the terminal: what is new since
        its newest bar (a few bars back, to finish a half-finished one), and whatever the terminal
        has before its oldest one."""
        self.client.call("PUT", f"/v1/symbols/{series.code}", self._definition(series))
        held = self.client.call("GET", f"/v1/symbols/{series.code}/availability")
        count = held.get("count") or 0
        before = None
        if count:
            step = _timeframe_seconds(self.timeframe) * OVERLAP_BARS
            recent = self.terminal.since(series.broker_name, self.timeframe,
                                         self.rule.to_server(held["last"] // 1000) - step)
            self._send(series, recent)
            self.log(f"{series.broker_name} -> CUSTOM:{series.code}: {len(recent):,} bars since "
                     f"{_stamp(held['last'] // 1000)}")
            before = self.rule.to_server(held["first"] // 1000)
        room = None if self.history_bars is None else self.history_bars - count
        older = self._send_older(series, before, room, keep_going)
        series.synced = True
        if older:
            self.log(f"{series.broker_name} -> CUSTOM:{series.code}: {older:,} bars of "
                     f"{'older ' if count else ''}history")

    def poll(self, series: Series) -> int:
        """Sends what the terminal has that DegenView may not: the forming bar and any new one."""
        if series.last_sent is None:
            bars = self.terminal.newest(series.broker_name, self.timeframe, OVERLAP_BARS)
        else:
            bars = self.terminal.since(series.broker_name, self.timeframe, series.last_sent.time)
        if not bars or (len(bars) == 1 and bars[0] == series.last_sent):
            return 0
        self._send(series, bars)
        return len(bars)

    def step(self, keep_going: Callable[[], bool] = lambda: True) -> None:
        catching_up = not all(series.synced for series in self.series)
        sent = 0
        for series in self.series:
            if not series.synced:
                self.sync(series, keep_going)
            else:
                sent += self.poll(series)
        if catching_up:
            self.report("live", {"symbols": len(self.series)})
        elif sent:
            self.report("updated", {"bars": sent})

    def run(self, interval: float, once: bool = False,
            sleep: Optional[Callable[[float], None]] = None,
            keep_going: Callable[[], bool] = lambda: True) -> None:
        """Sends until `keep_going` says stop. Its waits (between polls, and up to 30 s while
        DegenView is away) end as soon as it does, so stopping never waits them out."""
        if sleep is None:
            sleep = lambda seconds: _pause(seconds, keep_going)  # noqa: E731
        waited = 1.0
        down = False
        while keep_going():
            try:
                self.step(keep_going)
                if down:
                    self.log("DegenView is back")
                down = False
                waited = 1.0
                if once:
                    return
                sleep(interval)
            except Unreachable as error:
                if once:
                    raise BridgeError(f"DegenView is not listening at {self.client.url}: {error}")
                if not down:
                    self.log(f"DegenView is not reachable ({error}); trying again")
                    self.report("unreachable", {"error": str(error)})
                down = True
                for series in self.series:
                    series.synced = False
                sleep(waited)
                waited = min(waited * 2, 30.0)


def _ignore(kind: str, data: dict) -> None:
    pass


def _pause(seconds: float, keep_going: Callable[[], bool]) -> None:
    end = time.monotonic() + seconds
    while True:
        left = end - time.monotonic()
        if left <= 0 or not keep_going():
            return
        time.sleep(min(left, 0.1))


def _timeframe_seconds(name: str) -> int:
    unit, count = re.fullmatch(r"(MN|[MHDW])(\d+)", name).groups()  # type: ignore[union-attr]
    return int(count) * {"M": 60, "H": 3600, "D": 86400, "W": 7 * 86400, "MN": 30 * 86400}[unit]


def _stamp(utc_s: int) -> str:
    return dt.datetime.fromtimestamp(utc_s, dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


# ---------------------------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------------------------


def _mapping(items: Sequence[str]) -> Dict[str, str]:
    mapping = {}
    for item in items:
        name, separator, code = item.partition("=")
        if not separator or not name or not code:
            raise SystemExit(f"--map takes BROKERNAME=CODE, not {item!r}")
        mapping[name] = code
    return mapping


def _token(arguments: argparse.Namespace) -> str:
    if arguments.token_file:
        with open(arguments.token_file, encoding="utf-8") as handle:
            token = handle.read().strip()
    else:
        token = os.environ.get("DEGENVIEW_TOKEN", "").strip()
    if not token:
        raise SystemExit(
            "No push token. Set DEGENVIEW_TOKEN, or give --token-file. The token is shown once "
            "in DegenView, under Settings > Data Sources, when the push source is created."
        )
    return token


def parse_arguments(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="degenview_mt5",
        description="Sends MetaTrader 5 candles to a DegenView push source.",
    )
    parser.add_argument("--server-time", required=True, metavar="RULE",
                        help="the broker's server clock: ny-close, eu, utc, us:+N, eu:+N or +N, or "
                             "auto to read it from a live tick while the market is open "
                             "(there is no default: a wrong one shifts every bar)")
    parser.add_argument("--symbols", metavar="A,B", help="broker symbols to send (default: the "
                        "terminal's Market Watch)")
    parser.add_argument("--timeframe", default="M1", choices=sorted(TIMEFRAMES, key=list(TIMEFRAMES).index),
                        help="candle length to send (default M1; DegenView builds longer ones)")
    parser.add_argument("--history-bars", type=int,
                        help="at most this many bars of history a symbol (default: all the "
                             "terminal has)")
    parser.add_argument("--volume", choices=("tick", "real"), default="tick",
                        help="which volume to send (default tick: forex has no real volume)")
    parser.add_argument("--prefix", default="", help="put in front of every code, e.g. MT5_")
    parser.add_argument("--map", action="append", default=[], metavar="NAME=CODE",
                        help="name a symbol yourself, e.g. XAUUSD.r=GOLD (repeatable)")
    parser.add_argument("--url", default=os.environ.get("DEGENVIEW_URL", DEFAULT_URL),
                        help=f"the push source's address (default {DEFAULT_URL})")
    parser.add_argument("--token-file", help="a file holding the push token")
    parser.add_argument("--terminal-path", help="path to terminal64.exe, when more than one is installed")
    parser.add_argument("--interval", type=float, default=1.0, help="seconds between polls (default 1)")
    parser.add_argument("--once", action="store_true", help="send what is missing and stop")
    parser.add_argument("--version", action="version", version=__version__)
    return parser.parse_args(argv)


# The rules "auto" tries, in the order it prefers when several fit the clock right now.
AUTO_RULES = ("ny-close", "eu", "utc")


def detect_rules(terminal: Terminal, names: Sequence[str], now: Optional[int] = None) -> List[str]:
    """The server-time rules that agree with the newest live tick, best first; none when the
    market looks closed (a stale tick reads as some other clock) or no rule fits.

    ny-close and eu agree except for a few weeks around the March and October/November clock
    changes, so for most of the year more than one fits: the first is a guess."""
    now = int(time.time()) if now is None else now
    ticks = [t for t in (terminal.last_tick_time(n) for n in list(names)[:10]) if t is not None]
    if not ticks:
        return []
    measured = max(ticks) - now
    return [spec for spec in AUTO_RULES
            if abs(TimeRule.parse(spec).offset_at_utc(now) - measured) < 1800]


@dataclasses.dataclass
class Settings:
    url: str
    token: str
    server_time: str                   # a rule, or "auto"
    symbols: List[str] = dataclasses.field(default_factory=list)   # empty: the Market Watch
    timeframe: str = "M1"
    history_bars: Optional[int] = None  # None: all the terminal has
    volume: str = "tick"
    prefix: str = ""
    overrides: Dict[str, str] = dataclasses.field(default_factory=dict)
    terminal_path: Optional[str] = None
    interval: float = 1.0
    once: bool = False


def list_symbols(terminal_path: Optional[str] = None) -> List[SymbolInfo]:
    """Every symbol a terminal knows, from a connection opened for this call. Raises
    BridgeError when the terminal cannot be reached."""
    terminal = Mt5Terminal(terminal_path)
    try:
        return terminal.all_symbols()
    finally:
        terminal.close()


def start(settings: Settings, log: Callable[[str], None] = print,
          keep_going: Callable[[], bool] = lambda: True,
          terminal: Optional[Terminal] = None,
          report: Optional[Callable[[str, dict], None]] = None,
          ready: Optional[Callable[[Terminal], None]] = None) -> None:
    """Connects to the terminal and DegenView and sends until `keep_going` says stop. Raises
    BridgeError for what the user can fix.

    `log` gets lines for people; `report` gets the same progress as (kind, data) for a window to
    show, kind one of: connecting, connected, clock {rule}, symbols {count}, clock_warning {text},
    max_bars {limit}, history {symbol, index, total, bars}, live {symbols}, updated {bars},
    unreachable {error}. After unreachable, history and live follow as DegenView is caught up.
    `ready` is handed the terminal once it is open; it is only to be used from inside
    `keep_going`, which runs on the bridge's thread."""
    report = report or _ignore
    if not settings.token.strip():
        raise BridgeError(
            "No push token. It is shown once in DegenView, under Settings > Data Sources, when "
            "the push source is created."
        )
    opened = terminal is None
    if terminal is None:
        log("Connecting to MetaTrader 5\u2026")
        report("connecting", {})
        terminal = Mt5Terminal(settings.terminal_path)
        log("Connected to MetaTrader 5")
    report("connected", {})
    if ready is not None:
        ready(terminal)
    try:
        names = settings.symbols or terminal.market_watch()
        if any(len(name.split()) > 1 for name in names):
            names = expand_names(names, (info.name for info in terminal.all_symbols()))
        if not names:
            raise BridgeError("No symbols: show some in the terminal's Market Watch (View > "
                              "Market Watch) or name them.")
        spec = settings.server_time.strip().lower()
        if spec == "auto":
            fits = detect_rules(terminal, names)
            if not fits:
                raise BridgeError(
                    "Cannot tell the broker's clock: the market looks closed. Try again when it "
                    "is open, or pick the clock yourself."
                )
            spec = fits[0]
            others = f" ({', '.join(fits[1:])} fit too)" if len(fits) > 1 else ""
            log(f"Broker clock: {spec}{others}")
            report("clock", {"rule": spec})
        try:
            rule = TimeRule.parse(spec)
        except ValueError as error:
            raise BridgeError(str(error))
        bridge = Bridge(
            terminal, Client(settings.url, settings.token.strip()), rule, settings.timeframe,
            settings.history_bars, settings.volume, settings.prefix, settings.overrides, log=log,
            report=report,
        )
        bridge.add_symbols(names)
        if not bridge.series:
            raise BridgeError("None of the symbols could be sent.")
        report("symbols", {"count": len(bridge.series)})
        warning = bridge.check_clock()
        if warning:
            log(f"WARNING: {warning}")
            report("clock_warning", {"text": warning})
        limit = terminal.max_bars()
        if limit and limit < UNLIMITED_BARS and (settings.history_bars is None
                                                  or settings.history_bars > limit):
            log(f"MetaTrader keeps {limit:,} bars a chart, so no more than that is sent. For all "
                "the history: in MetaTrader, Tools > Options > Charts > Max bars in chart > "
                "Unlimited, then restart MetaTrader and this program.")
            report("max_bars", {"limit": limit})
        try:
            bridge.run(settings.interval, settings.once, keep_going=keep_going)
        except ApiError as error:
            if error.status == 401:
                raise BridgeError("DegenView refused the token. Check it, or make a new one in "
                                  "Settings > Data Sources > the push source > New token.")
            if error.status == 403 and error.code in ("forbidden", "source_disabled"):
                raise BridgeError(f"DegenView refused: {error.message}. The push source needs "
                                  "\"add and describe symbols\" switched on, and to be enabled.")
            raise BridgeError(str(error))
    finally:
        close = getattr(terminal, "close", None)
        if opened and close:
            close()


def main(argv: Optional[Sequence[str]] = None) -> int:
    arguments = parse_arguments(argv)
    settings = Settings(
        url=arguments.url,
        token=_token(arguments),
        server_time=arguments.server_time,
        symbols=[s.strip() for s in arguments.symbols.split(",") if s.strip()] if arguments.symbols else [],
        timeframe=arguments.timeframe,
        history_bars=arguments.history_bars,
        volume=arguments.volume,
        prefix=arguments.prefix,
        overrides=_mapping(arguments.map),
        terminal_path=arguments.terminal_path,
        interval=arguments.interval,
        once=arguments.once,
    )
    try:
        start(settings, log=lambda line: print(f"{time.strftime('%H:%M:%S')} {line}", flush=True))
    except BridgeError as error:
        raise SystemExit(str(error))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
