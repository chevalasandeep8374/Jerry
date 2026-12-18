"""Execute loop: run commands from state.actions, but only if they are still valid.

Before each command we run three checks. Each one drops the command
(event "command_dropped_stale" with a reason):
  a) old_intent : made for an older intent version (the user changed their mind)
  b) too_old    : created more than 1500 ms ago
  c) ui_changed : (clicks only) the ~60x60 px screen area around the target
                  looks different now than in the frame the model looked at
                  (the button moved, a popup opened, ...). The rest of that plan
                  is cancelled too (state.cancel_all) and observe is asked for a
                  fresh frame, so the model can plan again on the new screen.
Coordinates arrive normalized 0-1000 and are converted to screen pixels here.
DRY_RUN=1 logs every command and never touches the mouse or keyboard.
Safety (not a stale check): a click outside the Windows work area, i.e. on the
taskbar, is never performed ("command_blocked"): it would open another app.
"""
from __future__ import annotations

import asyncio
import os
import sys
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pyautogui
from PIL import Image

from agent.contracts import Command, SharedState, now
from agent.core import observe

MAX_AGE_MS = float(os.getenv("MAX_COMMAND_AGE_MS", "1500"))
STALE_REGION_PX = 60   # size of the square we compare around a click target
STALE_PIXEL_DIFF = 40  # a pixel "changed" if its gray value moved more than this
STALE_THRESHOLD = float(os.getenv("STALE_THRESHOLD", "0.25"))  # fraction of changed pixels

pyautogui.FAILSAFE = True  # mouse into a screen corner = emergency stop
pyautogui.PAUSE = 0.01     # default is 0.1 s after every call: too slow for us

# One worker thread for all mouse/keyboard work, so actions never overlap.
_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="execute")


def dry_run() -> bool:
    return os.getenv("DRY_RUN", "0") == "1"


def to_pixels(x: float, y: float, screen_w: int, screen_h: int) -> tuple[int, int]:
    """0-1000 normalized -> real screen pixels (clamped to the screen)."""
    px = round(float(x) / 1000 * (screen_w - 1))
    py = round(float(y) / 1000 * (screen_h - 1))
    return min(max(px, 0), screen_w - 1), min(max(py, 0), screen_h - 1)


def ui_change_around(cmd: Command) -> float | None:
    """How much the screen around the click target changed since cmd's frame (0..1).

    Returns None if we no longer have that frame. Blocking (does a small grab).
    """
    entry = observe.recent_frames.get(cmd.frame_id)
    if entry is None:
        return None
    frame, frame_gray = entry
    px, py = to_pixels(cmd.args["x"], cmd.args["y"], frame.screen_w, frame.screen_h)

    # The square around the target, in screen pixels (clipped to the screen).
    half = STALE_REGION_PX // 2
    left, top = max(px - half, 0), max(py - half, 0)
    right, bottom = min(px + half, frame.screen_w), min(py + half, frame.screen_h)

    # The same square in the (downscaled) frame the model saw.
    sx, sy = frame.width / frame.screen_w, frame.height / frame.screen_h
    old = frame_gray[int(top * sy): max(int(bottom * sy), int(top * sy) + 1),
                     int(left * sx): max(int(right * sx), int(left * sx) + 1)]

    # The square on the screen right now, shrunk to the same size.
    region = {"left": left, "top": top, "width": right - left, "height": bottom - top}
    current = observe.grab(region).convert("L").resize((old.shape[1], old.shape[0]),
                                                       Image.BILINEAR)
    current = np.asarray(current, dtype=np.int16)
    return float(np.mean(np.abs(current - old) > STALE_PIXEL_DIFF))


def drop_reason(cmd: Command, state: SharedState) -> tuple[str | None, dict]:
    """Return (reason, details) if the command must be dropped, else (None, details)."""
    intent = state.intent.get()
    if intent is not None and cmd.intent_version < intent.version:
        return "old_intent", {"current_version": intent.version}

    age_ms = (now() - cmd.created_ts) * 1000
    if age_ms > MAX_AGE_MS:
        return "too_old", {"age_ms": round(age_ms)}

    if cmd.kind in ("click", "double_click"):
        change = ui_change_around(cmd)
        if change is not None and change > STALE_THRESHOLD:
            return "ui_changed", {"region_change": round(change, 3)}
        return None, {"region_change": None if change is None else round(change, 3)}
    return None, {}


def work_area(screen_w: int, screen_h: int) -> tuple[int, int, int, int]:
    """The screen without the Windows taskbar, as (left, top, right, bottom) pixels."""
    if sys.platform == "win32":
        import ctypes
        import ctypes.wintypes
        rect = ctypes.wintypes.RECT()
        if ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(rect), 0):  # SPI_GETWORKAREA
            if rect.right - rect.left > screen_w // 2 and rect.bottom - rect.top > screen_h // 2:
                return rect.left, rect.top, rect.right, rect.bottom
    return 0, 0, screen_w, screen_h


def outside_work_area(cmd: Command, screen_w: int, screen_h: int) -> bool:
    """Safety: never click the taskbar. A guessed click there opens another app."""
    if cmd.kind not in ("click", "double_click"):
        return False
    px, py = to_pixels(cmd.args["x"], cmd.args["y"], screen_w, screen_h)
    left, top, right, bottom = work_area(screen_w, screen_h)
    return not (left <= px < right and top <= py < bottom)


def perform(cmd: Command, screen_w: int, screen_h: int) -> None:
    """Do the action with pyautogui (or nothing in DRY_RUN). Blocking."""
    if dry_run() or cmd.kind == "done":
        return
    a = cmd.args
    if cmd.kind == "click":
        pyautogui.click(*to_pixels(a["x"], a["y"], screen_w, screen_h))
    elif cmd.kind == "double_click":
        pyautogui.doubleClick(*to_pixels(a["x"], a["y"], screen_w, screen_h))
    elif cmd.kind == "type":
        pyautogui.write(str(a["text"]))
    elif cmd.kind == "key":
        keys = a["keys"]
        if isinstance(keys, str):  # also accept "ctrl+l"
            keys = keys.split("+")
        keys = [k.strip().lower() for k in keys]
        if len(keys) == 1:
            pyautogui.press(keys[0])
        else:
            pyautogui.hotkey(*keys)
    elif cmd.kind == "scroll":
        x, y = to_pixels(a.get("x", 500), a.get("y", 500), screen_w, screen_h)
        pyautogui.scroll(int(a["amount"]), x=x, y=y)
    else:
        raise ValueError(f"unknown command kind: {cmd.kind}")


def check_and_perform(cmd: Command, state: SharedState) -> tuple[str | None, dict]:
    """Checks + action in ONE worker call, so nothing can change in between. Blocking."""
    reason, details = drop_reason(cmd, state)
    if reason is None:
        entry = observe.recent_frames.get(cmd.frame_id)
        screen_w, screen_h = (entry[0].screen_w, entry[0].screen_h) if entry \
            else observe.screen_size()
        if outside_work_area(cmd, screen_w, screen_h):
            return "outside_work_area", details
        perform(cmd, screen_w, screen_h)
    return reason, details


# Set when a "done" command is executed (main.py can exit on it).
task_done = asyncio.Event()


async def run(state: SharedState) -> None:
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(_pool, observe.screen_size)  # warm up: open the grab handle now
    while True:
        cmd = await state.actions.get()
        reason, details = await loop.run_in_executor(_pool, check_and_perform, cmd, state)
        if reason == "outside_work_area":  # safety block, not a stale command
            state.metrics.log("command_blocked", reason=reason, kind=cmd.kind, args=cmd.args,
                              frame_id=cmd.frame_id, intent_version=cmd.intent_version)
            continue
        if reason is not None:
            state.metrics.log("command_dropped_stale", reason=reason, kind=cmd.kind,
                              args=cmd.args, frame_id=cmd.frame_id,
                              intent_version=cmd.intent_version, **details)
            if reason == "ui_changed":
                # The rest of this plan (e.g. the "done" after the click) was made for
                # a screen that no longer exists: cancel it and ask for a fresh look.
                state.cancel_all("stale ui")
                observe.request_frame()
                state.state_changed.set()
            continue
        state.metrics.log("command_executed", kind=cmd.kind, args=cmd.args,
                          frame_id=cmd.frame_id, intent_version=cmd.intent_version,
                          latency_ms=round((now() - cmd.created_ts) * 1000, 1),
                          dry_run=dry_run(), **details)
        if cmd.kind == "done":
            task_done.set()
