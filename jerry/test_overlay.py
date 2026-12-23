"""Test of the overlay without any real click, model or microphone.

Run:  python -m jerry.test_overlay      (shows the overlay for a few seconds)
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

from jerry import win

win.make_dpi_aware()
os.environ["DRY_RUN"] = "1"

import numpy as np  # noqa: E402

from agent.contracts import Command, Metrics, SharedState, now  # noqa: E402
from agent.core import execute, guard, observe  # noqa: E402
from jerry.feed import Feed, Status, describe  # noqa: E402
from jerry.overlay import HEIGHT, WIDTH, Overlay  # noqa: E402

# A window of another program that is also "always on top", over the same place.
RIVAL = ("import sys; sys.path.insert(0, r'{root}'); from jerry import win; win.make_dpi_aware(); "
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
    check("states: Listening, Planning, Acting", seen == ["Listening", "Listening", "Planning", "Planning", "Acting"])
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


def send_click(cmd: Command, pump) -> tuple[bool, list, int]:
    """A click through the real execute.handle(), in another thread like in the app.

    -> (executed, events, generation)"""
    out = []
    worker = threading.Thread(target=lambda: out.append(_send_click(cmd)))
    worker.start()
    while worker.is_alive():
        pump(0.01)
    return out[0]


def _send_click(cmd: Command) -> tuple[bool, list, int]:
    seen = []
    state = SharedState(metrics=Metrics("test_overlay", log_dir=tempfile.gettempdir()))
    state.metrics.subscribe(lambda t, event, f: seen.append((event, f.get("reason"))))
    frame = observe.capture_frame(1)  # the screen the "model" looked at
    cmd = Command(cmd.kind, cmd.args, frame.id, 0, now())
    done = asyncio.run(execute.handle(cmd, state))
    state.metrics.close()
    return done, seen, state.generation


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
    o._publish_rect()
    rival.wait()

    # A click of the agent goes to the window underneath, or it is refused.
    at = lambda x, y: Command("click", {"x": x / (width - 1) * 1000, "y": y / (height - 1) * 1000}, 0, 0, now())
    inside, outside = at(box[0] + 60, box[1] + 20), at(box[0] + 60, box[3] + 40)
    check("click guard: knows what is inside and outside",
          execute.on_overlay(inside, width, height) and not execute.on_overlay(outside, width, height))
    spot, hit, perform = (box[0] + 60, box[1] + 20), [], execute.perform
    execute.perform = lambda *a: hit.append(win.window_at(*spot))  # no real click: who would get it?
    os.environ["DRY_RUN"] = "0"
    before = win.window_at(*spot)
    done, events, _ = send_click(inside, pump)
    check(f"an agent click goes to the window underneath, not to the overlay ({events[-1][0]}: "
          f"{win.owner(before)} -> {[win.owner(h) for h in hit]})",
          done and before == o.hwnd and len(hit) == 1 and hit[0] != o.hwnd)
    o.agent_click = (-9999, -9999)  # as if the mouse had moved since the click
    pump(0.1)
    check("after the mouse moves, the overlay's buttons work again", win.window_at(*spot) == o.hwnd)
    refused = lambda r: not r[0] and ("command_blocked", "overlay") in r[1] and r[2] == 1 and len(hit) == 1
    execute.open_overlay = lambda on: False
    check("refused if Windows does not let it through, and the rest of the plan is dropped",
          refused(send_click(inside, pump)))
    o.hidden = False  # recordable: the model sees a grey area there
    o._publish_rect()
    check("refused if the overlay is painted grey", refused(send_click(inside, pump)))
    o.hidden = True
    o._publish_rect()
    execute.perform, os.environ["DRY_RUN"] = perform, "1"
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
    # The approval card: shown with the whole draft, hidden from capture, never clicked by the agent.
    answers = []
    o.card.on_answer = answers.append
    o.feed.on_event(now(), "approval_needed", {
        "kind": "email", "question": "Should I send it?", "phrase": "yes, send it", "wait_s": 60,
        "details": {"to": "colleague <colleague@example.com>", "subject": "project update",
                    "body": "Hi,\n\nThe demo is on Friday.\n\nBest regards", "attachments": "none"}})
    pump(0.3)
    rect = guard.card_rect
    shown = rect is not None and win.user32.IsWindowVisible(o.card.hwnd)
    body = o.card.body.get("1.0", "end").strip()
    check("approval card: shown with To, Subject and the whole body, under the pill",
          shown and "colleague@example.com" in o.card.lines.cget("text") and "demo is on Friday" in body
          and rect[1] > box[3])
    check("approval card: left out of screen captures, never takes the focus",
          o.card.hidden and win.ex_style(o.card.hwnd) & win.WS_EX_NOACTIVATE)
    in_card = Command("click", {"x": (rect[0] + 40) / (width - 1) * 1000, "y": (rect[3] - 20) / (height - 1) * 1000}, 0, 0, now())
    done, events, _ = send_click(in_card, pump)
    check("approval card: the agent's click on it is refused", not done and ("command_blocked", "approval_card") in events)
    o.card.answer(True)
    o.feed.on_event(now(), "approval_given", {"kind": "email", "question": "Should I send it?", "how": "button"})
    pump(0.2)
    check("approval card: Approve answers, then the card goes away",
          answers == [True] and guard.card_rect is None and not win.user32.IsWindowVisible(o.card.hwnd))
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
