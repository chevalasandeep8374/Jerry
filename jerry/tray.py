"""The system-tray icon and its menu (pystray, in its own thread)."""
from __future__ import annotations

import os

import pystray
from PIL import Image, ImageDraw

from agent.core import execute
from jerry import startup

MODES = {"jerry": "\"Hey Jerry\" (local wake word)", "talk": "Just talk (no wake word)",
         "wake": "Wake word: \"Agent, ...\"",
         "ptt": "Push-to-talk (hold right Ctrl)", "always": "Always (obeys everything)"}


def picture() -> Image.Image:
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((2, 16, 62, 48), 16, fill="#16181d", outline="#3fb6ff", width=4)
    d.ellipse((14, 25, 28, 39), fill="#3ddc84")
    return img


def create(app) -> pystray.Icon:
    """Menu clicks arrive in the tray's thread: app.ask() runs them in the UI thread."""
    item, menu = pystray.MenuItem, pystray.Menu

    def do(fn, *args):
        return lambda icon, entry: app.ask(fn, *args)

    def keys(key):  # the hotkey that really works (another app may own the first choice)
        return f"\t{app.hotkeys.names[key]}" if key in app.hotkeys.names else ""

    modes = [item(text, do(app.set_mode, mode), radio=True, checked=lambda _, m=mode: app.mode() == m)
             for mode, text in MODES.items()]
    return pystray.Icon("Jerry", picture(), "Jerry", menu(
        item(lambda _: ("Hide overlay" if app.overlay.visible else "Show overlay") + keys("S"), do(app.toggle_overlay),
             default=True),
        item(lambda _: ("Resume" if app.paused or not app.running() else "Pause") + keys("P"), do(app.toggle_pause)),
        item("Activation", menu(*modes)),
        item("Dry run (no real actions)", do(app.toggle_dry_run), checked=lambda _: execute.dry_run()),
        item(lambda _: "Clicks pass through the overlay" + keys("T"), do(app.toggle_click_through),
             checked=lambda _: app.overlay.click_through),
        menu.SEPARATOR,
        item("Open logs", lambda icon, entry: os.startfile(os.path.abspath("bench/logs"))),
        item("Start Jerry when Windows starts", do(app.toggle_startup),
             checked=lambda _: startup.starts_with_windows()),
        item("Quit", do(app.quit))))
