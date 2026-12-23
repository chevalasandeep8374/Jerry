"""The overlay: a small dark pill at the top centre of the screen.

Why tkinter: it comes with Python, one Canvas is enough for a pill, and it can own the main
thread while the asyncio agent runs in another thread. The agent never waits for this window:
every 33 ms the window itself collects what is new (Feed) and redraws only what changed.

Windows rules it follows (jerry/win.py):
  always on top, never takes the focus, no taskbar or Alt+Tab entry, left out of screen
  captures (so the model never sees it), and a click of the agent goes through it to the
  page underneath, never to our buttons.
"""
from __future__ import annotations

import tkinter as tk
import tkinter.font as tkfont

from agent.contracts import now
from agent.core import execute, observe
from jerry import win
from jerry.card import Card
from jerry.feed import Feed, Status

WIDTH, HEIGHT, EXPANDED = 420, 56, 130  # logical px (x1.25 on a 125% display)
TOP_MARGIN = 8
TICK_MS = 33
COLORS = {"Idle": "#8a8f98", "Listening": "#3fb6ff", "Planning": "#ffc233", "Acting": "#3ddc84",
          "Blocked": "#ff5252", "Paused": "#b48cff",
          "Approval": "#ff9f43"}
BACK, EDGE, TEXT, DIM, KEY = "#16181d", "#3a3f4a", "#f2f4f8", "#8a8f98", "#010203"
ICONS = {"pause": "\u23f8", "play": "\u25b6", "stop": "\u23f9"}


class Overlay:
    def __init__(self, feed: Feed, on_pause, on_stop, on_log=lambda event, **f: None,
                 visible_to_recorders: bool = False, on_answer=lambda approve: None) -> None:
        self.feed, self.status, self.log = feed, Status(), on_log
        self.s = win.scale()
        self.click_through = False
        self.agent_click = None  # "now" while the agent clicks through us, then where the mouse is
        self.visible = True
        self.expanded = False
        self.shown: dict = {}         # what is on the canvas now, to skip useless redraws
        self.last_top_check = 0.0

        # Windows gives the focus to the first window of a new program, even to a hidden one.
        # Lock the foreground window while ours is created, so the user's app keeps it.
        win.user32.LockSetForegroundWindow(1)
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title("Jerry")
        self.root.overrideredirect(True)            # no title bar
        self.root.config(bg=KEY)
        self.root.attributes("-topmost", True, "-alpha", 0.92, "-transparentcolor", KEY)
        self.canvas = tk.Canvas(self.root, bg=KEY, highlightthickness=0, takefocus=0)
        self.canvas.pack(fill="both", expand=True)
        self.font = tkfont.Font(family="Segoe UI", size=-self.px(13))
        self.small = tkfont.Font(family="Segoe UI", size=-self.px(12))
        self.bold = tkfont.Font(family="Segoe UI Semibold", size=-self.px(13))
        self._build(on_pause, on_stop)
        self._resize(HEIGHT)
        self.canvas.bind("<Enter>", lambda e: self.expand(True))
        self.canvas.bind("<Leave>", lambda e: self.expand(False))

        self.root.update_idletasks()
        self.hwnd = win.top_window(self.root.winfo_id())
        win.set_overlay_style(self.hwnd, False)
        self.root.deiconify()
        self.root.update()
        win.set_overlay_style(self.hwnd, False)
        win.put_on_top(self.hwnd)
        win.user32.LockSetForegroundWindow(2)  # unlock again
        # Hidden from every screen capture. If Windows cannot do that (before Windows 10
        # 2004), or the user wants to record the overlay, observe.py paints it grey instead.
        self.hidden = not visible_to_recorders and win.hide_from_capture(self.hwnd)
        self.capture_method = "excluded by Windows" if self.hidden else "masked in observe.py"
        self.log("overlay_started", capture_method=self.capture_method, scale=self.s)
        self._publish_rect()
        # The approval card, under the pill: "Should I send it?" with the whole draft.
        self.card = Card(self.root, self.s, self.px(TOP_MARGIN + EXPANDED + 8), on_answer)
        self.root.after(TICK_MS, self.tick)

    # ---------- drawing ----------

    def px(self, logical: float) -> int:
        return round(logical * self.s)

    def _pill(self, height: int) -> list[int]:
        """Points of a rounded rectangle (a smooth polygon)."""
        w, h, r, o = self.px(WIDTH), self.px(height), self.px(HEIGHT / 2 - 2), self.px(1.5)
        l, t, r_, b = o, o, w - o - 1, h - o - 1
        points = []
        for x, y, dx, dy in ((l, t, 1, 1), (r_, t, -1, 1), (r_, b, -1, -1), (l, b, 1, -1)):
            a, c = (x, y + dy * r), (x + dx * r, y)  # where the corner's curve starts and ends
            first, last = (a, c) if dx == dy else (c, a)
            points += [*first, *first, x, y, *last, *last]
        return points

    def _build(self, on_pause, on_stop) -> None:
        c, p = self.canvas, self.px
        self.pill = c.create_polygon(self._pill(HEIGHT), smooth=True, fill=BACK, outline=EDGE, width=p(1.5))
        self.dot = c.create_oval(p(20), p(16), p(30), p(26), width=0)
        self.word = c.create_text(p(38), p(21), anchor="w", font=self.bold, fill=TEXT)
        c.create_rectangle(p(20), p(37), p(106), p(41), fill=EDGE, width=0)  # microphone level
        self.level = c.create_rectangle(p(20), p(37), p(20), p(41), fill=COLORS["Listening"], width=0)
        self.line1 = c.create_text(p(122), p(20), anchor="w", font=self.font, fill=TEXT)
        self.line2 = c.create_text(p(122), p(38), anchor="w", font=self.small, fill=DIM)
        self.history = [c.create_text(p(24), p(68 + 20 * i), anchor="w", font=self.small, fill=DIM)
                        for i in range(3)]
        self.pause_button = self._button(p(356), ICONS["pause"], on_pause)
        self._button(p(388), ICONS["stop"], on_stop)

    def _button(self, x: int, icon: str, action) -> int:
        c, p = self.canvas, self.px
        tag = f"button{x}"
        c.create_oval(x - p(13), p(28) - p(13), x + p(13), p(28) + p(13), fill="#262a33", width=0, tags=tag)
        item = c.create_text(x, p(28), text=icon, font=("Segoe UI Symbol", -p(13)), fill=TEXT, tags=tag)
        c.tag_bind(tag, "<Button-1>", lambda e: action())
        return item

    def _set(self, item: int, **options) -> None:
        """itemconfig, but only if something really changed."""
        if self.shown.get(item) != options:
            self.shown[item] = options
            self.canvas.itemconfig(item, **options)

    def _fit(self, text: str, font, width: int, keep_end: bool = False) -> str:
        """Shorten the text to the width. For a live transcript the END is what matters."""
        width = self.px(width)
        if font.measure(text) <= width:
            return text
        while text and font.measure(text + "…") > width:
            text = text[max(1, len(text) // 20):] if keep_end else text[:-max(1, len(text) // 20)]
        return "…" + text.lstrip() if keep_end else text.rstrip() + "…"

    def _resize(self, height: int) -> None:
        w, h = self.px(WIDTH), self.px(height)
        x = (self.root.winfo_screenwidth() - w) // 2
        self.root.geometry(f"{w}x{h}+{x}+{self.px(TOP_MARGIN)}")
        self.canvas.coords(self.pill, *self._pill(height))

    def redraw(self) -> None:
        st, t = self.status, now()
        self._set(self.dot, fill=COLORS[st.state])
        self._set(self.word, text=st.state + (" (dry)" if execute.dry_run() else ""))
        level = 0.0 if st.state in ("Paused", "Idle") else self.feed.mic_level
        width = round(min(level, 1.0) * self.px(86))
        if self.shown.get("level") != width:
            self.shown["level"] = width
            self.canvas.coords(self.level, self.px(20), self.px(37), self.px(20) + width, self.px(41))

        # Live words: bright while speaking, then they fade out after the final version.
        age = t - st.text_t
        if st.text and (not st.final or age < 4.0):
            fade = 0.0 if not st.final else min(max(age - 1.0, 0.0) / 3.0, 1.0)
            color = blend(TEXT, "#4a4f5a", round(fade, 1))
            line1 = self._fit_cached("line1", st.text, self.font, 212, True)
        else:
            color, line1 = DIM, self._fit_cached("line1", st.note, self.font, 212, False)
        self._set(self.line1, text=line1, fill=color)

        last, ok = st.actions[-1] if st.actions else ("", True)
        self._set(self.line2, text=self._fit_cached("line2", last, self.small, 212, False),
                  fill=COLORS["Acting"] if ok else COLORS["Blocked"])
        for i, item in enumerate(self.history):
            text, ok = st.actions[-1 - i] if i < len(st.actions) else ("", True)
            self._set(item, text=self._fit_cached(item, text, self.small, 370, False) if self.expanded else "",
                      fill=TEXT if ok else COLORS["Blocked"])
        flash = t - st.flash_t < 0.6
        self._set(self.pill, outline=COLORS["Blocked"] if flash else EDGE,
                  fill="#3a1518" if flash else BACK)
        stopped = st.state in ("Paused", "Idle") and st.note != "connecting..."
        self._set(self.pause_button, text=ICONS["play" if stopped else "pause"])

    def _fit_cached(self, key, text: str, *how) -> str:
        """Measuring text is the slowest part, so do it only for new text."""
        old = self.shown.get(("fit", key))
        if old is None or old[0] != text:
            old = self.shown[("fit", key)] = (text, self._fit(text, *how))
        return old[1]

    # ---------- behaviour ----------

    def tick(self) -> None:
        """Every 33 ms, in the UI thread: take what is new, redraw what changed."""
        for t, event, fields in self.feed.drain():
            self.status.apply(t, event, fields)
        self.status.tick()
        self.card.update(self.status.approval)
        if isinstance(self.agent_click, tuple) and win.cursor() != self.agent_click:
            self.agent_click = None  # the mouse moved on: our buttons work again
            win.set_overlay_style(self.hwnd, self.click_through)
        if self.visible:
            self.redraw()
            if now() - self.last_top_check > 0.5:
                self.last_top_check = now()
                if win.is_covered(self.hwnd):  # another window took "always on top"
                    win.put_on_top(self.hwnd)
        self.root.after(TICK_MS, self.tick)

    def _publish_rect(self) -> None:
        """Tell the executor (and the mask, if used) where the overlay is."""
        self.root.update_idletasks()
        x, y = (self.root.winfo_screenwidth() - self.px(WIDTH)) // 2, self.px(TOP_MARGIN)
        area = (x, y, x + self.px(WIDTH), y + self.px(EXPANDED if self.expanded else HEIGHT))
        execute.overlay_rect = area if self.visible and not self.click_through else None
        observe.mask_rect = area if self.visible and not self.hidden else None
        # Painted grey, the model does not know what is under us: then refuse such clicks.
        execute.open_overlay = self.let_agent_click if self.hidden else None

    def expand(self, on: bool) -> None:
        if on != self.expanded:
            self.expanded = on
            self._resize(EXPANDED if on else HEIGHT)
            self._publish_rect()

    def show(self, on: bool) -> None:
        self.visible = on
        if on:
            self.root.deiconify()
            win.put_on_top(self.hwnd)
        else:
            self.root.withdraw()
        self._publish_rect()

    def let_agent_click(self, on: bool) -> bool:
        """Called by the executor's thread around a click on a place that we cover.

        The mouse stays where the agent clicked, so we stay transparent until it moves
        (tick): else the hover view would open and cover even more of the page.
        """
        if on:
            self.agent_click = "now"
            win.set_overlay_style(self.hwnd, True)
        else:
            self.agent_click = win.cursor()
        return bool(win.ex_style(self.hwnd) & win.WS_EX_TRANSPARENT)

    def set_click_through(self, on: bool) -> None:
        """Mouse clicks go to the window underneath (then the executor may click there too)."""
        self.click_through = on
        self.expand(False)
        win.set_overlay_style(self.hwnd, on)
        self._publish_rect()


def blend(a: str, b: str, part: float) -> str:
    """Colour between a (part 0) and b (part 1)."""
    mix = lambda i: round(int(a[i:i + 2], 16) * (1 - part) + int(b[i:i + 2], 16) * part)
    return f"#{mix(1):02x}{mix(3):02x}{mix(5):02x}"
