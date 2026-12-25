"""Execute loop: run commands from state.actions, but only if they are still valid.

Before each command we run three checks. Each one drops the command
(event "command_dropped_stale" with a reason):
  a) old_intent : made for an older intent version (the user changed their mind)
  b) too_old    : created more than 1500 ms ago
  c) ui_changed : (clicks only) the ~60x60 px screen area around the target
                  looks different now than in the frame the model looked at
                  (the button moved, a popup opened, ...).
                  Before dropping, we try a LOCAL RE-TARGET (no model call): look
                  for the old patch on the screen now (OpenCV template matching).
                  One confident, unique match nearby -> click there instead
                  ("command_retargeted"). Otherwise the click is dropped, the rest
                  of that plan is cancelled (state.cancel_all) and observe is asked
                  for a fresh frame, so the model can plan again on the new screen.
                  A click on a numbered element (args "element" and "name", see
                  agent/core/elements.py) is checked by name instead: Windows says what is
                  under the point now. Another name there -> dropped as "element_changed",
                  handled like ui_changed. Windows cannot say -> the picture check above.
Coordinates arrive normalized 0-1000 and are converted to screen pixels here.
DRY_RUN=1 logs every command and never touches the mouse or keyboard.
Safety (not a stale check): a click outside the Windows work area, i.e. on the
taskbar, is never performed ("command_blocked"): it would open another app.
A click on the Jerry overlay means the page underneath, because the model cannot see the
overlay: it lets this one click through, or the click is refused (reason "overlay").

Some extra kinds come only from direct.py, never from the model:
  open : {"name", "target"}         start an app or a website
  close: {"what", "title", "hwnd"}  close a tab (Ctrl+W) or a window
  minimize: {"title", "hwnd"}
  media : {"action"}                "pause", "play", "next", "previous" (next: see next_song)
  volume: {"level"} or {"change"} or {"mute"}
  switch: {"title", "hwnd"}         bring a window to the front
  say   : {"text", "problem"?, "file"?}  Jerry answers aloud (a file read out, or what is missing)
There is no kind that runs a program or a shell command, and there will not be.
"""
from __future__ import annotations

import asyncio
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import cv2
import mss
import mss.exception
import numpy as np
import pyautogui
from PIL import Image

from agent.contracts import Command, Intent, SharedState, new_version, now
from agent.core import desktop, elements, guard, media, observe, voice

from agent.core import approval  # noqa: E402  (approval imports execute too)

DIRECT_KINDS = ("open", "close", "minimize", "media", "volume", "switch", "say")
MAX_AGE_MS = float(os.getenv("MAX_COMMAND_AGE_MS", "1500"))
STALE_REGION_PX = 60   # size of the square we compare around a click target
STALE_PIXEL_DIFF = 40  # a pixel "changed" if its gray value moved more than this
STALE_THRESHOLD = float(os.getenv("STALE_THRESHOLD", "0.25"))  # fraction of changed pixels

# Local re-target of a stale click (see retarget()).
RETARGET = os.getenv("RETARGET", "1") == "1"
NEXT_WAIT_S = 2.0                 # time for the player to show the next song after "next"
TYPING_CONTROLS = (50003, 50004)  # UI Automation combo box and edit: Shift+N would type an "N"
# "Write an email for my manager" in the user's live test: the model clicked the Gmail button on
# the taskbar 9 times, every click was blocked, and Jerry said nothing. Now it stops and says why.
MAX_BLOCKED = 3
blocked = (0, 0)                  # (intent version, taskbar / overlay clicks blocked for it)
RETARGET_MIN_CONF = float(os.getenv("RETARGET_MIN_CONF", "0.9"))  # match score needed (0..1)
RETARGET_MARGIN = float(os.getenv("RETARGET_MARGIN", "0.1"))      # best must beat 2nd best by this
# Never move a click further than this. LOGICAL pixels (what the user sees): at 125%
# display scaling 400 logical px = 500 screen px. See display_scale().
RETARGET_MAX_PX = int(os.getenv("RETARGET_MAX_PX", "400"))

pyautogui.FAILSAFE = True  # mouse into a screen corner = emergency stop
pyautogui.PAUSE = 0.01     # default is 0.1 s after every call: too slow for us

# Esc pressed BY THE AGENT ("exit full screen", or the model's press_key) must not trigger the
# Esc kill switch (main.py). Until this time the kill switch ignores Esc. A real Esc from the
# user in the same 0.3 s is the only one that is missed.
OWN_ESC_S = 0.3
own_esc_until = 0.0
performing = threading.Event()  # set while the agent's own mouse / keys act (approval.button checks it)
last_refusal = ""               # why the last command was refused: "needs_approval", "secret", ...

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
        if cmd.args.get("element") and cmd.args.get("name"):
            w, h = observe.screen_size()
            if not on_overlay(cmd, w, h):  # under our overlay Windows would name the overlay
                there = elements.check(to_pixels(cmd.args["x"], cmd.args["y"], w, h), cmd.args["name"])
                if there is not None:  # Windows knows what is there: that decides, not the picture
                    return (None if there else "element_changed"), {"element_there": there}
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


# Set by the Jerry overlay: its rectangle (left, top, right, bottom) in screen pixels,
# or None when it is hidden or lets clicks through.
overlay_rect: tuple[int, int, int, int] | None = None
# Also set by the overlay: open_overlay(True) lets the mouse through it and says if that worked,
# open_overlay(False) ends it. None = not possible, so clicks on the overlay are refused.
open_overlay = None


def on_overlay(cmd: Command, screen_w: int, screen_h: int) -> bool:
    """Is this click aimed at a place that our own overlay covers?"""
    if overlay_rect is None or cmd.kind not in ("click", "double_click"):
        return False
    px, py = to_pixels(cmd.args["x"], cmd.args["y"], screen_w, screen_h)
    left, top, right, bottom = overlay_rect
    return left <= px < right and top <= py < bottom


def display_scale() -> float:
    """Windows display scaling: 1.0 = 100%, 1.25 = 125%. Screen px = logical px * scale.

    If this process were not DPI-aware, Windows would report 1.0 here and also give
    us logical screen coordinates, so the limit would still be right.
    """
    if sys.platform == "win32":
        import ctypes
        return ctypes.windll.user32.GetDpiForSystem() / 96
    return 1.0


def retarget(cmd: Command) -> tuple[Command | None, dict]:
    """Find where the click target went, without asking the model. Blocking.

    Take the patch around the target from the frame the model saw, search for it
    on the screen now (within RETARGET_MAX_PX logical pixels), and accept the best match only if
    it is confident (>= RETARGET_MIN_CONF) and unique (beats every other spot by
    RETARGET_MARGIN): a lookalike button makes it ambiguous, and then we drop.
    Returns (moved command or None, details for the log).
    """
    entry = observe.recent_frames.get(cmd.frame_id)
    if entry is None:
        return None, {}
    frame, frame_gray = entry
    w, h = frame.screen_w, frame.screen_h
    sx, sy = frame.width / w, frame.height / h  # screen pixels -> frame pixels
    px, py = to_pixels(cmd.args["x"], cmd.args["y"], w, h)

    # 1. The patch the model saw, in frame pixels.
    half = STALE_REGION_PX // 2
    l0, t0 = max(int((px - half) * sx), 0), max(int((py - half) * sy), 0)
    r0 = min(int((px + half) * sx), frame.width)
    b0 = min(int((py + half) * sy), frame.height)
    patch = frame_gray[t0:b0, l0:r0].astype(np.uint8)
    if patch.shape[0] < 8 or patch.shape[1] < 8 or patch.std() < 3:
        return None, {"retarget": "flat_patch"}  # nothing recognisable to look for

    # 2. The screen now, around the old target, inside the usable area, at frame scale.
    left, top, right, bottom = work_area(w, h)
    scale = display_scale()
    limit = round(RETARGET_MAX_PX * scale)  # logical -> screen pixels
    reach = limit + half
    sl, st = max(px - reach, left), max(py - reach, top)
    sr, sb = min(px + reach, right), min(py + reach, bottom)
    shot = observe.grab({"left": sl, "top": st, "width": sr - sl, "height": sb - st}).convert("L")
    shot = shot.resize((max(1, round((sr - sl) * sx)), max(1, round((sb - st) * sy))),
                       Image.BILINEAR)
    hay = np.asarray(shot, dtype=np.uint8)
    if hay.shape[0] < patch.shape[0] or hay.shape[1] < patch.shape[1]:
        return None, {}

    # 3. Best match, and the best match somewhere else (uniqueness).
    scores = cv2.matchTemplate(hay, patch, cv2.TM_CCOEFF_NORMED)
    _, best, _, (bx, by) = cv2.minMaxLoc(scores)
    ph, pw = patch.shape
    others = scores.copy()
    others[max(by - ph, 0):by + ph + 1, max(bx - pw, 0):bx + pw + 1] = -1.0
    second = float(others.max())
    details = {"confidence": round(float(best), 3), "second_best": round(second, 3),
               "scale": scale, "limit_px": limit}
    if best < RETARGET_MIN_CONF or best - second < RETARGET_MARGIN:
        return None, details  # not sure: let the model look again

    # 4. The new click point: same offset inside the patch as before.
    nx = round(sl + bx / sx + (px - l0 / sx))
    ny = round(st + by / sy + (py - t0 / sy))
    moved = ((nx - px) ** 2 + (ny - py) ** 2) ** 0.5
    if moved > limit or not (left <= nx < right and top <= ny < bottom):
        return None, details
    new_args = dict(cmd.args, x=round(nx * 1000 / (w - 1), 1), y=round(ny * 1000 / (h - 1), 1))
    details.update(distance_px=round(moved), distance_logical=round(moved / scale), from_px=[px, py], to_px=[nx, ny])
    return Command(kind=cmd.kind, args=new_args, frame_id=cmd.frame_id,
                   intent_version=cmd.intent_version, created_ts=cmd.created_ts), details


def next_song() -> threading.Thread:
    """Skip to the next song now. YouTube in a browser sometimes ignores Windows' "next": a
    thread checks, and if the song did not change it presses YouTube's own key (see youtube_next).
    The thread does not hold up the action (its time is the time of the "next")."""
    before = media.now_playing()[0]
    media.control("next")
    watcher = threading.Thread(target=youtube_next, args=(before,), daemon=True, name="next-song")
    watcher.start()
    return watcher


def youtube_next(before: str) -> str:
    """The song is still `before` after NEXT_WAIT_S: press Shift+N in the window that shows the
    video, then bring back the window that was in front. Returns what was done (for the tests)."""
    end = time.monotonic() + NEXT_WAIT_S
    while time.monotonic() < end:
        time.sleep(0.25)
        if media.now_playing()[0] != before:
            return "next"
    if not before:
        return "next"
    # Only the tab in front of a window gets keys: its title shows the video's title. While an
    # ad plays, the player's title is the ad's: then the ONE window with YouTube in front is used.
    youtube = [w for w in desktop.list_windows() if w.is_browser and "- youtube" in w.title.lower()]
    player = next((w for w in youtube if before[:25].lower() in w.title.lower()), None)
    if player is None and len(youtube) == 1:
        player = youtube[0]
    if player is None:
        return "next (the video is not the tab in front: no key pressed)"
    front = desktop.foreground()
    if not desktop.focus_window(player.hwnd):
        return "next (could not bring the video forward)"
    if guard.focused().control in TYPING_CONTROLS:
        done = "next (a text box has the focus: no key pressed)"
    else:
        pyautogui.hotkey("shift", "n")
        done = "next + shift+n"
    if front and front != player.hwnd:
        time.sleep(0.3)
        desktop.focus_window(front)
    return done


def perform(cmd: Command, screen_w: int, screen_h: int) -> None:
    """Do the action with pyautogui (or nothing in DRY_RUN). Blocking."""
    a = cmd.args
    if cmd.kind == "say":  # no mouse, no keys: also in DRY_RUN
        voice.say(a["text"])
        return
    if dry_run() or cmd.kind == "done":
        return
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
        if {"esc", "escape"} & set(keys):
            global own_esc_until
            own_esc_until = now() + OWN_ESC_S
        if len(keys) == 1:
            pyautogui.press(keys[0])
        else:
            pyautogui.hotkey(*keys)
    elif cmd.kind == "scroll":
        x, y = to_pixels(a.get("x", 500), a.get("y", 500), screen_w, screen_h)
        pyautogui.scroll(int(a["amount"]), x=x, y=y)
    elif cmd.kind == "open":
        desktop.open_target(a["target"])
    elif cmd.kind == "minimize":
        desktop.minimize_window(a["hwnd"])
    elif cmd.kind == "switch":
        desktop.switch_to(a["hwnd"])
    elif cmd.kind == "media" and a["action"] == "next":
        next_song()
    elif cmd.kind == "media":
        media.control(a["action"])
    elif cmd.kind == "volume":
        media.set_volume(**a)
    elif cmd.kind == "close" and a["what"] == "window":
        desktop.close_window(a["hwnd"])
    elif cmd.kind == "close":
        # Ctrl+W goes to whatever window is in front, so be sure it is the right one.
        if not desktop.focus_window(a["hwnd"]):
            raise desktop.DesktopError("could not bring the window to the front")
        pyautogui.hotkey("ctrl", "w")
    else:
        raise ValueError(f"unknown command kind: {cmd.kind}")


def check_and_perform(cmd: Command, state: SharedState) -> tuple[str | None, dict, Command]:
    """Checks + action in ONE worker call, so nothing can change in between. Blocking.

    Returns (drop reason or None, details, the command that ran: maybe re-targeted).
    """
    generation = state.generation  # "Hey Jerry, stop" during the checks (they can take 1 s): no action
    try:
        reason, details = drop_reason(cmd, state)
    except mss.exception.ScreenShotError:
        return "no_screen", {}, cmd  # the PC is locked: never act blindly
    if reason == "ui_changed" and RETARGET:
        moved, found = retarget(cmd)
        details.update(found)
        if moved is not None:
            cmd, reason = moved, None
            details["retargeted"] = True
    if reason is None:
        entry = observe.recent_frames.get(cmd.frame_id)
        screen_w, screen_h = (entry[0].screen_w, entry[0].screen_h) if entry \
            else observe.screen_size()
        if outside_work_area(cmd, screen_w, screen_h):
            return "outside_work_area", details, cmd
        under = on_overlay(cmd, screen_w, screen_h)
        if under and open_overlay is None:
            return "overlay", details, cmd
        if under:
            details["under_overlay"] = True
        # The last look (agent/core/guard.py): approval needed? a password? Jerry's own card?
        intent = state.intent.get()
        point = to_pixels(cmd.args["x"], cmd.args["y"], screen_w, screen_h) \
            if cmd.kind in ("click", "double_click") else None
        block = guard.check(cmd.kind, cmd.args, intent.text if intent else "", point)
        if guard.last_window:
            details["window"] = guard.last_window  # where it went: in the log, for the next bug
        if block and block.need and approval.take(block.need.fingerprint):
            block = None  # the user approved exactly this action just now
        if block:
            return block.reason, {"block": block}, cmd
        if state.generation != generation:
            return "cancelled", details, cmd  # cancelled while we checked: never act after a stop
        through = under and not dry_run()
        try:
            if through and not open_overlay(True):
                return "overlay", details, cmd  # never press the overlay's own buttons
            performing.set()
            perform(cmd, screen_w, screen_h)
        except (desktop.DesktopError, OSError) as exc:  # e.g. the app does not start
            if cmd.kind not in DIRECT_KINDS:
                raise
            return "desktop_failed", {"error": str(exc)[:150]}, cmd
        finally:
            performing.clear()
            if through:
                open_overlay(False)
    return reason, details, cmd


# Set when a "done" command is executed (main.py can exit on it).
task_done = asyncio.Event()


async def handle(planned: Command, state: SharedState) -> bool:
    """Check and run ONE command and log the result. True if it was executed."""
    start = now()
    reason, details, cmd = await asyncio.get_running_loop().run_in_executor(
        _pool, check_and_perform, planned, state)
    if details.get("retargeted"):
        state.metrics.log("command_retargeted", kind=cmd.kind, from_args=planned.args,
                          args=cmd.args, frame_id=cmd.frame_id,
                          intent_version=cmd.intent_version, **details)
    if reason == "desktop_failed":  # a direct command that Windows refused
        state.metrics.log("command_blocked", reason=reason, kind=cmd.kind, args=cmd.args,
                          frame_id=cmd.frame_id, intent_version=cmd.intent_version, **details)
        return False
    global last_refusal
    last_refusal = reason or ""
    if reason in ("needs_approval", "secret", "approval_card"):
        block = details["block"]
        need = block.need
        state.metrics.log("command_blocked", reason=reason, kind=cmd.kind, args=cmd.args,
                          frame_id=cmd.frame_id, intent_version=cmd.intent_version,
                          question=need.question if need else "", **(need.details if need else {}))
        state.cancel_all(reason)  # the model's plan stops here
        state.intent.put(Intent("", new_version(cmd.intent_version), True, now()))
        if need is not None:
            approval.ask(approval.for_command(cmd, need, state))
        elif block.say:
            voice.say(block.say)
        return False
    if reason in ("outside_work_area", "overlay"):  # safety block, not a stale command
        state.metrics.log("command_blocked", reason=reason, kind=cmd.kind, args=cmd.args,
                          frame_id=cmd.frame_id, intent_version=cmd.intent_version)
        # The rest of the plan (often "done") assumed this click happened: drop it
        # and let the model look again (it is told the click was blocked) ...
        state.cancel_all("click blocked")
        global blocked
        count = blocked[1] + 1 if blocked[0] == cmd.intent_version else 1
        blocked = (cmd.intent_version, count)
        if count >= MAX_BLOCKED:  # ... but not for ever: give up and tell the user
            state.intent.put(Intent("", new_version(cmd.intent_version), True, now()))
            where = "the taskbar" if reason == "outside_work_area" else "my own window"
            state.metrics.log("task_given_up", reason="clicks blocked", where=where, count=count,
                              intent_version=cmd.intent_version)
            voice.say(f"I kept trying to click {where}, and I don't click there. "
                      "Please say it another way, for example 'open' and the app's name.")
            return False
        observe.request_frame()
        state.state_changed.set()
        return False
    if reason is not None:
        state.metrics.log("command_dropped_stale", reason=reason, kind=cmd.kind,
                          args=cmd.args, frame_id=cmd.frame_id,
                          intent_version=cmd.intent_version, **details)
        if reason in ("ui_changed", "element_changed"):
            # The rest of this plan (e.g. the "done" after the click) was made for
            # a screen that no longer exists: cancel it and ask for a fresh look.
            state.cancel_all("stale ui")
            observe.request_frame()
            state.state_changed.set()
        return False
    state.metrics.log("command_executed", kind=cmd.kind, args=cmd.args,
                      frame_id=cmd.frame_id, intent_version=cmd.intent_version,
                      latency_ms=round((now() - cmd.created_ts) * 1000, 1),
                      exec_ms=round((now() - start) * 1000, 1),  # checks + action
                      dry_run=dry_run(), **details)
    if cmd.kind == "done":
        task_done.set()
    return True


async def run(state: SharedState) -> None:
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(_pool, observe.screen_size)  # warm up: open the grab handle now
    while True:
        await handle(await state.actions.get(), state)
