"""The symbol picker: every symbol the terminal knows, by group, to tick the ones to send.

A search filters by name and description; a group's box ticks what the search shows of it.
Only the rows in view are drawn, so a broker's thousands of symbols open and filter at once.
Keyboard: the search has the focus; Down goes into the list, where Up/Down/Page/Home/End move,
Space ticks, Return is OK and Escape is Cancel (with a search typed, Escape first clears it).
"""

from __future__ import annotations

import bisect
import tkinter as tk
from typing import Callable, List, Optional, Tuple, Union

import degenview_mt5 as core
import degenview_mt5_gui as gui
import degenview_mt5_look as look
from degenview_mt5_look import CARD, TEXT, TEXT2, TEXT3, WHITE, WINDOW, hexa, mix

Loader = Callable[[Callable[[Union[List[core.SymbolInfo], Exception]], None]], None]


class SymbolPicker(tk.Toplevel):
    """Modal. `load(reply)` asks for the terminal's symbols and calls `reply` on Tk's thread
    with them or an exception; `done(names)` gets the chosen names on OK, None on Cancel."""

    def __init__(self, root: tk.Tk, L: look.Look, chosen: List[str], load: Loader,
                 done: Callable[[Optional[List[str]]], None]) -> None:
        super().__init__(root, bg=hexa(WINDOW))
        self.withdraw()
        self.title("Choose symbols")
        self.transient(root)
        self.L, self.load, self.done = L, load, done
        self.initial = list(chosen)
        self.choice: Optional[gui.SymbolChoice] = None
        self.problem: Optional[str] = None
        self.rows: List[Tuple[str, str, Optional[core.SymbolInfo]]] = []
        self.tops: List[int] = []
        self.height_total = 0
        self.cursor = 0
        self.hover: Optional[int] = None
        self.closed = False
        px = L.px

        page = tk.Frame(self, bg=hexa(WINDOW))
        page.pack(fill="both", expand=True, padx=px(20), pady=px(18))
        tk.Label(page, text="Tick the symbols to send. With none ticked, everything in "
                 "MetaTrader's Market Watch is sent.", font=L.font("caption"), fg=hexa(TEXT2),
                 bg=hexa(WINDOW), bd=0, padx=0, pady=0, justify="left").pack(anchor="w")
        self.query = tk.StringVar(self)
        self.search = look.Field(page, L, WINDOW, self.query,
                                 placeholder="Search by name or description")
        self.search.pack(fill="x", pady=(px(10), px(10)))

        footer = tk.Frame(page, bg=hexa(WINDOW))
        footer.pack(side="bottom", fill="x", pady=(px(12), 0))
        self.ok = look.Button(footer, L, WINDOW, "OK", self.accept, primary=True)
        self.ok.pack(side="right")
        look.Button(footer, L, WINDOW, "Cancel", self.cancel, primary=False).pack(
            side="right", padx=(0, px(4)))
        self.count = tk.Label(footer, font=L.font("caption"), fg=hexa(TEXT2), bg=hexa(WINDOW),
                              bd=0, padx=px(2))
        self.count.pack(side="left")
        self.clear = look.Link(footer, L, WINDOW, "Clear", self.clear_all)

        card = look.Card(page, L, WINDOW, fill=CARD, pad=(1, 1))
        card.pack(fill="both", expand=True)
        self.list = look.plain_canvas(card.inner, CARD, takefocus=1,
                                      yscrollincrement=px(32))
        self.bar = look.Scrollbar(card.inner, L, CARD, self.list)
        self.list.configure(yscrollcommand=self._scrolled)
        self.bar.pack(side="right", fill="y", padx=(0, px(2)), pady=px(6))
        self.list.pack(side="left", fill="both", expand=True)
        self.message = tk.Frame(self.list, bg=hexa(CARD))
        self.busy = look.Busy(self.message, L, CARD, size=20)
        self.message_text = tk.Label(self.message, font=L.font("caption"), fg=hexa(TEXT2),
                                     bg=hexa(CARD), justify="center")
        self.retry = look.Link(self.message, L, CARD, "Try again", self.reload)

        self.list.bind("<Configure>", lambda _e: self.layout())
        self.list.bind("<Motion>", self._motion)
        self.list.bind("<Leave>", lambda _e: self._set_hover(None))
        self.list.bind("<ButtonRelease-1>", self._click)
        self.list.bind("<FocusIn>", lambda _e: self.draw())
        self.list.bind("<FocusOut>", lambda _e: self.draw())
        for key, step in (("<Up>", -1), ("<Down>", 1)):
            self.list.bind(key, lambda _e, step=step: self.move(step) or "break")
        self.list.bind("<Prior>", lambda _e: self.move(-self._page()) or "break")
        self.list.bind("<Next>", lambda _e: self.move(self._page()) or "break")
        self.list.bind("<Home>", lambda _e: self.move(-len(self.rows)) or "break")
        self.list.bind("<End>", lambda _e: self.move(len(self.rows)) or "break")
        self.list.bind("<space>", lambda _e: self.activate(self.cursor) or "break")
        self.list.bind("<Return>", lambda _e: self.accept() or "break")
        self.list.bind("<Escape>", self._escape)
        self.list.bind("<Key>", self._typed)
        entry = self.search.entry
        entry.bind("<Down>", lambda _e: self.enter_list() or "break")
        entry.bind("<Return>", lambda _e: self.accept() or "break")
        entry.bind("<Escape>", self._escape)
        self.bind("<MouseWheel>", lambda e: self._wheel(-1 if e.delta > 0 else 1))
        self.bind("<Button-4>", lambda _e: self._wheel(-1))
        self.bind("<Button-5>", lambda _e: self._wheel(1))
        self.query.trace_add("write", lambda *_: self.filter())
        self.protocol("WM_DELETE_WINDOW", self.cancel)

        width, height = px(560), px(640)
        left, top, right, bottom = look.work_area(root)
        height = min(height, bottom - top - px(80))
        x = root.winfo_rootx() + (root.winfo_width() - width) // 2
        y = root.winfo_rooty() + max(0, (root.winfo_height() - height) // 3)
        x = max(left, min(x, right - width))
        y = max(top, min(y, bottom - height - px(40)))
        self.geometry(f"{width}x{height}+{x}+{y}")
        self.minsize(px(420), px(380))
        self.update_idletasks()
        look.style_title_bar(self, WINDOW, TEXT, look.card_border(WINDOW))
        self.deiconify()
        self.grab_set()
        entry.focus_set()
        self.render_count()
        self.reload()

    # -- the list -------------------------------------------------------------------------------

    def reload(self) -> None:
        self.problem = None
        self.show_message("Asking MetaTrader for its symbols\u2026", busy=True)
        self.load(self.loaded)

    def loaded(self, result) -> None:
        if self.closed:
            return
        if isinstance(result, Exception):
            self.problem = str(result)
            self.show_message(f"MetaTrader did not list its symbols.\n{result}", retry=True)
            # The names already chosen can still be kept, unticked or added to.
            self.choice = gui.SymbolChoice([], self.chosen_now())
        else:
            self.choice = gui.SymbolChoice(result, self.chosen_now())
            self.show_message(None)
        self.filter()

    def chosen_now(self) -> List[str]:
        return self.choice.result() if self.choice is not None else self.initial

    def show_message(self, text: Optional[str], busy: bool = False, retry: bool = False) -> None:
        for widget in (self.busy, self.message_text, self.retry):
            widget.pack_forget()
        self.busy.stop()
        if text is None:
            self.list.delete("message")
            return
        if busy:
            self.busy.pack(pady=(0, self.L.px(8)))
            self.busy.start()
        self.message_text.configure(text=text)
        self.message_text.pack()
        if retry:
            self.retry.pack(pady=(self.L.px(6), 0))
        self.layout()

    def filter(self) -> None:
        if self.choice is None:
            return
        query = self.query.get().strip()
        self.choice.filter(query)
        rows = list(self.choice.rows)
        if query and not self.choice.listed(query):
            rows.insert(0, ("add", query, None))
        self.rows = rows
        px = self.L.px
        tops, y = [], 0
        for index, (kind, _, _) in enumerate(rows):
            if kind == "group" and index > 0:
                y += px(10)
            tops.append(y)
            y += px(34) if kind != "symbol" else px(30)
        self.tops, self.height_total = tops, y + px(6)
        self.cursor = min(self.cursor, max(0, len(rows) - 1))
        self.list.yview_moveto(0)
        if not rows and not self.problem:
            self.show_message(f"Nothing matches \u201c{query}\u201d." if query else
                              "MetaTrader lists no symbols.")
        elif rows and not self.problem:
            self.show_message(None)
        self.layout()
        self.render_count()

    def layout(self) -> None:
        width = self.list.winfo_width()
        self.list.configure(scrollregion=(0, 0, width, max(self.height_total,
                                                            self.list.winfo_height())))
        if self.message_text.winfo_manager() or self.busy.winfo_manager():
            self.list.delete("message")
            self.message_text.configure(wraplength=max(1, width - self.L.px(60)))
            top = (self.height_total + self.L.px(24)) if self.rows else self.list.winfo_height() // 3
            self.list.create_window(width // 2, top, window=self.message, anchor="n",
                                    width=max(1, width - self.L.px(40)), tags="message")
        self.draw()

    def _scrolled(self, first: str, last: str) -> None:
        self.bar.set(first, last)
        self.draw()

    def row_at(self, y: float) -> Optional[int]:
        index = bisect.bisect_right(self.tops, y) - 1
        if 0 <= index < len(self.rows):
            kind = self.rows[index][0]
            bottom = self.tops[index] + (self.L.px(34) if kind != "symbol" else self.L.px(30))
            if y < bottom:
                return index
        return None

    def draw(self) -> None:
        c, L, px = self.list, self.L, self.L.px
        c.delete("row")
        if self.choice is None or not self.rows:
            return
        width = c.winfo_width()
        view_top = c.canvasy(0)
        view_bottom = view_top + c.winfo_height()
        first = max(0, bisect.bisect_right(self.tops, view_top) - 1)
        focused = self.focus_get() is c
        name_font, detail_font = L.font("body"), L.font("detail")
        name_column = px(170)
        for index in range(first, len(self.rows)):
            top = self.tops[index]
            if top > view_bottom:
                break
            kind, group, info = self.rows[index]
            height = px(34) if kind != "symbol" else px(30)
            plate = CARD
            if (focused and index == self.cursor) or index == self.hover:
                plate = mix(CARD, WHITE, (28 if focused and index == self.cursor else 16) / 255)
                look.round_rect(c, L, px(5), top, width - px(5), top + height, px(6), plate, CARD,
                                tag="row")
            middle = top + height // 2
            if kind == "add":
                c.create_text(px(16), middle, anchor="w", font=name_font, fill=hexa(TEXT),
                              text=f"+  Add \u201c{group}\u201d", tags="row")
                c.create_text(width - px(16), middle, anchor="e", font=detail_font,
                              fill=hexa(TEXT2), text="a name MetaTrader does not list",
                              tags="row")
                continue
            if kind == "group":
                state = self.choice.state(group)
                c.create_image(px(16), middle, anchor="w", image=L.checkbox(state, plate),
                               tags="row")
                c.create_text(px(44), middle, anchor="w", font=L.font("strong"), fill=hexa(TEXT),
                              text=group, tags="row")
                names = self.choice.shown(group)
                picked = sum(1 for name in names if name in self.choice.chosen)
                count = f"{picked:,} of {len(names):,}" if picked else f"{len(names):,}"
                c.create_text(width - px(16), middle, anchor="e", font=detail_font,
                              fill=hexa(TEXT2 if picked else TEXT3), text=count, tags="row")
                continue
            assert info is not None
            state = "all" if info.name in self.choice.chosen else "none"
            c.create_image(px(28), middle, anchor="w", image=L.checkbox(state, plate), tags="row")
            name = look.fit_text(name_font, info.name, name_column - px(10))
            c.create_text(px(56), middle, anchor="w", font=name_font, fill=hexa(TEXT),
                          text=name, tags="row")
            if info.description:
                room = width - px(56) - name_column - px(16)
                c.create_text(px(56) + name_column, middle, anchor="w", font=detail_font,
                              fill=hexa(TEXT2), tags="row",
                              text=look.fit_text(detail_font, info.description, room))

    # -- acting -----------------------------------------------------------------------------------

    def activate(self, index: int) -> None:
        if self.choice is None or not 0 <= index < len(self.rows):
            return
        kind, group, info = self.rows[index]
        if kind == "add":
            self.choice.add(group)
            self.query.set("")
            return
        if kind == "group":
            self.choice.toggle_group(group)
        elif info is not None:
            self.choice.toggle(info.name)
        self.draw()
        self.render_count()

    def _motion(self, event) -> None:
        self._set_hover(self.row_at(self.list.canvasy(event.y)))

    def _set_hover(self, index: Optional[int]) -> None:
        if index != self.hover:
            self.hover = index
            self.draw()

    def _click(self, event) -> None:
        index = self.row_at(self.list.canvasy(event.y))
        if index is not None:
            self.cursor = index
            self.activate(index)

    def _wheel(self, units: int) -> None:
        if self.height_total > self.list.winfo_height():
            self.list.yview_scroll(units * 3, "units")

    def _page(self) -> int:
        return max(1, self.list.winfo_height() // self.L.px(30) - 1)

    def enter_list(self) -> None:
        if self.rows:
            self.cursor = 0
            self.list.focus_set()
            self.reveal()

    def move(self, step: int) -> None:
        if not self.rows:
            return
        if self.cursor + step < 0 and step == -1:
            self.search.entry.focus_set()
            self.draw()
            return
        self.cursor = max(0, min(len(self.rows) - 1, self.cursor + step))
        self.reveal()

    def reveal(self) -> None:
        top = self.tops[self.cursor]
        bottom = top + self.L.px(34)
        view_top = self.list.canvasy(0)
        view_height = self.list.winfo_height()
        total = max(self.height_total, view_height)
        if top < view_top:
            self.list.yview_moveto(max(0, top - self.L.px(6)) / total)
        elif bottom > view_top + view_height:
            self.list.yview_moveto((bottom + self.L.px(6) - view_height) / total)
        self.draw()

    def _typed(self, event) -> Optional[str]:
        if event.char and event.char.isprintable() and event.char != " ":
            entry = self.search.entry
            entry.focus_set()
            entry.insert("end", event.char)
            return "break"
        return None

    def _escape(self, _event) -> str:
        """Escape clears the search first (back in it), then cancels."""
        if self.query.get():
            self.query.set("")
            self.search.entry.focus_set()
        else:
            self.cancel()
        return "break"

    def clear_all(self) -> None:
        if self.choice is not None:
            self.choice.chosen.clear()
            self.draw()
        self.render_count()

    def render_count(self) -> None:
        count = len(self.choice.chosen) if self.choice is not None else len(self.initial)
        self.count.configure(text=gui.plural(count, "symbol", "symbols") + " ticked" if count
                             else "None ticked: all of Market Watch")
        if count and not self.clear.winfo_manager():
            self.clear.pack(side="left", padx=(self.L.px(8), 0))
        elif not count:
            self.clear.pack_forget()

    def accept(self) -> None:
        self.finish(self.chosen_now())

    def cancel(self) -> None:
        self.finish(None)

    def finish(self, names: Optional[List[str]]) -> None:
        if self.closed:
            return
        self.closed = True
        self.busy.stop()
        self.grab_release()
        self.destroy()
        self.done(names)
