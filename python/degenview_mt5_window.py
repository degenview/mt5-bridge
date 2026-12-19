"""The bridge's window: a status card with Start and Stop, the settings, and the activity log.

The model (settings file, worker, what each state says) is in degenview_mt5_gui; the controls
and their look in degenview_mt5_look. Settings save as they are entered; a running bridge keeps
the ones it started with and offers a restart when they change.
"""

from __future__ import annotations

import os
import queue
import threading
import time
import tkinter as tk
import webbrowser
from tkinter import filedialog
from typing import Dict, List, Optional, Tuple

import degenview_mt5 as core
import degenview_mt5_gui as gui
import degenview_mt5_look as look
import degenview_mt5_picker as picker
from degenview_mt5_look import CARD, GREEN, ORANGE, RED, TEXT, TEXT2, TEXT3, WINDOW, hexa, mix

TITLE = "DegenView MT5 Bridge"
APP_ID = "DegenView.MT5Bridge"   # groups the taskbar button under this app and its icon
WIDTH = 640          # points
MARGIN = 22          # points, round the page
PAGES = [("Activity", "activity"), ("Settings", "settings")]
LABEL_COLUMN = 140   # points
MAX_LINES = 2000
TONES = {"idle": TEXT3, "live": GREEN, "waiting": ORANGE, "failed": RED}


def run(path: str) -> None:
    look.prepare_process(APP_ID)
    root = tk.Tk(className="DegenViewMT5Bridge")
    root.withdraw()
    Window(root, path)
    root.mainloop()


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
        self.tab = tk.StringVar(root, "activity" if self.token.get().strip() else "settings")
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
        self.replies: "queue.Queue[tuple]" = queue.Queue()   # (callback, result) for Tk's thread
        self.listing: Optional[threading.Thread] = None
        self.picker: Optional[picker.SymbolPicker] = None
        self.dpi = look.window_dpi(root)
        self.look = look.Look(root, self.dpi / 96)
        self.top: Optional[tk.Frame] = None
        self.pages: Dict[str, tk.Widget] = {}

        root.title(TITLE)
        root.configure(bg=hexa(WINDOW))
        self.build()
        px = self.look.px
        root.update_idletasks()
        width = px(WIDTH)
        settings = self.pages["settings"].inner.winfo_reqheight()  # type: ignore[attr-defined]
        left, top, right, bottom = look.work_area(root)
        title_bar = px(40)   # the platform's, above the height given to Tk
        height = min(max(self.top.winfo_reqheight() + px(16) + settings, px(600)), px(760),
                     bottom - top - title_bar - px(16))
        x = left + max(0, (right - left - width) // 2)
        y = top + max(0, (bottom - top - height - title_bar) // 2)
        root.geometry(f"{width}x{height}+{x}+{y}")
        root.minsize(px(540), px(460))
        look.style_title_bar(root, WINDOW, TEXT, look.card_border(WINDOW))
        look.set_window_icon(root, look.resource("DegenView.ico"), self.dpi)
        root.deiconify()
        if look.WINDOWS:  # the icon again once the window is shown: Tk sets its own on mapping
            root.after(50, lambda: look.set_window_icon(root, look.resource("DegenView.ico"), self.dpi))

        for variable in (self.clock, self.symbols, self.history, self.url, self.prefix,
                         self.terminal):
            variable.trace_add("write", lambda *_: self.changed(save_soon=True))
        self.token.trace_add("write", lambda *_: self.changed(save_soon=False))
        self.tab.trace_add("write", lambda *_: self.show_page())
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
        margin = px(MARGIN)
        top = tk.Frame(root, bg=hexa(WINDOW))
        top.pack(fill="x", padx=margin, pady=(px(18), 0))
        self.top = top

        # The header: DegenView's icon, what this is, and the two pages.
        header = tk.Frame(top, bg=hexa(WINDOW))
        header.pack(fill="x")
        side = px(40)
        tile = look.plain_canvas(header, WINDOW, width=side, height=side)
        tile.pack(side="left")
        look.round_rect(tile, L, 0, 0, side, side, px(10), (0, 0, 0), WINDOW,
                        look.card_border(WINDOW))
        tile.create_image(side // 2, side // 2, image=L.mark(int(side * 0.36), TEXT, (0, 0, 0)))
        words = tk.Frame(header, bg=hexa(WINDOW))
        words.pack(side="left", fill="x", expand=True, padx=(px(12), 0))
        tk.Label(words, text="MT5 Bridge", font=L.font("title"), fg=hexa(TEXT), bg=hexa(WINDOW),
                 bd=0, padx=0, pady=0).pack(anchor="w")
        tk.Label(words, text="Sends MetaTrader 5 prices to DegenView", font=L.font("caption"),
                 fg=hexa(TEXT2), bg=hexa(WINDOW), bd=0, padx=0, pady=0).pack(anchor="w")
        tabs = look.Segmented(header, L, WINDOW, PAGES, self.tab)
        tabs.pack(side="right", padx=(0, -0))

        # The status card: what the bridge is doing, and Start or Stop.
        card = look.Card(top, L, WINDOW, pad=(16, 14))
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

        # What the user should act on, whichever page is showing.
        # Packed only while it holds a notice: an emptied frame would keep its last height.
        self.notices = tk.Frame(top, bg=hexa(WINDOW))
        self.shown_notices: Dict[str, look.Card] = {}

        # The activity page: the log.
        activity = tk.Frame(root, bg=hexa(WINDOW))
        self.log_panel = LogPanel(activity, L)
        self.log_panel.pack(fill="both", expand=True)
        footer = tk.Frame(activity, bg=hexa(WINDOW))
        footer.pack(fill="x", pady=(px(8), 0))
        look.Link(footer, L, WINDOW, "Open log file", self.open_log).pack(side="right")
        for stamp, text, tag in self.lines:
            self.log_panel.add(stamp, text, tag)

        # The settings page.
        page = look.ScrollPage(root, L, WINDOW, MARGIN)
        body = page.inner
        self.section(body, "Connection", first=True)
        connection = look.Card(body, L, WINDOW, pad=(16, 6))
        connection.pack(fill="x")
        self.token_field = look.Field(connection.inner, L, CARD, self.token, secret=True,
                                      placeholder="Paste the push token")
        self.row(connection.inner, "Push token", self.token_field,
                 "In DegenView: Settings \u25b8 Data Sources \u25b8 add a push source.")
        self.token_field.entry.bind("<FocusOut>", lambda _e: self.save_now(), add="+")
        self.token_field.entry.bind("<Return>", lambda _e: self.start())
        self.divider(connection.inner)
        self.row(connection.inner, "Broker clock",
                 look.Picker(connection.inner, L, CARD, self.clocks, self.clock))
        self.divider(connection.inner)
        self.row(connection.inner, "Symbols",
                 look.SymbolBox(connection.inner, L, CARD, self.symbols, gui.symbol_list,
                                "All of Market Watch", self.choose_symbols),
                 "Choose none to send everything in MetaTrader's Market Watch.")

        self.section(body, "Advanced")
        advanced = look.Card(body, L, WINDOW, pad=(16, 6))
        advanced.pack(fill="x")
        more = advanced.inner
        self.row(more, "History bars", look.Picker(more, L, CARD, gui.HISTORY, self.history),
                 "For each symbol. MetaTrader's Max bars in chart also limits it.")
        self.divider(more)
        self.row(more, "DegenView address", look.Field(more, L, CARD, self.url,
                                                       placeholder=core.DEFAULT_URL))
        self.divider(more)
        self.prefix_hint = self.row(more, "Name prefix",
                                    look.Field(more, L, CARD, self.prefix, placeholder="None"), " ")
        self.divider(more)
        self.row(more, "MetaTrader", look.Field(more, L, CARD, self.terminal,
                                                placeholder="Found on its own",
                                                action=("Browse\u2026", self.browse)),
                 "Only with several MetaTrader 5 installed: the terminal64.exe to use.")
        tk.Label(body, text=f"Version {core.__version__}", font=L.font("small"), fg=hexa(TEXT3),
                 bg=hexa(WINDOW), bd=0, padx=px(2)).pack(anchor="w", pady=(px(14), px(20)))
        # Tabbing into a field below the fold scrolls to it.
        # (on "all": a class binding with Focus in it would make every canvas take the focus)
        root.bind_all("<FocusIn>", lambda e: self.reveal(e.widget), add="+")

        self.pages = {"activity": activity, "settings": page}
        self.show_page()
        self.render()

    def reveal(self, widget) -> None:
        if not isinstance(widget, tk.Misc):
            return
        page = self.pages.get("settings")
        if page is not None and str(widget).startswith(str(page.inner)):
            page.show(widget)

    def show_page(self) -> None:
        px = self.look.px
        chosen = self.tab.get()
        for name, page in self.pages.items():
            if name != chosen:
                page.pack_forget()
        page = self.pages[chosen]
        if chosen == "activity":
            page.pack(fill="both", expand=True, padx=px(MARGIN), pady=(px(16), px(16)))
        else:
            page.pack(fill="both", expand=True, pady=(px(16), 0))

    def section(self, master: tk.Misc, title: str, first: bool = False) -> None:
        px = self.look.px
        tk.Label(master, text=title, font=self.look.font("strong"), fg=hexa(TEXT),
                 bg=hexa(WINDOW), bd=0, padx=px(2), pady=0).pack(
            anchor="w", pady=(0 if first else px(20), px(8)))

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
        self.render_prefix_hint()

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
        for key, (title, body) in wanted.items():
            if key in self.shown_notices:
                continue
            card = look.Card(self.notices, L, WINDOW, pad=(16, 12))
            inner = card.inner
            inner.columnconfigure(1, weight=1)
            dot = look.plain_canvas(inner, CARD, width=px(18), height=px(20))
            dot.create_image(px(9), px(10), image=L.dot(px(10), ORANGE, CARD))
            dot.grid(row=0, column=0, sticky="nw", padx=(0, px(10)))
            look.WrapLabel(inner, text=title, font=L.font("strong"), fg=hexa(TEXT), bg=hexa(CARD),
                           bd=0, padx=0, pady=0).grid(row=0, column=1, sticky="ew")
            look.WrapLabel(inner, text=body, font=L.font("caption"), fg=hexa(TEXT2), bg=hexa(CARD),
                           bd=0, padx=0, pady=0).grid(row=1, column=1, sticky="ew", pady=(px(3), 0))
            card.pack(fill="x", pady=(px(10), 0))   # once filled, so it never shows empty
            self.shown_notices[key] = card
        if self.shown_notices and not self.notices.winfo_manager():
            self.notices.pack(fill="x")
        elif not self.shown_notices and self.notices.winfo_manager():
            self.notices.pack_forget()


    def render_prefix_hint(self) -> None:
        try:
            code = core.dv_code("EURUSD", self.prefix.get().strip())
            self.prefix_hint.configure(text=f"Put before each name: EURUSD is charted as "
                                            f"CUSTOM:{code}.", fg=hexa(TEXT2))
        except ValueError:
            self.prefix_hint.configure(text="Letters, digits and _ only.", fg=hexa(RED))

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

    # -- running --------------------------------------------------------------------------------

    def toggle(self) -> None:
        if self.worker is not None:
            self.stop()
        else:
            self.start()

    def start(self) -> None:
        if self.worker is not None or not self.token.get().strip():
            return
        if self.listing is not None and self.listing.is_alive():
            # The picker's own connection to MetaTrader is still open: start once it closes.
            self.root.after(200, self.start)
            return
        self.save_now()
        self.applied = gui.to_settings(self.current())
        self.worker = gui.Worker(self.applied)
        self.restart_pending = False
        self.status.started()
        self.tab.set("activity")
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

    # -- choosing symbols -------------------------------------------------------------------------

    def choose_symbols(self) -> None:
        if self.picker is not None:
            return
        self.picker = picker.SymbolPicker(self.root, self.look, gui.symbol_list(self.symbols.get()),
                                          self.list_symbols, self.chosen_symbols)

    def chosen_symbols(self, names: Optional[List[str]]) -> None:
        self.picker = None
        if names is None or names == gui.symbol_list(self.symbols.get()):
            return
        self.symbols.set(gui.symbol_text(names))
        self.save_now()
        if self.worker is not None and self.status.phase != "stopping":
            self.add("New symbols chosen: starting again with them")
            self.restart()

    def list_symbols(self, reply) -> None:
        """The terminal's symbols for the picker, to `reply` on Tk's thread. A running bridge
        is asked, as it holds the terminal; otherwise a connection is opened just for this."""
        def answer(result) -> None:
            self.replies.put((reply, result))

        worker = self.worker
        if worker is not None and self.status.phase != "stopping":
            def from_worker(result) -> None:
                if isinstance(result, core.BridgeError) and str(result) == "stopped":
                    self.replies.put((lambda _r: self.list_symbols(reply), None))
                else:
                    answer(result)
            worker.ask(lambda terminal: terminal.all_symbols(), from_worker)
            return
        if self.listing is not None and self.listing.is_alive():
            self.root.after(300, lambda: self.list_symbols(reply))
            return
        path = gui.to_settings(self.current()).terminal_path

        def work() -> None:
            try:
                answer(core.list_symbols(path))
            except Exception as error:
                answer(error)
        self.listing = threading.Thread(target=work, daemon=True)
        self.listing.start()

    def poll(self) -> None:
        while True:
            try:
                callback, result = self.replies.get_nowait()
            except queue.Empty:
                break
            callback(result)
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
        for widget in [self.top, *self.pages.values()]:
            widget.destroy()
        self.build()
        self.root.minsize(self.look.px(540), self.look.px(460))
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
        # Keeps to the newest line until scrolled back. Read from what is on screen: Tk works
        # out the heights of wrapped lines in the background, so yview's fractions are guesses.
        self.follow = True
        self.text.bind("<Map>", lambda _e: self.follow and self.text.see("end"))

    def add(self, stamp: str, text: str, tag: str) -> None:
        self.empty.place_forget()
        t = self.text
        if t.winfo_ismapped():
            self.follow = t.dlineinfo("end-1c") is not None
        t.configure(state="normal")
        t.insert("end", stamp + "\t", ("time",), text + "\n", (tag,))
        lines = int(t.index("end-1c").split(".")[0])
        if lines > MAX_LINES:
            t.delete("1.0", f"{lines - MAX_LINES}.0")
        t.configure(state="disabled")
        if self.follow:
            t.see("end")
