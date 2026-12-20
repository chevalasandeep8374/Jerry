"""Test of the overlay without any real click, model or microphone.

Run:  python -m skydive.test_overlay      (shows the overlay for a few seconds)
"""
from __future__ import annotations

import asyncio
import ctypes
import os
import subprocess
import sys
import tempfile
import threading
import time

from skydive import win

win.make_dpi_aware()
os.environ["DRY_RUN"] = "1"

import numpy as np  # noqa: E402

from agent.contracts import Command, Metrics, SharedState, now  # noqa: E402
from agent.core import execute, observe  # noqa: E402
from skydive.feed import Feed, Status, describe  # noqa: E402
from skydive.overlay import HEIGHT, WIDTH, Overlay  # noqa: E402

# A window of another program that is also "always on top", over the same place.
RIVAL = ("import sys; sys.path.insert(0, r'{root}'); from skydive import win; win.make_dpi_aware(); "
         "win.user32.LockSetForegroundWindow(1); import tkinter as tk; r = tk.Tk(); r.withdraw(); "
         "r.overrideredirect(True); r.config(bg='magenta'); r.geometry('300x60+{x}+{y}'); "
         "r.update_idletasks(); h = win.top_window(r.winfo_id()); win.set_overlay_style(h, False); "
         "r.deiconify(); r.attributes('-topmost', True); r.update(); win.put_on_top(h); "
         "print('up', flush=True); r.after(4000, r.destroy); r.mainloop()")

results: list[tuple[str, bool]] = []


def check(name: str, ok) -> None:
    results.append((name, bool(ok)))


def logic() -> None:
    """Events -> state, words and milliseconds."""
    s, t = Status(), now()
    seen = []
    for event, fields in [
        ("stt_connected", {}), ("audio_end", {}), ("speech_end", {"text": "Click the green Save button."}),
        ("model_request_sent", {}), ("command_executed", {"kind": "click", "args": {"x": 1, "y": 1}}),
    ]:
        s.apply(t + (0.742 if event == "command_executed" else 0), event, fields)
        seen.append(s.state)
    check("states: Listening, Thinking, Acting", seen == ["Listening", "Listening", "Thinking", "Thinking", "Acting"])
    check("shows 'click green Save · 742 ms'", s.actions[-1] == ("click green Save · 742 ms", True))
    s.apply(now(), "command_blocked", {"kind": "click", "reason": "overlay"})
    check("a blocked click flashes red", s.state == "Blocked" and now() - s.flash_t < 0.1)
    s.set_paused(True)
    s.apply(now(), "model_request_sent", {})
    check("late events do not end Paused", s.state == "Paused")
    check("labels", describe("scroll", {"amount": -5}, "") == "scroll down"
          and describe("click", {"x": 5, "y": 6}, "open it") == "click (5, 6)")

    feed = Feed()
    start = time.perf_counter()
    for _ in range(100_000):
        feed.on_event(0.0, "transcript", {})
    per_event = (time.perf_counter() - start) * 10  # us
    check(f"agent side: {per_event:.2f} us per update, never waits, queue stays at {len(feed.events)}",
          per_event < 20 and len(feed.events) == 100)


def refused_by_executor(cmd: Command) -> bool:
    """Send a click on the overlay through the real execute.handle()."""
    seen = []
    state = SharedState(metrics=Metrics("test_overlay", log_dir=tempfile.gettempdir()))
    state.metrics.subscribe(lambda t, event, f: seen.append((event, f.get("reason"))))
    frame = observe.capture_frame(1)  # the screen the "model" looked at
    cmd = Command(cmd.kind, cmd.args, frame.id, 0, now())
    done = asyncio.run(execute.handle(cmd, state))
    state.metrics.close()
    return not done and ("command_blocked", "overlay") in seen and state.generation == 1


class FocusWatch(threading.Thread):
    """Notes every change of the foreground window. This test sends no input, so a change
    right after a key press or mouse click is the user's; any other change is our fault."""

    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.by_user, self.by_us = [], []
        self.start()

    def run(self) -> None:
        last = win.foreground()
        while True:
            window, idle = win.foreground(), win.seconds_since_input()
            if window != last:
                (self.by_user if idle < 0.5 else self.by_us).append(f"{win.owner(window)} ({idle:.2f} s after input)")
                last = window
            time.sleep(0.005)


def window() -> None:
    focus = FocusWatch()
    logged = {}
    o = Overlay(Feed(), lambda: None, lambda: None, lambda event, **f: logged.update(f))

    def pump(seconds: float) -> None:
        end = time.perf_counter() + seconds
        while time.perf_counter() < end:
            o.root.update()
            time.sleep(0.01)

    pump(0.3)
    style, box = win.ex_style(o.hwnd), win.rect(o.hwnd)
    width, height = win.user32.GetSystemMetrics(0), win.user32.GetSystemMetrics(1)
    check(f"size {WIDTH}x{HEIGHT} logical px, top centre, scale {o.s}",
          (box[2] - box[0], box[3] - box[1]) == (o.px(WIDTH), o.px(HEIGHT))
          and abs((box[0] + box[2]) / 2 - width / 2) <= 1 and box[1] < 20)
    check("NOACTIVATE + TOOLWINDOW, no taskbar button",
          style & win.WS_EX_NOACTIVATE and style & win.WS_EX_TOOLWINDOW and not style & win.WS_EX_APPWINDOW)
    check("always on top", style & win.WS_EX_TOPMOST and not win.is_covered(o.hwnd))

    # Another program puts its own always-on-top window over ours: we must come back.
    rival = subprocess.Popen([sys.executable, "-c", RIVAL.format(root=os.getcwd(), x=box[0] + 50, y=box[1])],
                             stdout=subprocess.PIPE, text=True)
    rival.stdout.readline()
    covered = win.is_covered(o.hwnd)
    pump(0.8)
    check(f"comes back on top (was covered: {covered})", covered and not win.is_covered(o.hwnd))

    # Is the overlay in our captures? The rival window behind it is a still, bright picture.
    region = {"left": box[0] + 50, "top": box[1], "width": 300, "height": 60}
    grab = lambda: np.asarray(observe.grab(region), dtype=int)
    behind = np.array([255, 0, 255])  # magenta
    differs = lambda: float((np.abs(grab() - behind).max(axis=2) > 8).mean())
    check(f"capture: {logged.get('capture_method')}, {differs():.1%} of the pixels differ from the window behind",
          differs() < 0.01)
    win.hide_from_capture(o.hwnd, False)
    pump(0.1)
    visible = differs()
    check(f"the same test does see the overlay without the exclusion ({visible:.0%})", visible > 0.5)
    o.hidden = False
    o._publish_rect()
    masked = grab()
    check("fallback: the area is painted grey in observe.py", (masked == 128).all())
    win.hide_from_capture(o.hwnd, True)
    o.hidden = True
    rival.wait()

    # The executor refuses to click on it, unless clicks pass through.
    at = lambda x, y: Command("click", {"x": x / (width - 1) * 1000, "y": y / (height - 1) * 1000}, 0, 0, now())
    inside, outside = at(box[0] + 60, box[1] + 20), at(box[0] + 60, box[3] + 40)
    check("click guard: inside refused, outside allowed",
          execute.on_overlay(inside, width, height) and not execute.on_overlay(outside, width, height))
    check("execute.handle() blocks it and drops the rest of the plan", refused_by_executor(inside))
    o.expand(True)
    check("click guard grows with the hover view", execute.on_overlay(outside, width, height))
    o.set_click_through(True)
    check("click-through: style set, guard off", win.ex_style(o.hwnd) & win.WS_EX_TRANSPARENT
          and not execute.on_overlay(inside, width, height))
    o.set_click_through(False)
    o.show(False)
    pump(0.1)
    hidden_ok = execute.overlay_rect is None and not win.user32.IsWindowVisible(o.hwnd)
    o.show(True)
    pump(0.2)
    style = win.ex_style(o.hwnd)
    check("hide and show again keeps all properties", hidden_ok and win.user32.IsWindowVisible(o.hwnd)
          and style & win.WS_EX_NOACTIVATE and style & win.WS_EX_TOPMOST
          and not style & win.WS_EX_TRANSPARENT and win.hide_from_capture(o.hwnd))
    note = f"; you switched windows: {focus.by_user}" if focus.by_user else ""
    check(f"focus never moved (start, rival, capture, click-through, hide, show): {focus.by_us or 'no change'}{note}",
          not focus.by_us)

    # How much time does one tick of the overlay cost?
    costs = []
    for i in range(60):
        o.feed.mic_level = (i % 10) / 10
        o.feed.on_event(now(), "transcript", {"text": "click the green save button " * (i % 4), "final": False})
        start = time.perf_counter()
        o.tick()
        o.root.update()
        costs.append((time.perf_counter() - start) * 1000)
    p50, p95 = np.percentile(costs, [50, 95])
    check(f"one redraw costs {p50:.1f} / {p95:.1f} ms (p50 / p95) in the UI thread", p95 < 16)
    o.root.destroy()


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="replace")
    logic()
    window()
    for name, ok in results:
        print("PASS" if ok else "FAIL", name)
    failed = sum(not ok for _, ok in results)
    print(f"{len(results) - failed}/{len(results)} passed")
    sys.exit(failed > 0)
