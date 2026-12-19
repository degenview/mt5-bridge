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
from typing import Dict, List, Optional

import degenview_mt5 as core

# What the "Broker clock" list shows, and the rule each entry means.
CLOCKS = [
    ("Detect automatically (the market must be open)", "auto"),
    ("New York based, GMT+2 / GMT+3 in summer (most brokers)", "ny-close"),
    ("Europe based, GMT+2 / GMT+3 in summer", "eu"),
    ("UTC", "utc"),
]

# What the "History bars" list shows, and the most bars each entry sends for a symbol ("": all).
# The window sends minute bars; the spans are forex ones.
HISTORY = [
    ("All MetaTrader has", ""),
    ("1,000,000 (about 3 years of forex)", "1000000"),
    ("500,000 (about 16 months of forex)", "500000"),
    ("100,000 (about 3 months of forex)", "100000"),
    ("50,000 (about 7 weeks of forex)", "50000"),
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
    return [part.strip() for part in text.replace(";", ",").replace(" ", ",").split(",") if part.strip()]


def to_settings(values: Dict[str, object]) -> core.Settings:
    history = str(values["history"])
    return core.Settings(
        url=str(values["url"]).strip() or core.DEFAULT_URL,
        token=str(values["token"]).strip(),
        server_time=str(values["clock"]),
        symbols=symbol_list(str(values["symbols"])),
        history_bars=int(history) if history and any(history == bars for _, bars in HISTORY) else None,
        prefix=str(values["prefix"]).strip(),
        terminal_path=str(values["terminal"]).strip().strip('"') or None,
    )


class Worker:
    """Runs the bridge on its own thread. `lines` carries what to show; the last line of a
    finished run is a ("done", message-or-None) pair."""

    def __init__(self, settings: core.Settings) -> None:
        self.settings = settings
        self.lines: "queue.Queue[tuple]" = queue.Queue()
        self.stopping = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)

    def begin(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.stopping.set()

    def run(self) -> None:
        problem: Optional[str] = None
        try:
            core.start(self.settings, lambda line: self.lines.put(("log", line)),
                       lambda: not self.stopping.is_set())
        except core.BridgeError as error:
            problem = str(error)
        except Exception as error:  # a bug: say so rather than vanish
            problem = f"Unexpected error: {error!r}"
        self.lines.put(("done", problem))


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
    import tkinter as tk
    from tkinter import ttk

    path = settings_path()
    values = load(path)

    root = tk.Tk()
    root.title(f"DegenView MT5 Bridge {core.__version__}")
    root.minsize(560, 460)
    frame = ttk.Frame(root, padding=14)
    frame.pack(fill="both", expand=True)
    frame.columnconfigure(1, weight=1)
    frame.rowconfigure(7, weight=1)

    ttk.Label(frame, text="Sends MetaTrader 5 prices to DegenView as CUSTOM: symbols.",
              font=("Segoe UI", 11, "bold")).grid(row=0, column=0, columnspan=2, sticky="w")
    ttk.Label(frame, justify="left", foreground="#555555", text=(
        "Open DegenView and MetaTrader 5 first (log in to your account). In DegenView, go to\n"
        "Settings > Data Sources, add a push source and copy its token here.")
    ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(2, 10))

    token = tk.StringVar(value=str(values["token"]))
    clock = tk.StringVar(value=next((label for label, rule in CLOCKS if rule == values["clock"]), CLOCKS[0][0]))
    symbols = tk.StringVar(value=str(values["symbols"]))
    history = tk.StringVar(value=next((label for label, bars in HISTORY if bars == values["history"]),
                                      HISTORY[0][0]))
    url = tk.StringVar(value=str(values["url"]))
    prefix = tk.StringVar(value=str(values["prefix"]))
    terminal = tk.StringVar(value=str(values["terminal"]))

    def row(index: int, text: str) -> None:
        ttk.Label(frame, text=text).grid(row=index, column=0, sticky="w", padx=(0, 10), pady=3)

    row(2, "Push token")
    token_entry = ttk.Entry(frame, textvariable=token, show="•")
    token_entry.grid(row=2, column=1, sticky="ew")
    row(3, "Broker clock")
    ttk.Combobox(frame, textvariable=clock, state="readonly",
                 values=[label for label, _ in CLOCKS]).grid(row=3, column=1, sticky="ew")
    row(4, "Symbols")
    ttk.Entry(frame, textvariable=symbols).grid(row=4, column=1, sticky="ew")
    ttk.Label(frame, foreground="#555555", text="Empty sends everything in MetaTrader's Market Watch."
              ).grid(row=5, column=1, sticky="w")

    advanced = ttk.Frame(frame)
    advanced.grid(row=6, column=0, columnspan=2, sticky="ew", pady=(8, 8))
    advanced.columnconfigure(1, weight=1)
    ttk.Label(advanced, text="DegenView address").grid(row=0, column=0, sticky="w", padx=(0, 10))
    ttk.Entry(advanced, textvariable=url).grid(row=0, column=1, sticky="ew")
    ttk.Label(advanced, text="Name prefix").grid(row=0, column=2, sticky="w", padx=(14, 10))
    ttk.Entry(advanced, textvariable=prefix, width=10).grid(row=0, column=3)

    ttk.Label(advanced, text="terminal64.exe").grid(row=1, column=0, sticky="w", padx=(0, 10), pady=(4, 0))
    ttk.Entry(advanced, textvariable=terminal).grid(row=1, column=1, columnspan=3, sticky="ew", pady=(4, 0))
    ttk.Label(advanced, foreground="#555555",
              text="Only when you run several MetaTrader 5 programs: the path of the one to use."
              ).grid(row=2, column=1, columnspan=3, sticky="w")

    ttk.Label(advanced, text="History bars").grid(row=3, column=0, sticky="w", padx=(0, 10), pady=(4, 0))
    ttk.Combobox(advanced, textvariable=history, state="readonly", width=36,
                 values=[label for label, _ in HISTORY]).grid(row=3, column=1, sticky="w", pady=(4, 0))
    ttk.Label(advanced, foreground="#555555",
              text="For each symbol. MetaTrader's \"Max bars in chart\" setting still limits it."
              ).grid(row=4, column=1, columnspan=3, sticky="w")

    log = tk.Text(frame, height=10, state="disabled", wrap="word", relief="flat",
                  background="#f4f4f4", font=("Consolas", 9))
    log.grid(row=7, column=0, columnspan=2, sticky="nsew")

    bottom = ttk.Frame(frame)
    bottom.grid(row=8, column=0, columnspan=2, sticky="ew", pady=(10, 0))
    bottom.columnconfigure(0, weight=1)
    status = tk.StringVar(value="Not running.")
    ttk.Label(bottom, textvariable=status, wraplength=380, justify="left").grid(row=0, column=0, sticky="w")
    button = ttk.Button(bottom, text="Start")
    button.grid(row=0, column=1, sticky="e")

    state: Dict[str, Optional[Worker]] = {"worker": None}

    def add(line: str) -> None:
        append_log(log_path(), line)
        log.configure(state="normal")
        log.insert("end", f"{time.strftime('%H:%M:%S')}  {line}\n")
        log.see("end")
        log.configure(state="disabled")

    def current() -> Dict[str, object]:
        rule = next((r for label, r in CLOCKS if label == clock.get()), "auto")
        bars = next((b for label, b in HISTORY if label == history.get()), "")
        return {"url": url.get(), "token": token.get(), "clock": rule,
                "symbols": symbols.get(), "history": bars, "prefix": prefix.get(), "terminal": terminal.get()}

    def poll() -> None:
        worker = state["worker"]
        if worker is not None:
            while True:
                try:
                    kind, payload = worker.lines.get_nowait()
                except queue.Empty:
                    break
                if kind == "log":
                    add(payload)
                    status.set("Sending. Leave this window open (you can minimise it).")
                else:
                    state["worker"] = None
                    button.configure(text="Start", state="normal")
                    status.set(payload if payload else "Stopped.")
                    if payload:
                        add(payload)
                    break
        root.after(200, poll)

    def toggle() -> None:
        worker = state["worker"]
        if worker is not None:
            worker.stop()
            button.configure(state="disabled")
            status.set("Stopping…")
            return
        chosen = current()
        try:
            save(path, chosen)
        except OSError as error:
            add(f"Could not save settings: {error}")
        worker = Worker(to_settings(chosen))
        state["worker"] = worker
        button.configure(text="Stop")
        status.set("Connecting…")
        worker.begin()

    def close() -> None:
        worker = state["worker"]
        if worker is not None:
            worker.stop()
            worker.thread.join(3)
        root.destroy()

    button.configure(command=toggle)
    root.protocol("WM_DELETE_WINDOW", close)
    root.after(200, poll)
    append_log(log_path(), f"started {core.__version__}")
    if str(values["token"]).strip():
        root.after(400, toggle)   # set up before: start sending on its own
    else:
        token_entry.focus_set()
    root.mainloop()


if __name__ == "__main__":
    main()
