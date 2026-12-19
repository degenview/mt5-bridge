#!/usr/bin/env python3
"""A small window around degenview_mt5, for people who do not use a command line.

It is what the Windows download (DegenViewMT5Bridge.exe) runs. Settings are kept in
%APPDATA%\\DegenViewMT5Bridge\\settings.json, token included: the push API only answers on this
computer, so the token opens nothing beyond it.
"""

from __future__ import annotations

import json
import os
import queue
import threading
import time
from typing import Dict, List, Optional, Tuple

import degenview_mt5 as core

# The "Broker clock" list: what it shows, a line under it, and the rule it means.
CLOCKS = [
    ("Detect automatically", "Reads a live price: the market must be open", "auto"),
    ("New York close", "GMT+2, GMT+3 in US summer. Most brokers", "ny-close"),
    ("Europe", "GMT+2, GMT+3 in European summer", "eu"),
    ("UTC", "GMT+0 all year", "utc"),
]

# The "History bars" list: the most bars each entry sends for a symbol ("": all). The window
# sends minute bars; the spans are forex ones.
HISTORY = [
    ("All MetaTrader has", "", ""),
    ("1,000,000 bars", "About 3 years of forex", "1000000"),
    ("500,000 bars", "About 16 months of forex", "500000"),
    ("100,000 bars", "About 3 months of forex", "100000"),
    ("50,000 bars", "About 7 weeks of forex", "50000"),
]

DEFAULTS: Dict[str, object] = {
    "url": core.DEFAULT_URL,
    "token": "",
    "clock": "auto",
    "symbols": "",
    "history": "",
    "prefix": "MT5_",
    "terminal": "",
}


def settings_path() -> str:
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    return os.path.join(base, "DegenViewMT5Bridge", "settings.json")


def log_path() -> str:
    return os.path.join(os.path.dirname(settings_path()), "bridge.log")


def append_log(path: str, line: str, limit: int = 1_000_000) -> None:
    """One line at the end of the log file, which starts over when it passes `limit` bytes."""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        mode = "w" if os.path.exists(path) and os.path.getsize(path) > limit else "a"
        with open(path, mode, encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {line}\n")
    except OSError:
        pass


def load(path: str) -> Dict[str, object]:
    """The saved settings over the defaults. A missing or damaged file is the defaults."""
    values = dict(DEFAULTS)
    try:
        with open(path, encoding="utf-8-sig") as handle:   # Notepad and PowerShell add a BOM
            saved = json.load(handle)
        if isinstance(saved, dict):
            for key in DEFAULTS:
                if isinstance(saved.get(key), str):
                    values[key] = saved[key]
    except (OSError, ValueError):
        pass
    return values


def save(path: str, values: Dict[str, object]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary = path + ".new"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump({key: values[key] for key in DEFAULTS}, handle, indent=2)
    os.replace(temporary, path)


def symbol_list(text: str) -> List[str]:
    """The names in the Symbols setting: separated by commas (or semicolons, or lines), so a
    name with spaces in it stays whole. A list written with spaces is split by the bridge,
    which knows the terminal's names (core.expand_names)."""
    parts = text.replace(";", ",").replace("\n", ",").split(",")
    return list(dict.fromkeys(part.strip() for part in parts if part.strip()))


def symbol_text(names: List[str]) -> str:
    return ", ".join(names)


def to_settings(values: Dict[str, object]) -> core.Settings:
    history = str(values["history"])
    return core.Settings(
        url=str(values["url"]).strip() or core.DEFAULT_URL,
        token=str(values["token"]).strip(),
        server_time=str(values["clock"]),
        symbols=symbol_list(str(values["symbols"])),
        history_bars=int(history) if history and any(history == bars for *_, bars in HISTORY) else None,
        prefix=str(values["prefix"]).strip(),
        terminal_path=str(values["terminal"]).strip().strip('"') or None,
    )


class Worker:
    """Runs the bridge on its own thread. `lines` carries what to show: ("log", line),
    ("event", (kind, data)) from `core.start`'s report, and last ("done", message-or-None)."""

    def __init__(self, settings: core.Settings) -> None:
        self.settings = settings
        self.lines: "queue.Queue[tuple]" = queue.Queue()
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.terminal: Optional[core.Terminal] = None
        self.jobs: "queue.Queue[tuple]" = queue.Queue()
        self.finished = False
        self.lock = threading.Lock()

    def ask(self, job, reply) -> None:
        """Runs `job(terminal)` on the bridge's own thread, which holds the terminal (the
        MetaTrader5 package has one connection a program), and hands `reply` its result, or
        the BridgeError it raised. A run that ends first replies "stopped"."""
        with self.lock:
            if self.finished:
                reply(core.BridgeError("stopped"))
                return
            self.jobs.put((job, reply))

    def _keep_going(self) -> bool:
        while self.terminal is not None:
            try:
                job, reply = self.jobs.get_nowait()
            except queue.Empty:
                break
            try:
                reply(job(self.terminal))
            except Exception as error:
                reply(error if isinstance(error, core.BridgeError) else core.BridgeError(str(error)))
        return not self.stopping.is_set()

    def _ready(self, terminal: core.Terminal) -> None:
        self.terminal = terminal

    def begin(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.stopping.set()

    def run(self) -> None:
        problem: Optional[str] = None
        try:
            core.start(self.settings, lambda line: self.lines.put(("log", line)),
                       self._keep_going,
                       report=lambda kind, data: self.lines.put(("event", (kind, data))),
                       ready=self._ready)
        except core.BridgeError as error:
            problem = str(error)
        except Exception as error:  # a bug: say so rather than vanish
            problem = f"Unexpected error: {error!r}"
        with self.lock:
            self.finished = True
            self.terminal = None
        while not self.jobs.empty():
            self.jobs.get_nowait()[1](core.BridgeError("stopped"))
        self.lines.put(("done", problem))


NOT_LISTED = "Not listed by MetaTrader"


class SymbolChoice:
    """What the symbol picker shows and keeps: the terminal's symbols by group, filtered by a
    search, and the names chosen. A chosen name the terminal does not list stays chosen, in a
    group of its own, until it is unticked."""

    def __init__(self, infos: List[core.SymbolInfo], chosen: List[str]) -> None:
        self.groups = core.group_symbols(infos)
        listed = {info.name for info in infos}
        chosen = core.expand_names(chosen, listed)   # a list typed with spaces is several names
        missing = [name for name in chosen if name not in listed]
        if missing:
            self.groups = {NOT_LISTED: [core.SymbolInfo(name, "", "", 0, 0.0, "")
                                        for name in missing], **self.groups}
        self.chosen = set(chosen)
        self.keys = {info.name: f"{info.name}\n{info.description}".lower()
                     for members in self.groups.values() for info in members}
        self.lowered = {name.lower() for name in self.keys}
        self.query = ""
        self.rows: List[Tuple[str, str, Optional[core.SymbolInfo]]] = []
        self.filter("")

    def filter(self, query: str) -> None:
        """Rows for `query`: ("group", name, None) then ("symbol", group, info) for each group
        with a match, groups in their fixed order. Every word must be in a name or description."""
        self.query = query
        words = query.lower().split()
        rows: List[Tuple[str, str, Optional[core.SymbolInfo]]] = []
        for group, members in self.groups.items():
            shown = [info for info in members
                     if all(word in self.keys[info.name] for word in words)] if words else members
            if shown:
                rows.append(("group", group, None))
                rows.extend(("symbol", group, info) for info in shown)
        self.rows = rows

    def shown(self, group: str) -> List[str]:
        return [info.name for kind, g, info in self.rows if kind == "symbol" and g == group and info]

    def state(self, group: str) -> str:
        """all, some or none of the group's shown symbols are chosen."""
        names = self.shown(group)
        count = sum(1 for name in names if name in self.chosen)
        return "none" if count == 0 else "all" if count == len(names) else "some"

    def toggle(self, name: str) -> None:
        self.chosen ^= {name}

    def toggle_group(self, group: str) -> None:
        """Chooses every shown symbol of the group, or none when all were: never hidden ones."""
        names = set(self.shown(group))
        if self.state(group) == "all":
            self.chosen -= names
        else:
            self.chosen |= names

    def add(self, name: str) -> None:
        """A name typed in the search that the terminal does not list."""
        name = name.strip()
        if not name:
            return
        if name not in self.keys:
            missing = self.groups.get(NOT_LISTED, [])
            self.groups = {NOT_LISTED: missing + [core.SymbolInfo(name, "", "", 0, 0.0, "")],
                           **{g: m for g, m in self.groups.items() if g != NOT_LISTED}}
            self.keys[name] = name.lower() + "\n"
            self.lowered.add(name.lower())
        self.chosen.add(name)
        self.filter(self.query)

    def listed(self, name: str) -> bool:
        """Whether a name (in any case) is in the list, so need not be added."""
        return name.strip().lower() in self.lowered

    def result(self) -> List[str]:
        """The chosen names in the order the picker shows them."""
        return [info.name for members in self.groups.values() for info in members
                if info.name in self.chosen]


def plural(count: int, one: str, many: str) -> str:
    return f"{count:,} {one if count == 1 else many}"


class Status:
    """What the window says about a run, from the worker's events.

    `view` gives (tone, title, detail, fraction): tone is idle, busy, live, waiting or failed,
    fraction the share of symbols whose history is sent, or None. `notices` holds what the user
    should act on, by key: (title, body)."""

    def __init__(self) -> None:
        self.phase = "idle"
        self.connected = False
        self.symbols = 0
        self.history: Optional[dict] = None
        self.updated: Optional[float] = None
        self.problem: Optional[str] = None
        self.notices: Dict[str, Tuple[str, str]] = {}

    @property
    def running(self) -> bool:
        return self.phase in ("connecting", "history", "live", "waiting", "stopping")

    def started(self) -> None:
        self.__init__()  # type: ignore[misc]
        self.phase = "connecting"

    def stopping(self) -> None:
        self.phase = "stopping"

    def finished(self, problem: Optional[str]) -> None:
        self.phase = "failed" if problem else "stopped"
        self.problem = problem

    def event(self, kind: str, data: dict, now: Optional[float] = None) -> None:
        if self.phase not in ("connecting", "history", "live", "waiting"):
            return
        if kind == "connected":
            self.connected = True
        elif kind == "symbols":
            self.symbols = data["count"]
        elif kind == "history":
            self.phase, self.history = "history", data
        elif kind == "live":
            self.phase, self.symbols = "live", data["symbols"]
        elif kind == "updated":
            self.updated = time.time() if now is None else now
        elif kind == "unreachable":
            self.phase = "waiting"
        elif kind == "max_bars":
            self.notices["max_bars"] = (
                f"MetaTrader gives at most {data['limit']:,} bars a symbol",
                "For all of the history: in MetaTrader, open Tools \u25b8 Options \u25b8 Charts "
                "and set Max bars in chart to Unlimited. Restart MetaTrader, then Stop and Start "
                "here.")
        elif kind == "clock_warning":
            self.notices["clock"] = ("Check the broker clock", data["text"])

    def view(self, has_token: bool = True) -> Tuple[str, str, str, Optional[float]]:
        phase = self.phase
        if phase == "connecting":
            return ("busy", "Connecting",
                    "Reading your symbols\u2026" if self.connected else "Waiting for MetaTrader 5\u2026",
                    None)
        if phase == "history" and self.history:
            h = self.history
            fraction = h["index"] / h["total"] if h["total"] > 1 else None
            detail = f"{h['symbol']} \u00b7 {h['index'] + 1} of {h['total']}"
            if h["bars"]:
                detail += f" \u00b7 {plural(h['bars'], 'bar', 'bars')}"
            return ("busy", "Sending history", detail, fraction)
        if phase == "live":
            detail = f"Sending {plural(self.symbols, 'symbol', 'symbols')} to DegenView"
            if self.updated is not None:
                detail += f" \u00b7 last update {time.strftime('%H:%M:%S', time.localtime(self.updated))}"
            return ("live", "Live", detail, None)
        if phase == "waiting":
            return ("waiting", "Waiting for DegenView",
                    "Open DegenView and check that its push source is switched on. Trying "
                    "again\u2026", None)
        if phase == "stopping":
            return ("busy", "Stopping", "", None)
        if phase == "failed":
            return ("failed", "Stopped", self.problem or "", None)
        if phase == "stopped":
            return ("idle", "Stopped", "Press Start to send again.", None)
        if not has_token:
            return ("idle", "Not running", "Paste the push token from DegenView to start.", None)
        return ("idle", "Not running", "Start sends MetaTrader 5 prices to DegenView.", None)


def self_check(report: str) -> int:
    """`DegenViewMT5Bridge.exe --check FILE`: writes into FILE whether the terminal bindings load.
    The build runs it, and it tells a support request what is wrong without a window."""
    try:
        import MetaTrader5  # noqa: F401
        text = f"ok MetaTrader5 {getattr(MetaTrader5, '__version__', '?')}"
        code = 0
    except Exception as error:  # report whatever it is
        text = f"failed: {error!r}"
        code = 1
    with open(report, "w", encoding="utf-8") as handle:
        handle.write(text + "\n")
    return code


def probe(report: str, path: str) -> int:
    """`--probe FILE [terminal64.exe]`: tries to reach the terminal and writes what happened,
    line by line, so a call that never returns still shows where."""
    def say(text: str) -> None:
        with open(report, "a", encoding="utf-8") as handle:
            handle.write(text + "\n")

    open(report, "w").close()
    try:
        import MetaTrader5 as mt5
        say(f"package {getattr(mt5, '__version__', '?')}")
        for label, args in (("default", {}), ("path", {"path": path} if path else None)):
            if args is None:
                continue
            say(f"calling initialize {label}")
            started = time.time()
            ok = mt5.initialize(timeout=20_000, **args)
            say(f"initialize {label}: {ok} {mt5.last_error()} after {time.time() - started:.0f}s")
            if ok:
                say(f"terminal_info: {mt5.terminal_info()}")
                say(f"account login: {getattr(mt5.account_info(), 'login', None)}")
                say(f"version: {mt5.version()}")
                say(f"symbols: {len(mt5.symbols_get() or [])}")
                mt5.shutdown()
                break
            mt5.shutdown()
    except Exception as error:
        say(f"failed: {error!r}")
    return 0


def main() -> None:
    import sys
    if len(sys.argv) == 3 and sys.argv[1] == "--check":
        raise SystemExit(self_check(sys.argv[2]))
    if len(sys.argv) in (3, 4) and sys.argv[1] == "--probe":
        raise SystemExit(probe(sys.argv[2], sys.argv[3] if len(sys.argv) == 4 else ""))
    import degenview_mt5_window
    degenview_mt5_window.run(settings_path())


if __name__ == "__main__":
    main()
