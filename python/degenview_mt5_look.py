"""The look of the bridge's window: DegenView's dark palette and controls drawn on Tk canvases.

DegenView is flat: faint fills, hairlines, no gradients or shadows, neutral controls (never blue)
and colour only for state. Tk's own widgets cannot look like that, and its canvas draws no smooth
edges on Windows, so rounded corners, dots and icons are painted here into small images, already
blended over the colour behind them. Everything is measured in points times `Look.scale`, the
window's DPI over 96, so the window is sharp at any display scale.

Standard library only: this ships inside DegenViewMT5Bridge.exe.
"""

from __future__ import annotations

import math
import os
import sys
import time
import tkinter as tk
import tkinter.font as tkfont
from typing import Callable, Dict, List, Optional, Sequence, Tuple

RGB = Tuple[int, int, int]


def mix(a: RGB, b: RGB, amount: float) -> RGB:
    return (round(a[0] + (b[0] - a[0]) * amount), round(a[1] + (b[1] - a[1]) * amount),
            round(a[2] + (b[2] - a[2]) * amount))


def hexa(colour: RGB) -> str:
    return "#%02x%02x%02x" % colour


# DegenView's dark palette (src/ui/theme): the window, the ink every faint fill is made of, text.
WHITE: RGB = (255, 255, 255)
WINDOW: RGB = (18, 22, 25)
TEXT: RGB = (235, 235, 240)
TEXT2: RGB = (152, 152, 157)
TEXT3: RGB = (98, 98, 102)
EDITOR: RGB = (14, 19, 21)
GREEN: RGB = (23, 201, 114)
RED: RGB = (245, 72, 76)
ORANGE: RGB = (255, 159, 10)


def card_fill(behind: RGB, hovered: bool = False) -> RGB:
    return mix(behind, WHITE, (15 if hovered else 11) / 255)


def card_border(behind: RGB, hovered: bool = False) -> RGB:
    return mix(behind, WHITE, (40 if hovered else 30) / 255)


CARD: RGB = card_fill(WINDOW)
MENU: RGB = (30, 35, 38)


def well_fill(behind: RGB) -> RGB:
    """A text field or picker: darker than the card it sits on."""
    return mix(behind, EDITOR, 0.7)


def well_border(behind: RGB, hovered: bool = False, focused: bool = False) -> RGB:
    if focused:
        return mix(behind, TEXT, 0.55)
    return mix(behind, TEXT, 0.22 if hovered else 0.15)


def ring(behind: RGB) -> RGB:
    """The focus ring: the ink colour, never blue."""
    return mix(behind, WHITE, 80 / 255)


# ---------------------------------------------------------------------------------------------
# Windows: DPI, title bar, icons
# ---------------------------------------------------------------------------------------------

WINDOWS = sys.platform == "win32"


def prepare_process(app_id: str) -> None:
    """Before the first window: draw at the monitor's real DPI instead of being stretched (blurry),
    and group the taskbar button under this app's own id and icon, not Python's."""
    if not WINDOWS:
        return
    import ctypes
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(ctypes.c_wchar_p(app_id))
    except Exception:
        pass
    try:  # Windows 10 1703+: per monitor, version 2
        if ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except Exception:
        pass
    try:  # Windows 8.1+: per monitor
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def _hwnd(widget: tk.Misc) -> int:
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetAncestor.restype = wintypes.HWND
    return user32.GetAncestor(widget.winfo_id(), 2) or widget.winfo_id()  # GA_ROOT


def window_dpi(widget: tk.Misc) -> float:
    if WINDOWS:
        try:
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.windll.user32
            user32.GetDpiForWindow.argtypes = [wintypes.HWND]
            user32.GetDpiForWindow.restype = wintypes.UINT
            dpi = user32.GetDpiForWindow(_hwnd(widget))
            if dpi:
                return float(dpi)
        except Exception:
            pass
    return float(widget.winfo_fpixels("1i"))


def work_area(widget: tk.Misc) -> Tuple[int, int, int, int]:
    """The screen less the taskbar, in pixels: left, top, right, bottom."""
    if WINDOWS:
        try:
            import ctypes
            from ctypes import wintypes
            rect = wintypes.RECT()
            if ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(rect), 0):
                return rect.left, rect.top, rect.right, rect.bottom   # SPI_GETWORKAREA
        except Exception:
            pass
    return 0, 0, widget.winfo_screenwidth(), widget.winfo_screenheight()


def _dwm(hwnd: int, attribute: int, value: int) -> bool:
    import ctypes
    from ctypes import wintypes
    data = ctypes.c_int(value)
    dwmapi = ctypes.windll.dwmapi
    dwmapi.DwmSetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p,
                                             wintypes.DWORD]
    return dwmapi.DwmSetWindowAttribute(hwnd, attribute, ctypes.byref(data), 4) == 0


def _colorref(colour: RGB) -> int:
    return colour[0] | colour[1] << 8 | colour[2] << 16


def windows_11() -> bool:
    return WINDOWS and sys.getwindowsversion().build >= 22000


def style_title_bar(widget: tk.Misc, caption: RGB, text: RGB, border: RGB) -> None:
    """A dark title bar on a dark window. Windows 11 also takes the window's own colours for the
    caption, its text and the border, so the bar and the page read as one surface."""
    if not WINDOWS:
        return
    try:
        hwnd = _hwnd(widget)
        if not _dwm(hwnd, 20, 1):   # DWMWA_USE_IMMERSIVE_DARK_MODE
            _dwm(hwnd, 19, 1)       # its number before Windows 10 20H1
        if windows_11():
            _dwm(hwnd, 35, _colorref(caption))   # DWMWA_CAPTION_COLOR
            _dwm(hwnd, 36, _colorref(text))      # DWMWA_TEXT_COLOR
            _dwm(hwnd, 34, _colorref(border))    # DWMWA_BORDER_COLOR
    except Exception:
        pass


def round_popup(widget: tk.Misc, border: RGB) -> bool:
    """Windows 11 rounds a pop-up's corners and draws its edge; False where it cannot."""
    if not windows_11():
        return False
    try:
        hwnd = _hwnd(widget)
        ok = _dwm(hwnd, 33, 3)      # DWMWA_WINDOW_CORNER_PREFERENCE: DWMWCP_ROUNDSMALL
        _dwm(hwnd, 34, _colorref(border))
        return ok
    except Exception:
        return False


def resource(name: str) -> str:
    """A file shipped beside this module, or unpacked from the exe (PyInstaller --add-data)."""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, "assets", name)


def set_window_icon(root: tk.Tk, ico: str, dpi: float) -> None:
    """The DegenView icon in the title bar and on the taskbar, each at the size this DPI wants
    (Tk's own `iconbitmap` takes one size and stretches it)."""
    if WINDOWS and os.path.exists(ico):
        try:
            root.iconbitmap(default=ico)
        except tk.TclError:
            pass
        try:
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.windll.user32
            user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
                                          ctypes.c_int, ctypes.c_int, wintypes.UINT]
            user32.LoadImageW.restype = wintypes.HANDLE
            user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                            wintypes.LPARAM]
            user32.SendMessageW.restype = ctypes.c_ssize_t
            try:
                user32.GetSystemMetricsForDpi.argtypes = [ctypes.c_int, wintypes.UINT]
                small = user32.GetSystemMetricsForDpi(49, int(dpi))  # SM_CXSMICON
                big = user32.GetSystemMetricsForDpi(11, int(dpi))    # SM_CXICON
            except Exception:
                small, big = round(16 * dpi / 96), round(32 * dpi / 96)
            hwnd = _hwnd(root)
            for which, size in ((0, small), (1, big)):  # ICON_SMALL, ICON_BIG
                handle = user32.LoadImageW(None, ico, 1, size, size, 0x10)  # IMAGE_ICON, FROMFILE
                if handle:
                    user32.SendMessageW(hwnd, 0x80, which, handle)  # WM_SETICON
        except Exception:
            pass
        return
    try:  # elsewhere (a preview on Linux): the mark on a dark square
        image = mark_image(root, 64, 64, TEXT, (24, 24, 24), 0.62)
        root.iconphoto(True, image)
        root._dv_icon = image  # type: ignore[attr-defined]
    except tk.TclError:
        pass


# ---------------------------------------------------------------------------------------------
# Painting into images
# ---------------------------------------------------------------------------------------------


def photo(master: tk.Misc, rows: Sequence[Sequence[RGB]]) -> tk.PhotoImage:
    height = len(rows)
    width = len(rows[0]) if height else 0
    image = tk.PhotoImage(master=master, width=max(width, 1), height=max(height, 1))
    if width and height:
        image.put(" ".join("{" + " ".join(hexa(c) for c in row) + "}" for row in rows))
    return image


def _corner_rows(radius: int, fill: RGB, stroke: Optional[RGB], width: float, behind: RGB,
                 ) -> List[List[RGB]]:
    """The top-left corner of a rounded rectangle, `radius` pixels square, four by four samples
    a pixel: the fill, a `width` hairline round it, and `behind` outside it."""
    n = 4
    rows = []
    for j in range(radius):
        row = []
        for i in range(radius):
            total = [0.0, 0.0, 0.0]
            for a in range(n):
                for b in range(n):
                    d = math.hypot(radius - (i + (a + 0.5) / n), radius - (j + (b + 0.5) / n))
                    colour = behind if d > radius else (
                        stroke if stroke is not None and d > radius - width else fill)
                    total[0] += colour[0]
                    total[1] += colour[1]
                    total[2] += colour[2]
            row.append((round(total[0] / n / n), round(total[1] / n / n), round(total[2] / n / n)))
        rows.append(row)
    return rows


def _segment_distance(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    dx, dy = bx - ax, by - ay
    length = dx * dx + dy * dy
    t = 0.0 if length == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


# Icons as strokes in a unit square: lists of polylines, and circles (x, y, r) as rings.
def _eye_lid(top: bool) -> List[Tuple[float, float]]:
    sign = -1 if top else 1
    return [(0.1 + 0.8 * k / 16, 0.5 + sign * 0.27 * math.sin(math.pi * k / 16)) for k in range(17)]


ICONS: Dict[str, Tuple[List[List[Tuple[float, float]]], List[Tuple[float, float, float]]]] = {
    "chevron-down": ([[(0.28, 0.4), (0.5, 0.62), (0.72, 0.4)]], []),
    "check": ([[(0.2, 0.53), (0.4, 0.73), (0.8, 0.29)]], []),
    "eye": ([_eye_lid(True), _eye_lid(False)], [(0.5, 0.5, 0.12)]),
    "eye-off": ([_eye_lid(True), _eye_lid(False), [(0.16, 0.16), (0.84, 0.84)]], [(0.5, 0.5, 0.12)]),
}


class Look:
    """Scale, fonts and a cache of painted images for one window."""

    def __init__(self, root: tk.Tk, scale: float) -> None:
        self.root = root
        self.scale = scale
        self.images: Dict[tuple, object] = {}
        families = set(tkfont.families(root))

        def first(*names: str) -> Optional[str]:
            return next((name for name in names if name in families), None)

        body = first("Segoe UI Variable Text", "Segoe UI", "Inter", "Cantarell", "Noto Sans",
                     "DejaVu Sans") or "TkDefaultFont"
        semibold = first("Segoe UI Variable Text Semibold", "Segoe UI Semibold")
        display = first("Segoe UI Variable Display Semibold", "Segoe UI Semibold")
        heavy = (semibold, "normal") if semibold else (body, "bold")
        title = (display, "normal") if display else heavy
        # name: (family, weight, size in points of 1/96 inch, underline)
        self.specs = {
            "title": (title[0], title[1], 20, False),
            "status": (title[0], title[1], 15, False),
            "body": (body, "normal", 13, False),
            "strong": (heavy[0], heavy[1], 13, False),
            "button": (heavy[0], heavy[1], 13, False),
            "caption": (body, "normal", 12, False),
            "link": (body, "normal", 12, True),
            "small": (body, "normal", 12, False),
            "detail": (body, "normal", 12, False),
        }
        self.fonts: Dict[str, tkfont.Font] = {}
        for name, (family, weight, size, underline) in self.specs.items():
            self.fonts[name] = tkfont.Font(root=root, family=family, weight=weight,
                                           size=-self.px(size), underline=underline)

    def px(self, points: float) -> int:
        return int(round(points * self.scale))

    def line(self) -> int:
        """A hairline: one pixel, two from a scale of 175 %."""
        return max(1, int(self.scale + 0.25))

    def font(self, name: str) -> tkfont.Font:
        return self.fonts[name]

    def rescale(self, scale: float) -> None:
        self.scale = scale
        self.images.clear()
        for name, (_, _, size, _) in self.specs.items():
            self.fonts[name].configure(size=-self.px(size))

    # -- images ---------------------------------------------------------------------------

    def corners(self, radius: int, fill: RGB, stroke: Optional[RGB], width: int, behind: RGB):
        key = ("corners", radius, fill, stroke, width, behind)
        if key not in self.images:
            rows = _corner_rows(radius, fill, stroke, width, behind)
            self.images[key] = (
                photo(self.root, rows),
                photo(self.root, [row[::-1] for row in rows]),
                photo(self.root, rows[::-1]),
                photo(self.root, [row[::-1] for row in rows[::-1]]),
            )
        return self.images[key]

    def dot(self, diameter: int, colour: RGB, behind: RGB) -> tk.PhotoImage:
        key = ("dot", diameter, colour, behind)
        if key not in self.images:
            r = diameter / 2
            n = 4
            rows = []
            for j in range(diameter):
                row = []
                for i in range(diameter):
                    inside = sum(1 for a in range(n) for b in range(n)
                                 if math.hypot(i + (a + 0.5) / n - r, j + (b + 0.5) / n - r) <= r)
                    row.append(mix(behind, colour, inside / (n * n)))
                rows.append(row)
            self.images[key] = photo(self.root, rows)
        return self.images[key]  # type: ignore[return-value]

    def icon(self, name: str, size: int, colour: RGB, behind: RGB) -> tk.PhotoImage:
        key = ("icon", name, size, colour, behind)
        if key not in self.images:
            lines, rings = ICONS[name]
            stroke = max(1.2, 1.5 * self.scale)
            segments = [(a[0] * size, a[1] * size, b[0] * size, b[1] * size)
                        for line in lines for a, b in zip(line, line[1:])]
            rows = []
            for j in range(size):
                row = []
                for i in range(size):
                    x, y = i + 0.5, j + 0.5
                    d = min([_segment_distance(x, y, *s) for s in segments]
                            + [abs(math.hypot(x - cx * size, y - cy * size) - r * size)
                               for cx, cy, r in rings])
                    row.append(mix(behind, colour, max(0.0, min(1.0, stroke / 2 + 0.5 - d))))
                rows.append(row)
            self.images[key] = photo(self.root, rows)
        return self.images[key]  # type: ignore[return-value]

    def checkbox(self, state: str, behind: RGB) -> tk.PhotoImage:
        """A 16 pt box: `none` an empty well, `all` a light plate with a check, `some` with a
        dash. Neutral, like every control."""
        key = ("checkbox", state, behind)
        if key not in self.images:
            size = self.px(16)
            radius = self.px(4)
            line = max(1.2, 1.5 * self.scale)
            on = state != "none"
            fill = TEXT if on else well_fill(behind)
            edge = TEXT if on else well_border(behind, True)
            mark_colour = (22, 22, 22)
            marks = {"all": [(0.27, 0.52), (0.44, 0.69), (0.74, 0.34)],
                     "some": [(0.3, 0.5), (0.7, 0.5)]}.get(state, [])
            segments = [(a[0] * size, a[1] * size, b[0] * size, b[1] * size)
                        for a, b in zip(marks, marks[1:])]
            n = 4
            rows = []
            for j in range(size):
                row = []
                for i in range(size):
                    total = [0.0, 0.0, 0.0]
                    for a in range(n):
                        for b in range(n):
                            x, y = i + (a + 0.5) / n, j + (b + 0.5) / n
                            dx = max(radius - x, 0, x - (size - radius))
                            dy = max(radius - y, 0, y - (size - radius))
                            d = math.hypot(dx, dy)
                            if d > radius:
                                colour = behind
                            elif d > radius - self.line():
                                colour = edge
                            else:
                                colour = fill
                            if segments and min(_segment_distance(x, y, *seg)
                                                for seg in segments) <= line / 2:
                                colour = mark_colour
                            total[0] += colour[0]
                            total[1] += colour[1]
                            total[2] += colour[2]
                    row.append((round(total[0] / n / n), round(total[1] / n / n),
                                round(total[2] / n / n)))
                rows.append(row)
            self.images[key] = photo(self.root, rows)
        return self.images[key]  # type: ignore[return-value]

    def mark(self, height: int, colour: RGB, behind: RGB) -> tk.PhotoImage:
        key = ("mark", height, colour, behind)
        if key not in self.images:
            width = int(math.ceil(height * MARK_ASPECT))
            self.images[key] = mark_image(self.root, width, height, colour, behind, 1.0)
        return self.images[key]  # type: ignore[return-value]


# ---------------------------------------------------------------------------------------------
# The DegenView mark, from assets/brand/DegenView-Icon.svg of the app
# ---------------------------------------------------------------------------------------------

_MARK = [
    [("M", 245, 455), ("L", 533, 454), ("C", 573, 454, 610, 474, 635, 506),
     ("C", 648, 522, 659, 540, 668, 556), ("L", 528, 804), ("C", 513, 830, 493, 842, 461, 842),
     ("L", 293, 841), ("L", 293, 622), ("L", 410, 622), ("L", 410, 725), ("L", 484, 725),
     ("C", 523, 725, 548, 694, 548, 651), ("C", 548, 605, 516, 571, 462, 571), ("L", 245, 571)],
    [("M", 549, 841), ("C", 590, 760, 640, 655, 687, 580), ("C", 712, 616, 736, 667, 754, 706),
     ("L", 886, 454), ("L", 1025, 454), ("L", 815, 841)],
]
_MARK_BOX = (245, 454, 1025, 842)
MARK_ASPECT = (_MARK_BOX[2] - _MARK_BOX[0]) / (_MARK_BOX[3] - _MARK_BOX[1])


def _mark_polygons() -> List[List[Tuple[float, float]]]:
    polygons = []
    for path in _MARK:
        points: List[Tuple[float, float]] = []
        for command in path:
            if command[0] in ("M", "L"):
                points.append((command[1], command[2]))
            else:
                x0, y0 = points[-1]
                x1, y1, x2, y2, x3, y3 = command[1:]
                for k in range(1, 13):
                    t = k / 12
                    u = 1 - t
                    points.append((u ** 3 * x0 + 3 * u * u * t * x1 + 3 * u * t * t * x2 + t ** 3 * x3,
                                   u ** 3 * y0 + 3 * u * u * t * y1 + 3 * u * t * t * y2 + t ** 3 * y3))
        polygons.append(points)
    return polygons


def mark_image(master: tk.Misc, width: int, height: int, colour: RGB, behind: RGB,
               share: float) -> tk.PhotoImage:
    """The DV mark in `colour` on `behind`, `share` of the picture's width and centred."""
    box_w = _MARK_BOX[2] - _MARK_BOX[0]
    box_h = _MARK_BOX[3] - _MARK_BOX[1]
    scale = min(width * share / box_w, height * share / box_h) if share < 1 else min(
        width / box_w, height / box_h)
    left = (width - box_w * scale) / 2
    top = (height - box_h * scale) / 2
    polygons = [[((x - _MARK_BOX[0]) * scale + left, (y - _MARK_BOX[1]) * scale + top)
                 for x, y in polygon] for polygon in _mark_polygons()]
    edges = [(a, b) for polygon in polygons for a, b in zip(polygon, polygon[1:] + polygon[:1])]
    cover = [[0.0] * width for _ in range(height)]
    n = 5
    for j in range(height):
        row = cover[j]
        for s in range(n):
            y = j + (s + 0.5) / n
            crossings = sorted(ax + (y - ay) * (bx - ax) / (by - ay)
                               for (ax, ay), (bx, by) in edges
                               if (ay <= y < by) or (by <= y < ay))
            for start, end in zip(crossings[0::2], crossings[1::2]):
                start, end = max(start, 0.0), min(end, float(width))
                for i in range(int(start), min(int(math.ceil(end)), width)):
                    row[i] += (min(end, i + 1) - max(start, i)) / n
    rows = [[mix(behind, colour, min(1.0, c)) for c in row] for row in cover]
    return photo(master, rows)


# ---------------------------------------------------------------------------------------------
# Drawing on canvases
# ---------------------------------------------------------------------------------------------


def round_rect(canvas: tk.Canvas, look: Look, x0: int, y0: int, x1: int, y1: int, radius: int,
               fill: RGB, behind: RGB, stroke: Optional[RGB] = None, tag: str = "shape",
               stroke_width: int = 0) -> None:
    """A flat rounded rectangle covering pixels x0..x1-1, y0..y1-1, with smooth corners and a
    hairline (or `stroke_width` pixels) of `stroke` round it."""
    radius = max(0, min(radius, (x1 - x0) // 2, (y1 - y0) // 2))
    width = (stroke_width or look.line()) if stroke is not None else 0
    f = hexa(fill)
    common = dict(width=0, tags=tag)
    if x1 - x0 > 2 * radius:
        canvas.create_rectangle(x0 + radius, y0, x1 - radius, y1, fill=f, **common)
    canvas.create_rectangle(x0, y0 + radius, x1, y1 - radius, fill=f, **common)
    if stroke is not None:
        s = hexa(stroke)
        canvas.create_rectangle(x0 + radius, y0, x1 - radius, y0 + width, fill=s, **common)
        canvas.create_rectangle(x0 + radius, y1 - width, x1 - radius, y1, fill=s, **common)
        canvas.create_rectangle(x0, y0 + radius, x0 + width, y1 - radius, fill=s, **common)
        canvas.create_rectangle(x1 - width, y0 + radius, x1, y1 - radius, fill=s, **common)
    if radius:
        tl, tr, bl, br = look.corners(radius, fill, stroke, width, behind)
        canvas.create_image(x0, y0, image=tl, anchor="nw", tags=tag)
        canvas.create_image(x1 - radius, y0, image=tr, anchor="nw", tags=tag)
        canvas.create_image(x0, y1 - radius, image=bl, anchor="nw", tags=tag)
        canvas.create_image(x1 - radius, y1 - radius, image=br, anchor="nw", tags=tag)


def fit_text(font: tkfont.Font, text: str, width: int) -> str:
    """`text`, cut with an ellipsis where it is wider than `width`."""
    if font.measure(text) <= width:
        return text
    while text and font.measure(text + "\u2026") > width:
        text = text[:-1]
    return text.rstrip() + "\u2026"


def plain_canvas(master: tk.Misc, behind: RGB, **options) -> tk.Canvas:
    options.setdefault("takefocus", 0)
    return tk.Canvas(master, bg=hexa(behind), highlightthickness=0, bd=0, **options)


def focus_ring(canvas: tk.Canvas, look: Look, x0: int, y0: int, x1: int, y1: int, radius: int,
               behind: RGB) -> None:
    """The ring round a focused control, two points out from its edge: the ink colour, 1.5 pt."""
    gap, width = look.px(2), max(1, look.px(1.5))
    out = gap + width
    round_rect(canvas, look, x0 - out, y0 - out, x1 + out, y1 + out, radius + out, behind, behind,
               ring(behind), stroke_width=width)


class Card(tk.Frame):
    """A flat card: faint fill, hairline, radius 10. Put widgets in `.inner`, which is `pad`
    points in from the edge; the card is as big as they need. Its corners and edges are small
    widgets laid over the frame's own edge, so it sizes like any frame."""

    def __init__(self, master: tk.Misc, look: Look, behind: RGB, fill: RGB = CARD,
                 border: Optional[RGB] = None, pad: Tuple[int, int] = (16, 14), radius: int = 10):
        super().__init__(master, bg=hexa(fill), bd=0, highlightthickness=0)
        self.look, self.behind, self.fill = look, behind, fill
        stroke = card_border(behind) if border is None else border
        r, w = look.px(radius), look.line()
        self.inner = tk.Frame(self, bg=hexa(fill))
        self.inner.pack(fill="both", expand=True, padx=look.px(pad[0]), pady=look.px(pad[1]))
        tl, tr, bl, br = look.corners(r, fill, stroke, w, behind)
        edge = dict(bg=hexa(stroke), bd=0, highlightthickness=0)
        parts = [
            (tk.Frame(self, **edge), dict(x=r, y=0, relwidth=1.0, width=-2 * r, height=w)),
            (tk.Frame(self, **edge), dict(x=r, rely=1.0, y=-w, relwidth=1.0, width=-2 * r, height=w)),
            (tk.Frame(self, **edge), dict(x=0, y=r, relheight=1.0, height=-2 * r, width=w)),
            (tk.Frame(self, **edge), dict(relx=1.0, x=-w, y=r, relheight=1.0, height=-2 * r, width=w)),
        ]
        for image, spot in ((tl, dict(x=0, y=0)), (tr, dict(relx=1.0, x=-r, y=0)),
                            (bl, dict(x=0, rely=1.0, y=-r)), (br, dict(relx=1.0, rely=1.0, x=-r, y=-r))):
            parts.append((tk.Label(self, image=image, bd=0, highlightthickness=0, padx=0, pady=0),
                          spot))
        for widget, spot in parts:
            widget.place(**spot)
            widget.lift()


class WrapLabel(tk.Label):
    """A label whose text wraps at the width it is given."""

    def __init__(self, master: tk.Misc, **options) -> None:
        options.setdefault("justify", "left")
        options.setdefault("anchor", "nw")
        super().__init__(master, width=1, **options)
        self.bind("<Configure>", self._wrap)

    def _wrap(self, event) -> None:
        if abs(int(self.cget("wraplength") or 0) - event.width) > 1:
            self.configure(wraplength=max(1, event.width))


class Field(tk.Canvas):
    """A text field: a dark well with a hairline that lightens on hover and focus. `secret`
    masks it and adds an eye to show it; `placeholder` is shown while it is empty."""

    def __init__(self, master: tk.Misc, look: Look, behind: RGB, variable: tk.StringVar,
                 secret: bool = False, placeholder: str = "", width: int = 0,
                 action: Optional[Tuple[str, Callable[[], None]]] = None) -> None:
        self.look, self.behind = look, behind
        self.height_px = look.px(36)
        super().__init__(master, bg=hexa(behind), highlightthickness=0, bd=0, takefocus=0,
                         height=self.height_px, width=width or look.px(120))
        self.well = well_fill(behind)
        self.variable, self.secret = variable, secret
        self.hovered = False
        self.shown = False
        self.entry = tk.Entry(
            self, textvariable=variable, relief="flat", bd=0, highlightthickness=0,
            bg=hexa(self.well), fg=hexa(TEXT), insertbackground=hexa(TEXT),
            insertwidth=max(1, look.px(1)), selectbackground=hexa(mix(self.well, WHITE, 0.22)),
            selectforeground=hexa(TEXT), disabledbackground=hexa(self.well),
            disabledforeground=hexa(TEXT3), font=look.font("body"), show="\u2022" if secret else "")
        self.window = self.create_window(look.px(11), self.height_px // 2, window=self.entry,
                                         anchor="w")
        self.action = None
        if action:  # a link at the right end of the well, after the text in the tab order
            self.action = Link(self, look, self.well, action[0], action[1])
            self.action_window = self.create_window(0, self.height_px // 2, window=self.action,
                                                    anchor="e")
        self.placeholder = None
        if placeholder:
            self.placeholder = tk.Label(self.entry, text=placeholder, bg=hexa(self.well),
                                        fg=hexa(TEXT3), font=look.font("body"), bd=0, padx=0, pady=0)
            self.placeholder.bind("<Button-1>", lambda _e: self.entry.focus_set())
        for widget in (self, self.entry):
            widget.bind("<Enter>", lambda _e: self._hover(True), add="+")
            widget.bind("<Leave>", lambda _e: self._hover(False), add="+")
        self.bind("<Button-1>", lambda _e: self.entry.focus_set())
        self.entry.bind("<FocusIn>", lambda _e: self.redraw(), add="+")
        self.entry.bind("<FocusOut>", lambda _e: self.redraw(), add="+")
        self.bind("<Configure>", lambda _e: self.redraw())
        self.trace = variable.trace_add("write", lambda *_: self._placeholder())
        self.bind("<Destroy>", self._forget, add="+")

    def _forget(self, event) -> None:
        if event.widget is self:
            try:
                self.variable.trace_remove("write", self.trace)
            except tk.TclError:
                pass

    def _hover(self, on: bool) -> None:
        self.hovered = on
        self.redraw()

    def _toggle(self, _event=None) -> None:
        self.shown = not self.shown
        self.entry.configure(show="" if self.shown else "\u2022")
        self.redraw()

    def _placeholder(self) -> None:
        if self.placeholder is None:
            return
        if self.variable.get() or self.focus_get() is self.entry:
            self.placeholder.place_forget()
        else:
            self.placeholder.place(x=0, rely=0.5, anchor="w")

    def redraw(self) -> None:
        look = self.look
        w, h = self.winfo_width(), self.winfo_height()
        if w <= 1:
            return
        focused = self.focus_get() is self.entry
        self.delete("shape", "eye")
        round_rect(self, look, 0, 0, w, h, look.px(8), self.well, self.behind,
                   well_border(self.behind, self.hovered, focused))
        self.tag_lower("shape")
        right = look.px(11)
        if self.action is not None:
            self.coords(self.action_window, w - look.px(8), h // 2)
            right = look.px(16) + self.action.winfo_reqwidth()
        if self.secret:
            size = look.px(18)
            right = look.px(36)
            item = self.create_image(w - look.px(10), h // 2, anchor="e", tags="eye",
                                     image=look.icon("eye-off" if self.shown else "eye", size,
                                                     TEXT2, self.well))
            self.tag_bind(item, "<Button-1>", self._toggle)
        self.itemconfigure(self.window, width=max(1, w - look.px(11) - right))
        self._placeholder()


class SymbolBox(tk.Canvas):
    """The chosen symbols in a well, as chips, as many as fit and then how many more, and
    "Browse…" at the right. Empty, it says what that sends. A click, Return or Space opens the
    picker (`command`)."""

    def __init__(self, master: tk.Misc, look: Look, behind: RGB, variable: tk.StringVar,
                 names: Callable[[str], List[str]], empty: str,
                 command: Callable[[], None]) -> None:
        self.look, self.behind, self.variable, self.names = look, behind, variable, names
        self.empty, self.command = empty, command
        super().__init__(master, bg=hexa(behind), highlightthickness=0, bd=0, takefocus=1,
                         height=look.px(36), width=look.px(120), cursor="hand2")
        self.well = well_fill(behind)
        self.hovered = False
        self.bind("<Configure>", lambda _e: self.redraw())
        self.bind("<Enter>", lambda _e: self._hover(True))
        self.bind("<Leave>", lambda _e: self._hover(False))
        self.bind("<FocusIn>", lambda _e: self.redraw())
        self.bind("<FocusOut>", lambda _e: self.redraw())
        self.bind("<ButtonRelease-1>", lambda _e: self.command())
        for key in ("<space>", "<Return>", "<KP_Enter>"):
            self.bind(key, lambda _e: self.command() or "break")
        self.trace = variable.trace_add("write", lambda *_: self.redraw())
        self.bind("<Destroy>", self._forget, add="+")

    def _forget(self, event) -> None:
        if event.widget is self:
            try:
                self.variable.trace_remove("write", self.trace)
            except tk.TclError:
                pass

    def _hover(self, on: bool) -> None:
        self.hovered = on
        self.redraw()

    def redraw(self) -> None:
        look = self.look
        w, h = self.winfo_width(), self.winfo_height()
        if w <= 1:
            return
        self.delete("all")
        focused = self.focus_get() is self
        round_rect(self, look, 0, 0, w, h, look.px(8), self.well, self.behind,
                   well_border(self.behind, self.hovered, focused))
        link = look.font("link")
        browse = "Browse\u2026"
        right = w - look.px(10)
        self.create_text(right, h // 2, text=browse, anchor="e", font=link,
                         fill=hexa(TEXT if self.hovered or focused else TEXT2))
        room = right - link.measure(browse) - look.px(14)
        names = self.names(self.variable.get())
        x = look.px(6)
        if not names:
            self.create_text(look.px(11), h // 2, text=self.empty, anchor="w",
                             font=look.font("body"), fill=hexa(TEXT3))
            return
        font = look.font("small")
        chip_h = look.px(24)
        pad, gap = look.px(8), look.px(5)
        chip_fill = mix(self.well, TEXT, 0.12)
        for index, name in enumerate(names):
            more = len(names) - index - 1
            tail = font.measure(f"+{more:,} more") + gap if more else 0
            width = font.measure(name) + 2 * pad
            if x + width + tail > room:
                label = f"+{len(names) - index:,} more" if index else f"{len(names):,} symbols"
                self.create_text(x + look.px(4), h // 2, text=label, anchor="w", font=font,
                                 fill=hexa(TEXT2))
                return
            top = (h - chip_h) // 2
            round_rect(self, look, x, top, x + width, top + chip_h, look.px(6), chip_fill,
                       self.well)
            self.create_text(x + pad, h // 2, text=name, anchor="w", font=font, fill=hexa(TEXT))
            x += width + gap


class Picker(tk.Canvas):
    """A pull-down: a well showing the choice and a chevron, opening a list of `choices`
    ((label, detail, value), detail may be empty). Space, Return, Alt+Down or F4 open it; Up and
    Down change the choice without opening it, as on Windows."""

    def __init__(self, master: tk.Misc, look: Look, behind: RGB, choices: Sequence[tuple],
                 variable: tk.StringVar) -> None:
        self.look, self.behind = look, behind
        super().__init__(master, bg=hexa(behind), highlightthickness=0, bd=0,
                         height=look.px(36), width=look.px(120), takefocus=1)
        self.choices, self.variable = list(choices), variable
        self.well = well_fill(behind)
        self.hovered = False
        self.menu: Optional[Menu] = None
        self.bind("<Configure>", lambda _e: self.redraw())
        self.bind("<Enter>", lambda _e: self._hover(True))
        self.bind("<Leave>", lambda _e: self._hover(False))
        self.bind("<FocusIn>", lambda _e: self.redraw())
        self.bind("<FocusOut>", lambda _e: self.redraw())
        self.bind("<Button-1>", lambda _e: self.open())
        for key in ("<space>", "<Return>", "<KP_Enter>", "<Alt-Down>", "<F4>"):
            self.bind(key, lambda _e: self.open() or "break")
        self.bind("<Up>", lambda _e: self.step(-1) or "break")
        self.bind("<Down>", lambda _e: self.step(1) or "break")
        self.trace = variable.trace_add("write", lambda *_: self.redraw())
        self.bind("<Destroy>", self._forget, add="+")

    def _forget(self, event) -> None:
        if event.widget is self:
            try:
                self.variable.trace_remove("write", self.trace)
            except tk.TclError:
                pass

    def index(self) -> int:
        value = self.variable.get()
        return next((i for i, choice in enumerate(self.choices) if choice[2] == value), 0)

    def step(self, delta: int) -> None:
        index = max(0, min(len(self.choices) - 1, self.index() + delta))
        self.variable.set(self.choices[index][2])

    def _hover(self, on: bool) -> None:
        self.hovered = on
        self.redraw()

    def open(self) -> None:
        if self.menu is not None:
            return
        self.focus_set()
        self.menu = Menu(self, self.look, self.choices, self.index(), self._chosen)
        self.redraw()

    def _chosen(self, index: Optional[int]) -> None:
        self.menu = None
        if index is not None:
            self.variable.set(self.choices[index][2])
        try:
            self.focus_set()
            self.redraw()
        except tk.TclError:
            pass

    def redraw(self) -> None:
        look = self.look
        w, h = self.winfo_width(), self.winfo_height()
        if w <= 1:
            return
        focused = self.focus_get() is self
        self.delete("all")
        round_rect(self, look, 0, 0, w, h, look.px(8), self.well, self.behind,
                   well_border(self.behind, self.hovered or self.menu is not None,
                               focused or self.menu is not None))
        size = look.px(16)
        self.create_image(w - look.px(10), h // 2, anchor="e",
                          image=look.icon("chevron-down", size, TEXT2, self.well))
        font = look.font("body")
        label = fit_text(font, self.choices[self.index()][0], w - look.px(11) - look.px(34))
        self.create_text(look.px(11), h // 2, text=label, anchor="w", font=font, fill=hexa(TEXT))


OPEN_MENUS: List["Menu"] = []


def close_menus() -> None:
    """Closes an open list: the window it belongs to moved or changed size."""
    for menu in list(OPEN_MENUS):
        menu.close(None)


class Menu(tk.Toplevel):
    """The list a Picker opens: floating under it (above when there is no room), as wide as its
    longest row and never narrower than the picker. Up/Down/Home/End move, Return or Space
    chooses, Escape or a click outside closes it."""

    def __init__(self, picker: Picker, look: Look, choices: Sequence[tuple], current: int,
                 done: Callable[[Optional[int]], None]) -> None:
        super().__init__(picker)
        self.withdraw()
        self.title("Choices")
        self.overrideredirect(True)
        self.look, self.choices, self.done = look, list(choices), done
        self.current = self.hot = current
        self.closed = False
        self.edge = look.line()
        self.inset = look.px(5)
        self.rows: List[Tuple[int, int]] = []
        heights = [look.px(46) if detail else look.px(32) for _, detail, _ in self.choices]
        y = self.inset
        for height in heights:
            self.rows.append((y, y + height))
            y += height
        label_font, detail_font = look.font("body"), look.font("detail")
        self.text_left = look.px(36)
        wide = max(max(label_font.measure(label), detail_font.measure(detail) if detail else 0)
                   for label, detail, _ in self.choices)
        width = max(picker.winfo_width(), self.text_left + wide + look.px(20))
        height = y + self.inset
        self.configure(bg=hexa(card_border(MENU, True)))
        self.rounded = False
        self.canvas = plain_canvas(self, MENU, width=width, height=height, takefocus=1)
        self.canvas.pack(padx=self.edge, pady=self.edge)
        x = picker.winfo_rootx()
        below = picker.winfo_rooty() + picker.winfo_height() + look.px(4)
        total_h = height + 2 * self.edge
        room_below = below + total_h <= picker.winfo_screenheight()
        top = below if room_below else picker.winfo_rooty() - look.px(4) - total_h
        self.geometry(f"{width + 2 * self.edge}x{total_h}+{x}+{max(0, top)}")
        self.draw()
        self.deiconify()
        self.update_idletasks()
        if round_popup(self, card_border(MENU, True)):
            self.configure(bg=hexa(MENU))
        self.lift()
        c = self.canvas
        c.bind("<Motion>", self._motion)
        c.bind("<ButtonRelease-1>", self._release)
        c.bind("<Button-1>", self._press)
        for key in ("<Return>", "<KP_Enter>", "<space>"):
            c.bind(key, lambda _e: self.close(self.hot) or "break")
        c.bind("<Escape>", lambda _e: self.close(None) or "break")
        c.bind("<Tab>", lambda _e: self.close(None) or "break")
        c.bind("<Up>", lambda _e: self.move(-1) or "break")
        c.bind("<Down>", lambda _e: self.move(1) or "break")
        c.bind("<Home>", lambda _e: self.move(-len(self.choices)) or "break")
        c.bind("<End>", lambda _e: self.move(len(self.choices)) or "break")
        c.bind("<FocusOut>", lambda _e: self.after(1, self._lost_focus))
        c.focus_force()
        try:
            self.grab_set()
        except tk.TclError:
            pass
        OPEN_MENUS.append(self)

    def _lost_focus(self) -> None:
        try:
            if not self.closed and self.focus_get() is None:
                self.close(None)
        except (tk.TclError, KeyError):
            self.close(None)

    def row_at(self, y: int) -> Optional[int]:
        return next((i for i, (top, bottom) in enumerate(self.rows) if top <= y < bottom), None)

    def _motion(self, event) -> None:
        index = self.row_at(event.y)
        if index is not None and index != self.hot:
            self.hot = index
            self.draw()

    def _press(self, event) -> None:
        if not (0 <= event.x < self.canvas.winfo_width() and 0 <= event.y < self.canvas.winfo_height()):
            self.close(None)

    def _release(self, event) -> None:
        if 0 <= event.x < self.canvas.winfo_width():
            index = self.row_at(event.y)
            if index is not None:
                self.close(index)

    def move(self, delta: int) -> None:
        self.hot = max(0, min(len(self.choices) - 1, self.hot + delta))
        self.draw()

    def close(self, index: Optional[int]) -> None:
        if self.closed:
            return
        self.closed = True
        if self in OPEN_MENUS:
            OPEN_MENUS.remove(self)
        try:
            self.grab_release()
            self.destroy()
        except tk.TclError:
            pass
        self.done(index)

    def draw(self) -> None:
        look, c = self.look, self.canvas
        c.delete("all")
        w = int(c.cget("width"))
        for i, ((top, bottom), (label, detail, _)) in enumerate(zip(self.rows, self.choices)):
            plate = MENU
            if i == self.hot:
                plate = mix(MENU, WHITE, 28 / 255)
                round_rect(c, look, self.inset, top, w - self.inset, bottom, look.px(6), plate, MENU)
            if i == self.current:
                size = look.px(16)
                c.create_image(look.px(13), (top + bottom) // 2, anchor="w",
                               image=look.icon("check", size, TEXT, plate))
            if detail:
                middle = (top + bottom) // 2
                c.create_text(self.text_left, middle - look.px(1), text=label, anchor="s",
                              font=look.font("body"), fill=hexa(TEXT))
                c.create_text(self.text_left, middle + look.px(1), text=detail, anchor="n",
                              font=look.font("detail"), fill=hexa(TEXT2))
            else:
                c.create_text(self.text_left, (top + bottom) // 2, text=label, anchor="w",
                              font=look.font("body"), fill=hexa(TEXT))
        # create_text anchors "s"/"n" centre horizontally: left-align them.
        for item in c.find_all():
            if c.type(item) == "text" and c.itemcget(item, "anchor") in ("s", "n"):
                c.itemconfigure(item, anchor="sw" if c.itemcget(item, "anchor") == "s" else "nw")


class Button(tk.Canvas):
    """A neutral 32 pt button: `primary` is a near-white plate with dark text, the other a quiet
    fill. Return and Space press it; focus shows as a ring."""

    def __init__(self, master: tk.Misc, look: Look, behind: RGB, text: str,
                 command: Callable[[], None], primary: bool = True, min_width: int = 88) -> None:
        self.look, self.behind, self.command, self.primary = look, behind, command, primary
        self.margin = look.px(4)
        self.min_width = look.px(min_width)
        super().__init__(master, bg=hexa(behind), highlightthickness=0, bd=0, takefocus=1,
                         height=look.px(32) + 2 * self.margin)
        self.text = ""
        self.enabled = True
        self.hovered = self.pressed = False
        self.set_text(text)
        self.bind("<Enter>", lambda _e: self._state(hovered=True))
        self.bind("<Leave>", lambda _e: self._state(hovered=False, pressed=False))
        self.bind("<Button-1>", lambda _e: self._state(pressed=True))
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<FocusIn>", lambda _e: self.redraw())
        self.bind("<FocusOut>", lambda _e: self.redraw())
        for key in ("<Return>", "<KP_Enter>", "<space>"):
            self.bind(key, lambda _e: self.invoke() or "break")
        self.bind("<Configure>", lambda _e: self.redraw())

    def set_text(self, text: str) -> None:
        if text != self.text:
            self.text = text
            width = max(self.min_width, self.look.font("button").measure(text) + self.look.px(36))
            self.configure(width=width + 2 * self.margin)
            self.redraw()

    def set_enabled(self, enabled: bool) -> None:
        if enabled != self.enabled:
            self.enabled = enabled
            self.configure(takefocus=1 if enabled else 0, cursor="")
            self.redraw()

    def _state(self, **changes) -> None:
        for name, value in changes.items():
            setattr(self, name, value)
        self.redraw()

    def _release(self, event) -> None:
        inside = 0 <= event.x < self.winfo_width() and 0 <= event.y < self.winfo_height()
        self.pressed = False
        self.redraw()
        if inside:
            self.invoke()

    def invoke(self) -> None:
        if self.enabled:
            self.command()

    def redraw(self) -> None:
        look = self.look
        w, h = int(self.cget("width")), int(self.cget("height"))
        m = self.margin
        self.delete("all")
        if self.primary:
            plate, label = TEXT, (22, 22, 22)
            if self.pressed:
                plate = mix(TEXT, self.behind, 0.22)
            elif self.hovered:
                plate = mix(TEXT, self.behind, 0.1)
        else:
            amount = 0.12 + (0.06 if self.hovered else 0) + (0.06 if self.pressed else 0)
            plate, label = mix(self.behind, TEXT, amount), TEXT
        if not self.enabled:
            plate = mix(self.behind, plate, 0.35 if self.primary else 0.7)
            label = mix(plate, label, 0.45)
        if self.enabled and self.focus_get() is self:
            focus_ring(self, look, m, m, w - m, h - m, look.px(8), self.behind)
        round_rect(self, look, m, m, w - m, h - m, look.px(8), plate, self.behind)
        self.create_text(w // 2, h // 2, text=self.text, font=look.font("button"), fill=hexa(label))


class Segmented(tk.Canvas):
    """DegenView's outlined segmented control: a dark well with a hairline, the chosen segment
    on a lighter plate in bold. Left and Right (or a click) choose; focus lightens the edge."""

    def __init__(self, master: tk.Misc, look: Look, behind: RGB, choices: Sequence[Tuple[str, str]],
                 variable: tk.StringVar) -> None:
        self.look, self.behind, self.choices, self.variable = look, behind, list(choices), variable
        self.margin = 0  # focus lightens the well's edge, as in a field
        self.segment = max(look.font("strong").measure(label) for label, _ in choices) + look.px(28)
        self.hovered: Optional[int] = None
        super().__init__(master, bg=hexa(behind), highlightthickness=0, bd=0, takefocus=1,
                         width=self.segment * len(self.choices) + 2 * look.px(3) + 2 * self.margin,
                         height=look.px(30) + 2 * self.margin)
        self.bind("<Configure>", lambda _e: self.redraw())
        self.bind("<FocusIn>", lambda _e: self.redraw())
        self.bind("<FocusOut>", lambda _e: self.redraw())
        self.bind("<Motion>", self._motion)
        self.bind("<Leave>", lambda _e: self._hover(None))
        self.bind("<Button-1>", self._click)
        self.bind("<Left>", lambda _e: self.step(-1) or "break")
        self.bind("<Right>", lambda _e: self.step(1) or "break")
        self.trace = variable.trace_add("write", lambda *_: self.redraw())
        self.bind("<Destroy>", self._forget, add="+")

    def _forget(self, event) -> None:
        if event.widget is self:
            try:
                self.variable.trace_remove("write", self.trace)
            except tk.TclError:
                pass

    def _at(self, x: int) -> Optional[int]:
        index = (x - self.margin - self.look.px(3)) // self.segment
        return index if 0 <= index < len(self.choices) else None

    def _motion(self, event) -> None:
        self._hover(self._at(event.x))

    def _hover(self, index: Optional[int]) -> None:
        if index != self.hovered:
            self.hovered = index
            self.redraw()

    def _click(self, event) -> None:
        index = self._at(event.x)
        if index is not None:
            self.variable.set(self.choices[index][1])

    def index(self) -> int:
        return next((i for i, (_, value) in enumerate(self.choices) if value == self.variable.get()), 0)

    def step(self, delta: int) -> None:
        index = max(0, min(len(self.choices) - 1, self.index() + delta))
        self.variable.set(self.choices[index][1])

    def redraw(self) -> None:
        look, m = self.look, self.margin
        w, h = int(self.cget("width")), int(self.cget("height"))
        self.delete("all")
        well = well_fill(self.behind)
        round_rect(self, look, m, m, w - m, h - m, look.px(8), well, self.behind,
                   well_border(self.behind, self.hovered is not None, self.focus_get() is self))
        inset = look.px(3)
        chosen = self.index()
        plate = mix(well, TEXT, 0.16)
        for i, (label, _) in enumerate(self.choices):
            x0 = m + inset + i * self.segment
            if i == chosen:
                round_rect(self, look, x0, m + inset, x0 + self.segment, h - m - inset,
                           look.px(5), plate, well)
            elif i == self.hovered:
                round_rect(self, look, x0, m + inset, x0 + self.segment, h - m - inset,
                           look.px(5), mix(well, TEXT, 0.06), well)
            self.create_text(x0 + self.segment // 2, h // 2, text=label,
                             font=look.font("strong" if i == chosen else "body"),
                             fill=hexa(TEXT if i == chosen else TEXT2))


class ScrollPage(tk.Frame):
    """A page that scrolls when the window is too short for it. Put widgets in `.inner`, which
    is `margin` points in from both sides; the bar sits in the right margin and shows only
    while there is more than fits. The wheel scrolls it while the pointer is over it."""

    def __init__(self, master: tk.Misc, look: Look, behind: RGB, margin: int) -> None:
        super().__init__(master, bg=hexa(behind))
        self.look, self.margin = look, look.px(margin)
        self.canvas = plain_canvas(self, behind, yscrollincrement=look.px(20))
        self.canvas.pack(fill="both", expand=True)
        self.inner = tk.Frame(self.canvas, bg=hexa(behind))
        self.window = self.canvas.create_window(self.margin, 0, window=self.inner, anchor="nw")
        self.bar = Scrollbar(self, look, behind, self.canvas)
        self.canvas.configure(yscrollcommand=self.bar.set)
        self.bar.place(relx=1.0, x=-look.px(4), y=0, relheight=1.0, anchor="ne")
        self.canvas.bind("<Configure>", self._fit)
        self.inner.bind("<Configure>", self._fit)
        self.bind("<Enter>", lambda _e: self._wheel(True))
        self.bind("<Leave>", lambda _e: self._wheel(False))

    def _fit(self, _event=None) -> None:
        width = max(1, self.canvas.winfo_width() - 2 * self.margin)
        if int(self.canvas.itemcget(self.window, "width") or 0) != width:
            self.canvas.itemconfigure(self.window, width=width)
        height = max(self.inner.winfo_reqheight(), 1)
        self.canvas.configure(scrollregion=(0, 0, self.canvas.winfo_width(), height))
        if height <= self.canvas.winfo_height():
            self.canvas.yview_moveto(0)

    def _wheel(self, on: bool) -> None:
        if on:
            self.bind_all("<MouseWheel>", self._scroll)
            self.bind_all("<Button-4>", lambda _e: self._lines(-3))
            self.bind_all("<Button-5>", lambda _e: self._lines(3))
        else:
            for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
                self.unbind_all(sequence)

    def _scroll(self, event) -> None:
        self._lines(-3 * event.delta // 120 if abs(event.delta) >= 120 else -event.delta)

    def _lines(self, count: int) -> None:
        if self.inner.winfo_reqheight() > self.canvas.winfo_height():
            self.canvas.yview_scroll(count, "units")

    def show(self, widget: tk.Widget) -> None:
        """Scrolls just enough to show `widget`, a descendant of `.inner` that took the focus."""
        try:
            top = widget.winfo_rooty() - self.inner.winfo_rooty()
        except tk.TclError:
            return
        bottom = top + widget.winfo_height()
        height = max(self.inner.winfo_reqheight(), 1)
        view_top = self.canvas.canvasy(0)
        view_bottom = view_top + self.canvas.winfo_height()
        pad = self.look.px(12)
        if top - pad < view_top:
            self.canvas.yview_moveto(max(0, top - pad) / height)
        elif bottom + pad > view_bottom:
            self.canvas.yview_moveto((bottom + pad - self.canvas.winfo_height()) / height)


class Link(tk.Label):
    """Gray, underlined text that does something: never blue."""

    def __init__(self, master: tk.Misc, look: Look, behind: RGB, text: str,
                 command: Callable[[], None]) -> None:
        super().__init__(master, text=text, font=look.font("link"), fg=hexa(TEXT2),
                         bg=hexa(behind), cursor="hand2", takefocus=1, bd=0, padx=look.px(2),
                         highlightthickness=look.line(), highlightbackground=hexa(behind),
                         highlightcolor=hexa(ring(behind)))
        self.command = command
        self.bind("<Enter>", lambda _e: self.configure(fg=hexa(TEXT)))
        self.bind("<Leave>", lambda _e: self.configure(fg=hexa(TEXT2)))
        self.bind("<ButtonRelease-1>", lambda _e: self.command())
        for key in ("<Return>", "<KP_Enter>", "<space>"):
            self.bind(key, lambda _e: self.command() or "break")


class Scrollbar(tk.Canvas):
    """A thin bar that shows only while there is more than fits, as a rounded gray thumb."""

    def __init__(self, master: tk.Misc, look: Look, behind: RGB, target: tk.Text) -> None:
        self.look, self.behind, self.target = look, behind, target
        super().__init__(master, bg=hexa(behind), highlightthickness=0, bd=0, takefocus=0, width=look.px(10))
        self.first, self.last = 0.0, 1.0
        self.hovered = False
        self.grab: Optional[Tuple[int, float]] = None
        self.bind("<Configure>", lambda _e: self.redraw())
        self.bind("<Enter>", lambda _e: self._hover(True))
        self.bind("<Leave>", lambda _e: self._hover(False))
        self.bind("<Button-1>", self._press)
        self.bind("<B1-Motion>", self._drag)
        self.bind("<ButtonRelease-1>", lambda _e: setattr(self, "grab", None))

    def _hover(self, on: bool) -> None:
        self.hovered = on
        self.redraw()

    def set(self, first: str, last: str) -> None:
        self.first, self.last = float(first), float(last)
        self.redraw()

    def _thumb(self) -> Tuple[int, int]:
        h = self.winfo_height()
        top = int(self.first * h)
        bottom = max(top + self.look.px(24), int(self.last * h))
        return top, min(h, bottom)

    def _press(self, event) -> None:
        top, bottom = self._thumb()
        if top <= event.y < bottom:
            self.grab = (event.y, self.first)
        else:
            self.target.yview_scroll(-1 if event.y < top else 1, "pages")

    def _drag(self, event) -> None:
        if self.grab is not None:
            start_y, start_first = self.grab
            self.target.yview_moveto(start_first + (event.y - start_y) / max(1, self.winfo_height()))

    def redraw(self) -> None:
        self.delete("all")
        if self.last - self.first >= 0.999:
            return
        top, bottom = self._thumb()
        w = self.winfo_width()
        width = self.look.px(6 if self.hovered or self.grab else 4)
        x0 = w - width - self.look.px(2)
        colour = mix(self.behind, TEXT, 0.4 if self.hovered or self.grab else 0.25)
        round_rect(self, self.look, x0, top + self.look.px(2), x0 + width,
                   bottom - self.look.px(2), width // 2, colour, self.behind)


class Busy(tk.Canvas):
    """DegenView's busy indicator at its small size: three gray candle bodies scrolling by, a new
    one forming on the right as the oldest leaves on the left."""

    STEP = 0.6  # seconds a candle takes to move one slot

    def __init__(self, master: tk.Misc, look: Look, behind: RGB, size: int = 16,
                 colour: RGB = TEXT2) -> None:
        self.look, self.behind, self.colour = look, behind, colour
        self.size = look.px(size)
        super().__init__(master, bg=hexa(behind), highlightthickness=0, bd=0, takefocus=0, width=self.size,
                         height=self.size)
        self.running = False

    @staticmethod
    def close_at(index: int) -> float:
        return 0.5 + 0.3 * math.sin(1.7 * index + 0.4) + 0.12 * math.sin(3.1 * index + 1.7)

    def start(self) -> None:
        if not self.running:
            self.running = True
            self._tick()

    def stop(self) -> None:
        self.running = False

    def _tick(self) -> None:
        if not self.running:
            return
        try:
            self.draw(time.monotonic())
            self.after(33, self._tick)
        except tk.TclError:
            self.running = False

    def draw(self, now: float) -> None:
        self.delete("all")
        size, count = self.size, 3
        scroll = now / self.STEP
        base = math.floor(scroll)
        fraction = scroll - base
        slot = 1.0 / count
        body = max(2, int(size * slot * 0.5))
        wick = max(1, self.look.line())
        for k in range(count + 1):
            index = base + k
            x = (k + 0.5 - fraction) * slot
            alpha = max(0.0, min(1.0, min(x, 1 - x) / (slot * 0.5)))
            progress = max(0.0, min(1.0, (1 - x) / (1.5 * slot)))
            eased = 1 - (1 - progress) ** 3
            open_ = self.close_at(index - 1)
            close = open_ + (self.close_at(index) - open_) * eased
            spread = 0.04 + 0.06 * abs(math.sin(index * 2.3))
            top = min(1.0, max(open_, close) + spread * eased)
            bottom = max(0.0, min(open_, close) - spread * eased)
            low, high = min(open_, close), max(open_, close)

            def y(value: float) -> int:
                return int(size * 0.06 + (1 - value) * size * 0.88)

            y0 = y(high)
            y1 = max(y0 + max(2, self.look.px(1.5)), y(low))
            cx = x * size
            if alpha <= 0:
                continue
            colour = hexa(mix(self.behind, self.colour, alpha))
            left = int(cx - body / 2)
            middle = left + body // 2
            if top > high or bottom < low:
                self.create_rectangle(middle - wick // 2, y(top), middle - wick // 2 + wick,
                                      y(bottom), width=0, fill=colour)
            self.create_rectangle(left, y0, left + body, y1, width=0, fill=colour)
