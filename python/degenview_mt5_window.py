"""The bridge's window: a status card with Start and Stop, the settings, and the activity log.

The model (settings file, worker, what each state says) is in degenview_mt5_gui; the controls
and their look in degenview_mt5_look. Settings save as they are entered; a running bridge keeps
the ones it started with and offers a restart when they change.
"""

from __future__ import annotations

import os
import queue
import sys
import time
import tkinter as tk
import webbrowser
from tkinter import filedialog
from typing import Dict, List, Optional, Tuple

import degenview_mt5 as core
import degenview_mt5_gui as gui
import degenview_mt5_look as look
from degenview_mt5_look import CARD, GREEN, ORANGE, RED, TEXT, TEXT2, TEXT3, WINDOW, hexa, mix

TITLE = "DegenView MT5 Bridge"
WIDTH = 640          # points
LABEL_COLUMN = 140   # points
MAX_LINES = 2000
TONES = {"idle": TEXT3, "live": GREEN, "waiting": ORANGE, "failed": RED}


def run(path: str) -> None:
    look.prepare_process(gui_app_id())
    root = tk.Tk(className="DegenViewMT5Bridge")
    root.withdraw()
    Window(root, path)
    root.mainloop()


def gui_app_id() -> str:
    return "DegenView.MT5Bridge"


class Window:
    def __init__(self, root: tk.Tk, path: str) -> None:
        self.root, self.path = root, path
        values = gui.load(path)
        self.token = tk.StringVar(root, str(values["token"]))
        self.clock = tk.StringVar(root, str(values["clock"]))
        self.symbols = tk.StringVar(root, str(values["symbols"]))
        self.history = tk.StringVar(root, str(values["history"]))
        self.url = tk.StringVar(root, str(values["url"]))
        self.prefix = tk.StringVar(root, str(values["prefix"]))
        self.terminal = tk.StringVar(root, str(values["terminal"]))
        self.advanced = tk.BooleanVar(root, False)
        self.clocks = list(gui.CLOCKS)
        if not any(rule == self.clock.get() for *_, rule in self.clocks):
            try:  # a rule written into settings.json by hand: keep it, and show it
                core.TimeRule.parse(self.clock.get())
                self.clocks.append((self.clock.get(), "From settings.json", self.clock.get()))
            except ValueError:
                self.clock.set("auto")
        if not any(bars == self.history.get() for *_, bars in gui.HISTORY):
            self.history.set("")

        self.status = gui.Status()
        self.lines: List[Tuple[str, str, str]] = []
        self.worker: Optional[gui.Worker] = None
        self.applied: Optional[core.Settings] = None
        self.restart_pending = False
        self.save_job: Optional[str] = None
        self.grown = 0
        self.dpi = look.window_dpi(root)
        self.look = look.Look(root, self.dpi / 96)
        self.page: Optional[tk.Frame] = None

        root.title(TITLE)
        root.configure(bg=hexa(WINDOW))
        self.build()
        px = self.look.px
        root.update_idletasks()
        width = px(WIDTH)
        height = min(self.page.winfo_reqheight() + px(38) + px(60), px(780),
                     root.winfo_screenheight() - px(96))
        x = max(0, (root.winfo_screenwidth() - width) // 2)
        y = max(0, (root.winfo_screenheight() - height) // 3)
        root.geometry(f"{width}x{height}+{x}+{y}")
        root.minsize(px(540), px(540))
        look.style_title_bar(root, WINDOW, TEXT, look.card_border(WINDOW))
        look.set_window_icon(root, look.resource("DegenView.ico"), self.dpi)
        root.deiconify()
        if look.WINDOWS:  # the icon again once the window is shown: Tk sets its own on mapping
            root.after(50, lambda: look.set_window_icon(root, look.resource("DegenView.ico"), self.dpi))

        for variable in (self.clock, self.symbols, self.history, self.url, self.prefix,
                         self.terminal):
            variable.trace_add("write", lambda *_: self.changed(save_soon=True))
        self.token.trace_add("write", lambda *_: self.changed(save_soon=False))
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind("<Configure>", self.on_configure)
        root.after(100, self.poll)
        gui.append_log(gui.log_path(), f"started {core.__version__}")
        if self.token.get().strip():
            root.after(400, self.start)   # set up before: start sending on its own
        else:
            self.token_field.entry.focus_set()

    # -- building -----------------------------------------------------------------------------

    def build(self) -> None:
        L, px, root = self.look, self.look.px, self.root
        page = tk.Frame(root, bg=hexa(WINDOW))
        page.pack(fill="both", expand=True, padx=px(22), pady=(px(18), px(20)))
        self.page = page

        # The header: the DegenView icon, what this is, its version.
        header = tk.Frame(page, bg=hexa(WINDOW))
        header.pack(fill="x")
        side = px(40)
        tile = look.plain_canvas(header, WINDOW, width=side, height=side)
        tile.pack(side="left")
        look.round_rect(tile, L, 0, 0, side, side, px(10), (0, 0, 0), WINDOW,
                        look.card_border(WINDOW))
        mark_h = int(side * 0.36)
        tile.create_image(side // 2, side // 2, image=L.mark(mark_h, TEXT, (0, 0, 0)))
        words = tk.Frame(header, bg=hexa(WINDOW))
        words.pack(side="left", fill="x", expand=True, padx=(px(12), 0))
        tk.Label(words, text="MT5 Bridge", font=L.font("title"), fg=hexa(TEXT), bg=hexa(WINDOW),
                 bd=0, padx=0, pady=0).pack(anchor="w")
        tk.Label(words, text="Sends MetaTrader 5 prices to DegenView", font=L.font("caption"),
                 fg=hexa(TEXT2), bg=hexa(WINDOW), bd=0, padx=0, pady=0).pack(anchor="w")
        tk.Label(header, text=f"v{core.__version__}", font=L.font("small"), fg=hexa(TEXT3),
                 bg=hexa(WINDOW)).pack(side="right", anchor="n")

        # The status card.
        card = look.Card(page, L, WINDOW, pad=(16, 14))
        card.pack(fill="x", pady=(px(18), 0))
        inner = card.inner
        inner.columnconfigure(1, weight=1)
        glyph = tk.Frame(inner, bg=hexa(CARD), width=px(20), height=px(22))
        glyph.grid(row=0, column=0, sticky="w", padx=(0, px(10)))
        glyph.pack_propagate(False)
        self.dot = look.plain_canvas(glyph, CARD, width=px(20), height=px(22))
        self.busy = look.Busy(glyph, L, CARD, size=20)
        self.status_title = tk.Label(inner, font=L.font("status"), fg=hexa(TEXT), bg=hexa(CARD),
                                     bd=0, padx=0, pady=0, anchor="w")
        self.status_title.grid(row=0, column=1, sticky="w")
        self.status_detail = look.WrapLabel(inner, font=L.font("caption"), fg=hexa(TEXT2),
                                            bg=hexa(CARD), bd=0, padx=0, pady=0)
        self.status_detail.grid(row=1, column=1, sticky="ew", pady=(px(2), 0))
        self.status_note = look.WrapLabel(
            inner, font=L.font("caption"), fg=hexa(TEXT), bg=hexa(CARD), bd=0, padx=0, pady=0,
            text="Changed settings apply after a restart.")
        self.status_note.grid(row=2, column=1, sticky="ew", pady=(px(6), 0))
        buttons = tk.Frame(inner, bg=hexa(CARD))
        buttons.grid(row=0, column=2, rowspan=3, sticky="e", padx=(px(12), 0))
        self.restart_button = look.Button(buttons, L, CARD, "Restart", self.restart, primary=False)
        self.main_button = look.Button(buttons, L, CARD, "Start", self.toggle, primary=True)
        self.main_button.pack(side="right")
        self.progress = look.plain_canvas(inner, CARD, height=px(3))
        self.progress.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(px(12), 0))
        self.progress.bind("<Configure>", lambda _e: self.render_progress())
        self.fraction: Optional[float] = None

        # What the user should act on.
        self.notices = tk.Frame(page, bg=hexa(WINDOW))
        self.notices.pack(fill="x")
        self.shown_notices: Dict[str, look.Card] = {}

        # Settings.
        self.section(page, "Settings")
        settings = look.Card(page, L, WINDOW, pad=(16, 6))
        settings.pack(fill="x")
        self.token_field = look.Field(settings.inner, L, CARD, self.token, secret=True,
                                      placeholder="Paste the push token")
        self.row(settings.inner, "Push token", self.token_field,
                 "In DegenView: Settings \u25b8 Data Sources \u25b8 add a push source.")
        self.token_field.entry.bind("<FocusOut>", lambda _e: self.save_now(), add="+")
        self.token_field.entry.bind("<Return>", lambda _e: self.start())
        self.divider(settings.inner)
        self.row(settings.inner, "Broker clock", look.Picker(settings.inner, L, CARD, self.clocks,
                                                             self.clock))
        self.divider(settings.inner)
        self.row(settings.inner, "Symbols", look.Field(settings.inner, L, CARD, self.symbols,
                                                       placeholder="All of Market Watch"),
                 "Broker names, separated by commas: EURUSD, XAUUSD")

        # Advanced settings, folded away.
        self.advanced_row = look.Disclosure(page, L, WINDOW, "Advanced", self.advanced,
                                            self.toggle_advanced)
        self.advanced_row.pack(fill="x", pady=(px(10), 0))
        self.advanced_card = look.Card(page, L, WINDOW, pad=(16, 6))
        body = self.advanced_card.inner
        self.row(body, "History bars", look.Picker(body, L, CARD, gui.HISTORY, self.history),
                 "For each symbol. MetaTrader's Max bars in chart also limits it.")
        self.divider(body)
        self.row(body, "DegenView address", look.Field(body, L, CARD, self.url,
                                                       placeholder=core.DEFAULT_URL))
        self.divider(body)
        self.prefix_hint = self.row(body, "Name prefix", look.Field(body, L, CARD, self.prefix,
                                                                    placeholder="None"), " ")
        self.divider(body)
        program = look.Field(body, L, CARD, self.terminal, placeholder="Found on its own",
                             action=("Browse\u2026", self.browse))
        self.row(body, "MetaTrader", program,
                 "Only with several MetaTrader 5 installed: the terminal64.exe to use.")
        if self.advanced.get():
            self.advanced_card.pack(fill="x", pady=(px(4), 0))

        # The activity log.
        heading = self.section(page, "Activity")
        look.Link(heading, L, WINDOW, "Open log file", self.open_log).pack(side="right")
        panel = tk.Frame(page, bg=hexa(WINDOW))
        panel.pack(fill="both", expand=True)
        self.log_panel = LogPanel(panel, L)
        self.log_panel.pack(fill="both", expand=True)
        for stamp, text, tag in self.lines:
            self.log_panel.add(stamp, text, tag)

        self.render()

    def section(self, master: tk.Misc, title: str) -> tk.Frame:
        px = self.look.px
        frame = tk.Frame(master, bg=hexa(WINDOW))
        frame.pack(fill="x", pady=(px(20), px(8)))
        tk.Label(frame, text=title, font=self.look.font("strong"), fg=hexa(TEXT),
                 bg=hexa(WINDOW), bd=0, padx=px(2), pady=0).pack(side="left")
        return frame

    def row(self, master: tk.Misc, label: str, control: tk.Widget,
            hint: Optional[str] = None) -> Optional[tk.Label]:
        """A setting: its name at the left, the control filling the rest, a hint under it."""
        L, px = self.look, self.look.px
        frame = tk.Frame(master, bg=hexa(CARD))
        frame.pack(fill="x", pady=px(8))
        frame.columnconfigure(1, weight=1)
        frame.columnconfigure(0, minsize=px(LABEL_COLUMN))
        tk.Label(frame, text=label, font=L.font("body"), fg=hexa(TEXT), bg=hexa(CARD), bd=0,
                 padx=0, anchor="w").grid(row=0, column=0, sticky="w")
        tk.Misc.tkraise(control, frame)   # above the row's frame, which was made after it
        control.grid(in_=frame, row=0, column=1, sticky="ew")
        if not hint:
            return None
        note = look.WrapLabel(frame, text=hint, font=L.font("caption"), fg=hexa(TEXT2),
                              bg=hexa(CARD), bd=0, padx=0, pady=0)
        note.grid(row=1, column=1, sticky="ew", pady=(px(6), 0), padx=(px(2), 0))
        return note

    def divider(self, master: tk.Misc) -> None:
        tk.Frame(master, bg=hexa(look.card_border(WINDOW)), height=self.look.line()).pack(fill="x")

    # -- showing the state ------------------------------------------------------------------------

    def render(self) -> None:
        L, px = self.look, self.look.px
        tone, title, detail, fraction = self.status.view(bool(self.token.get().strip()))
        self.status_title.configure(text=title)
        self.status_detail.configure(text=detail,
                                     fg=hexa(TEXT if tone == "failed" else TEXT2))
        if detail:
            self.status_detail.grid()
        else:
            self.status_detail.grid_remove()
        if tone == "busy":
            self.dot.pack_forget()
            self.busy.pack(expand=True)
            self.busy.start()
        else:
            self.busy.stop()
            self.busy.pack_forget()
            self.dot.pack(fill="both", expand=True)
            self.dot.delete("all")
            size = px(10)
            self.dot.create_image(px(10), px(11), image=L.dot(size, TONES[tone], CARD))
        running = self.status.running
        stopping = self.status.phase == "stopping"
        self.main_button.set_text("Stop" if running else "Start")
        if self.main_button.primary == running:
            self.main_button.primary = not running
            self.main_button.redraw()
        self.main_button.set_enabled(not stopping and (running or bool(self.token.get().strip())))
        pending = running and not stopping and self.applied is not None and \
            gui.to_settings(self.current()) != self.applied
        if pending:
            self.status_note.grid()
            if not self.restart_button.winfo_ismapped():
                self.restart_button.pack(side="right", padx=(0, px(2)))
        else:
            self.status_note.grid_remove()
            self.restart_button.pack_forget()
        self.fraction = fraction
        if fraction is None:
            self.progress.grid_remove()
        else:
            self.progress.grid()
            self.render_progress()
        self.render_notices()
        self.render_advanced_detail()

    def render_progress(self) -> None:
        c, L = self.progress, self.look
        c.delete("all")
        w, h = c.winfo_width(), int(c.cget("height"))
        if w <= 1 or self.fraction is None:
            return
        track = mix(CARD, TEXT, 0.1)
        look.round_rect(c, L, 0, 0, w, h, h // 2, track, CARD)
        done = int(w * self.fraction)
        if done >= h:
            look.round_rect(c, L, 0, 0, done, h, h // 2, TEXT2, track)

    def render_notices(self) -> None:
        L, px = self.look, self.look.px
        wanted = self.status.notices
        for key in list(self.shown_notices):
            if key not in wanted:
                self.shown_notices.pop(key).destroy()
        added = False
        for key, (title, body) in wanted.items():
            if key in self.shown_notices:
                continue
            card = look.Card(self.notices, L, WINDOW, pad=(16, 12))
            card.pack(fill="x", pady=(px(10), 0))
            inner = card.inner
            inner.columnconfigure(1, weight=1)
            dot = look.plain_canvas(inner, CARD, width=px(18), height=px(20))
            dot.create_image(px(9), px(10), image=L.dot(px(10), ORANGE, CARD))
            dot.grid(row=0, column=0, sticky="nw", padx=(0, px(10)))
            look.WrapLabel(inner, text=title, font=L.font("strong"), fg=hexa(TEXT), bg=hexa(CARD),
                           bd=0, padx=0, pady=0).grid(row=0, column=1, sticky="ew")
            look.WrapLabel(inner, text=body, font=L.font("caption"), fg=hexa(TEXT2), bg=hexa(CARD),
                           bd=0, padx=0, pady=0).grid(row=1, column=1, sticky="ew", pady=(px(3), 0))
            self.shown_notices[key] = card
            added = True
        if added:
            self.root.after_idle(self.fit_height)

    def render_advanced_detail(self) -> None:
        history = next(label for label, _, bars in gui.HISTORY if bars == self.history.get())
        parts = ["All history" if not self.history.get() else history]
        prefix = self.prefix.get().strip()
        parts.append(f"prefix {prefix}" if prefix else "no prefix")
        if self.url.get().strip() not in ("", core.DEFAULT_URL):
            parts.append(self.url.get().strip())
        if self.terminal.get().strip():
            parts.append(os.path.basename(self.terminal.get().strip().strip('"')) or "terminal")
        self.advanced_row.set_detail(" \u00b7 ".join(parts))
        if self.prefix_hint is not None:
            try:
                code = core.dv_code("EURUSD", prefix)
                self.prefix_hint.configure(text=f"Put before each name: EURUSD is charted as "
                                                f"CUSTOM:{code}.", fg=hexa(TEXT2))
            except ValueError:
                self.prefix_hint.configure(text="Letters, digits and _ only.", fg=hexa(RED))

    def fit_height(self) -> None:
        """Grows the window when what it holds no longer fits, as far as the screen allows."""
        root = self.root
        root.update_idletasks()
        need = self.page.winfo_reqheight() + self.look.px(38)
        have = root.winfo_height()
        if need > have:
            room = root.winfo_screenheight() - self.look.px(80) - root.winfo_rooty()
            grow = min(need - have, max(0, room - have))
            if grow > 0:
                root.geometry(f"{root.winfo_width()}x{have + grow}")

    # -- log ------------------------------------------------------------------------------------

    def add(self, text: str, tag: str = "msg") -> None:
        gui.append_log(gui.log_path(), text)
        stamp = time.strftime("%H:%M:%S")
        self.lines.append((stamp, text, tag))
        if len(self.lines) > MAX_LINES:
            del self.lines[: len(self.lines) - MAX_LINES]
        self.log_panel.add(stamp, text, tag)

    @staticmethod
    def tag_of(line: str) -> str:
        warned = ("WARNING", "MetaTrader keeps", "skipped", "DegenView is not reachable")
        return "warn" if line.startswith(warned) else "msg"

    def open_log(self) -> None:
        path = gui.log_path()
        if not os.path.exists(path):
            gui.append_log(path, "log opened")
        try:
            if look.WINDOWS:
                os.startfile(path)  # type: ignore[attr-defined]
            else:
                webbrowser.open("file://" + path)
        except OSError as error:
            self.add(f"Could not open the log: {error}", "error")

    # -- settings -------------------------------------------------------------------------------

    def current(self) -> Dict[str, object]:
        return {"url": self.url.get(), "token": self.token.get(), "clock": self.clock.get(),
                "symbols": self.symbols.get(), "history": self.history.get(),
                "prefix": self.prefix.get(), "terminal": self.terminal.get()}

    def changed(self, save_soon: bool) -> None:
        if save_soon:
            if self.save_job is not None:
                self.root.after_cancel(self.save_job)
            self.save_job = self.root.after(700, self.save_now)
        self.render()

    def save_now(self) -> None:
        if self.save_job is not None:
            self.root.after_cancel(self.save_job)
            self.save_job = None
        try:
            gui.save(self.path, self.current())
        except OSError as error:
            self.add(f"Could not save settings: {error}", "error")

    def browse(self) -> None:
        start = os.environ.get("ProgramFiles", "C:\\Program Files") if look.WINDOWS else "/"
        chosen = filedialog.askopenfilename(
            parent=self.root, title="Choose terminal64.exe", initialdir=start,
            filetypes=[("MetaTrader 5", "terminal64.exe"), ("Programs", "*.exe")])
        if chosen:
            self.terminal.set(os.path.normpath(chosen))

    def toggle_advanced(self) -> None:
        px = self.look.px
        if self.advanced.get():
            self.advanced_card.pack(fill="x", pady=(px(4), 0), after=self.advanced_row)
            self.root.update_idletasks()
            before = self.root.winfo_height()
            self.fit_height()
            self.grown = self.root.winfo_height() - before
        else:
            self.advanced_card.pack_forget()
            if self.grown:
                self.root.geometry(f"{self.root.winfo_width()}x{self.root.winfo_height() - self.grown}")
                self.grown = 0

    # -- running --------------------------------------------------------------------------------

    def toggle(self) -> None:
        if self.worker is not None:
            self.stop()
        else:
            self.start()

    def start(self) -> None:
        if self.worker is not None or not self.token.get().strip():
            return
        self.save_now()
        self.applied = gui.to_settings(self.current())
        self.worker = gui.Worker(self.applied)
        self.restart_pending = False
        self.status.started()
        self.render()
        self.worker.begin()

    def stop(self) -> None:
        if self.worker is not None:
            self.worker.stop()
            self.status.stopping()
            self.render()

    def restart(self) -> None:
        self.restart_pending = True
        self.stop()

    def poll(self) -> None:
        worker = self.worker
        changed = False
        if worker is not None:
            while True:
                try:
                    kind, payload = worker.lines.get_nowait()
                except queue.Empty:
                    break
                changed = True
                if kind == "log":
                    self.add(payload, self.tag_of(payload))
                elif kind == "event":
                    self.status.event(*payload)
                else:
                    self.worker = None
                    self.applied = None
                    if payload:
                        self.add(payload, "error")
                    elif self.status.phase == "stopping":
                        self.add("Stopped")
                    self.status.finished(payload if self.status.phase != "stopping" else None)
                    if self.restart_pending:
                        self.restart_pending = False
                        self.start()
                    break
        if changed:
            self.render()
        self.root.after(100, self.poll)

    def close(self) -> None:
        self.save_now()
        worker = self.worker
        if worker is not None:
            worker.stop()
            worker.thread.join(3)
        self.root.destroy()

    # -- display scale ----------------------------------------------------------------------------

    def on_configure(self, event) -> None:
        if event.widget is not self.root:
            return
        look.close_menus()
        if not look.WINDOWS:
            return
        dpi = look.window_dpi(self.root)
        if abs(dpi - self.dpi) < 1:
            return
        # Moved to a monitor with another scale: draw everything again at its size.
        ratio = dpi / self.dpi
        self.dpi = dpi
        width, height = self.root.winfo_width(), self.root.winfo_height()
        self.look.rescale(dpi / 96)
        focus_token = self.root.focus_get() is getattr(self.token_field, "entry", None)
        self.page.destroy()
        self.build()
        self.root.minsize(self.look.px(540), self.look.px(540))
        self.root.geometry(f"{round(width * ratio)}x{round(height * ratio)}")
        look.set_window_icon(self.root, look.resource("DegenView.ico"), dpi)
        if focus_token:
            self.token_field.entry.focus_set()


class LogPanel(look.Card):
    """The log in a dark well: time stamps in gray, warnings in orange, problems in red. It can
    be selected and copied, and keeps to the newest line unless scrolled back."""

    def __init__(self, master: tk.Misc, L: look.Look) -> None:
        self.fill = look.well_fill(WINDOW)
        super().__init__(master, L, WINDOW, fill=self.fill, pad=(1, 1))
        px = L.px
        self.text = tk.Text(
            self.inner, bg=hexa(self.fill), fg=hexa(TEXT2), font=L.font("small"), bd=0,
            highlightthickness=0, wrap="word", state="disabled", cursor="arrow", takefocus=0,
            padx=px(12), pady=px(10), spacing1=px(2), spacing3=px(2), insertwidth=0,
            selectbackground=hexa(mix(self.fill, (255, 255, 255), 0.2)),
            selectforeground=hexa(TEXT),
            inactiveselectbackground=hexa(mix(self.fill, (255, 255, 255), 0.14)),
            tabs=(px(62),), height=5, width=1)
        indent = px(62)
        self.text.tag_configure("time", foreground=hexa(TEXT3))
        self.text.tag_configure("msg", foreground=hexa(TEXT2), lmargin2=indent)
        self.text.tag_configure("warn", foreground=hexa(ORANGE), lmargin2=indent)
        self.text.tag_configure("error", foreground=hexa(RED), lmargin2=indent)
        self.empty = tk.Label(self.inner, text="Nothing yet: what the bridge does shows here.",
                              font=L.font("small"), fg=hexa(TEXT3), bg=hexa(self.fill))
        self.bar = look.Scrollbar(self.inner, L, self.fill, self.text)
        self.text.configure(yscrollcommand=self.bar.set)
        self.bar.pack(side="right", fill="y", padx=(0, px(2)), pady=px(6))
        self.text.pack(side="left", fill="both", expand=True)
        self.empty.place(relx=0.5, rely=0.5, anchor="center")

    def add(self, stamp: str, text: str, tag: str) -> None:
        self.empty.place_forget()
        t = self.text
        following = t.yview()[1] >= 0.999
        t.configure(state="normal")
        t.insert("end", stamp + "\t", ("time",), text + "\n", (tag,))
        lines = int(t.index("end-1c").split(".")[0])
        if lines > MAX_LINES:
            t.delete("1.0", f"{lines - MAX_LINES}.0")
        t.configure(state="disabled")
        if following:
            t.see("end")
