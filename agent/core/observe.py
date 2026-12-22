"""Observe loop: watch the screen and forward only frames that CHANGED.

Back pressure, in three steps:
  1. Capture up to 30 FPS (cheap: a raw grab plus a 64x36 grayscale thumbnail).
  2. Compare the thumbnail with the last frame we SENT. If less than 1% of it
     changed, throw the capture away. No JPEG encoding, nothing sent.
  3. If it changed, encode a small JPEG and put it in state.latest_frame, a
     size-1 slot. The old frame is overwritten, never queued.
The model always sees the newest screen and never works through a backlog.

Video pause (VIDEO_PAUSE=1, the SkyDive app): while a video plays, every capture is
"changed", so we would encode pictures that nobody needs. When every capture has
changed for 2 s without a break, we stop taking pictures, until the user gives a command
(or the agent asks for a picture). Then we take one at once and go on as normal.
"""
from __future__ import annotations

import asyncio
import contextlib
import io
import os
import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

import mss
import mss.exception
import numpy as np
from PIL import Image

from agent.contracts import Frame, SharedState, now

FPS = float(os.getenv("OBSERVE_FPS", "30"))
CHANGE_THRESHOLD = float(os.getenv("CHANGE_THRESHOLD", "0.01"))  # fraction of thumbnail
MAX_SIDE = 768        # downscale so the long side is at most this many pixels
JPEG_QUALITY = 60
THUMB_SIZE = (64, 36)  # tiny grayscale image used only for change detection
PIXEL_DIFF = 16        # a thumbnail pixel "changed" if its gray value moved more than this
KEEP_FRAMES = 30       # how many sent frames to remember (for the executor's stale check)

# id -> (Frame, grayscale numpy image at JPEG size). Read by execute.py.
recent_frames: "OrderedDict[int, tuple[Frame, np.ndarray]]" = OrderedDict()

# Set by request_frame(): when a fresh frame was asked for (None = nobody asked).
_requested_at: float | None = None


def request_frame() -> None:
    """Ask for a fresh frame even if the screen barely changes (after a stale-UI drop, a scroll...).

    Only a capture that STARTS after this moment counts: one already in flight may
    still show the old screen.
    """
    global _requested_at
    _requested_at = now()


# SkyDive pause: while True, the screen is still watched but nothing is sent to the model.
paused = False

# Only if Windows cannot hide the SkyDive overlay from screen capture: its rectangle
# (left, top, right, bottom) in screen pixels, painted grey in everything we capture.
mask_rect: tuple[int, int, int, int] | None = None

VIDEO_PAUSE = os.getenv("VIDEO_PAUSE", "0") == "1"
VIDEO_SECONDS = 2.0     # every capture changed for this long, without a break = a video is playing
VIDEO_MIN_CAPTURES = 4  # and at least this many captures in that time (not one capture after a long gap)
AWAKE_S = 3.0           # after a command, keep taking pictures at least this long
video_paused = False    # True while we take no pictures because of a video

TRACE = os.getenv("TRACE") == "1"  # self-test only: also log every single capture


# mss handles are per thread, so every thread gets its own.
_local = threading.local()
_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="capture")
_MSS = getattr(mss, "MSS", None) or mss.mss  # mss >= 10.2 renamed the class


def _sct():
    if not hasattr(_local, "sct"):
        _local.sct = _MSS()
    return _local.sct


# Optional remote screen (agent/remote, --remote): an object with .latest() that
# returns the newest WebRTC frame as an mss-like shot (.bgra, .size, .width,
# .height), or None before the first frame. None = capture locally with mss.
_remote = None


def use_remote(source) -> None:
    """Take frames from a WebRTC source instead of mss (same pipeline after that)."""
    global _remote
    _remote = source


def screen_size() -> tuple[int, int]:
    mon = _sct().monitors[1]  # primary monitor
    return mon["width"], mon["height"]


def to_image(shot) -> Image.Image:
    return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")


def _hide_overlay(shot):
    """Paint mask_rect grey, so the model never sees (or clicks) the overlay."""
    if mask_rect is None:
        return shot
    raw = bytearray(shot.raw)
    pixels = np.frombuffer(raw, np.uint8).reshape(shot.height, shot.width, 4)
    left, top, right, bottom = mask_rect
    pixels[max(top - shot.top, 0):max(bottom - shot.top, 0),
           max(left - shot.left, 0):max(right - shot.left, 0)] = 128
    return type(shot)(raw, {"left": shot.left, "top": shot.top,
                            "width": shot.width, "height": shot.height})


def grab(region: dict | None = None) -> Image.Image:
    """Screenshot of the primary monitor (or of a region) as RGB. Blocking."""
    if _remote is not None and _remote.latest() is not None:  # "the screen now" = newest WebRTC frame
        img = to_image(_remote.latest())
        if region:
            img = img.crop((region["left"], region["top"], region["left"] + region["width"],
                            region["top"] + region["height"]))
        return img
    return to_image(_hide_overlay(_sct().grab(region or _sct().monitors[1])))


def thumbnail(shot) -> np.ndarray:
    """64x36 grayscale thumbnail made straight from the raw BGRA pixels (fast).

    Uses the green channel as brightness, every 3rd pixel, averaged in blocks.
    """
    pixels = np.frombuffer(shot.bgra, np.uint8).reshape(shot.height, shot.width, 4)
    gray = pixels[::3, ::3, 1]
    w, h = THUMB_SIZE
    bh, bw = gray.shape[0] // h, gray.shape[1] // w
    blocks = gray[: h * bh, : w * bw].reshape(h, bh, w, bw)
    return blocks.mean(axis=(1, 3)).astype(np.int16)


def changed_ratio(thumb: np.ndarray, last_thumb: np.ndarray | None) -> float:
    """Fraction of thumbnail pixels that changed (1.0 if there is no previous frame)."""
    if last_thumb is None:
        return 1.0
    return float(np.mean(np.abs(thumb - last_thumb) > PIXEL_DIFF))


def make_frame(img: Image.Image, frame_id: int, ts: float, ratio: float) -> Frame:
    """Downscale + JPEG-encode a capture and remember it for the stale check. Blocking."""
    if not isinstance(img, Image.Image):  # raw mss shot
        img = to_image(img)
    scale = min(1.0, MAX_SIDE / max(img.size))
    small = img.resize((round(img.width * scale), round(img.height * scale)), Image.BILINEAR)
    buf = io.BytesIO()
    small.save(buf, "JPEG", quality=JPEG_QUALITY)
    frame = Frame(id=frame_id, ts=ts, jpeg=buf.getvalue(), width=small.width,
                  height=small.height, screen_w=img.width, screen_h=img.height,
                  changed_ratio=ratio)
    recent_frames[frame_id] = (frame, np.asarray(small.convert("L"), dtype=np.int16))
    while len(recent_frames) > KEEP_FRAMES:
        recent_frames.popitem(last=False)
    return frame


def capture_frame(frame_id: int) -> Frame:
    """One full capture, no change detection. Used by the sequential baseline."""
    ts = now()
    return make_frame(grab(), frame_id, ts, 1.0)


async def fresh_frame(state: SharedState, timeout: float = 0.3) -> None:
    """If pictures are paused for a video, take one now and wait until it is there."""
    if not video_paused:
        return
    seen = state.latest_frame.seq
    request_frame()
    with contextlib.suppress(asyncio.TimeoutError):
        await asyncio.wait_for(state.latest_frame.get_newer(seen), timeout)


async def _wait_for_command(state: SharedState) -> str:
    """No pictures until the user gives a command or the agent asks for a picture."""
    seq = state.intent.seq
    while True:
        if state.intent.seq != seq:
            return "command"
        if _requested_at is not None:
            return "picture_asked"
        await asyncio.sleep(0.02)


def _capture():
    """Raw grab + thumbnail. The full image is only decoded if we decide to send it."""
    if _remote is not None:
        shot = _remote.latest()
        if shot is None:  # the browser has not sent a frame yet
            return None, None
    else:
        shot = _hide_overlay(_sct().grab(_sct().monitors[1]))
    return shot, thumbnail(shot)


async def run(state: SharedState) -> None:
    loop = asyncio.get_running_loop()
    period = 1.0 / FPS
    last_sent_thumb = None
    captured = sent = 0
    stats_t = now()
    total_captured = total_sent = 0

    global _requested_at, video_paused
    no_screen = False
    changing_since, changed_run = None, 0  # since when every capture changed, and how many
    awake_until, intent_seq = 0.0, state.intent.seq
    try:
        while True:
            start = now()
            try:
                shot, thumb = await loop.run_in_executor(_pool, _capture)
            except mss.exception.ScreenShotError as exc:
                # The PC sleeps or is locked: Windows gives no picture. Wait, do not crash.
                if not no_screen:
                    state.metrics.log("capture_failed", error=str(exc)[:150])
                no_screen = True
                await asyncio.sleep(0.5)
                continue
            if no_screen:
                no_screen = False
                state.metrics.log("capture_resumed")
            if shot is None:
                await asyncio.sleep(period)
                continue
            captured += 1
            total_captured += 1
            if TRACE:
                state.metrics.log_at(start, "capture", ms=round((now() - start) * 1000, 1))
            ratio = changed_ratio(thumb, last_sent_thumb)
            if ratio > CHANGE_THRESHOLD:
                changing_since, changed_run = changing_since or start, changed_run + 1
            else:
                changing_since, changed_run = None, 0
            if state.intent.seq != intent_seq or _requested_at is not None:
                intent_seq, awake_until = state.intent.seq, start + AWAKE_S  # a command is running

            video = changing_since is not None and start - changing_since >= VIDEO_SECONDS
            if VIDEO_PAUSE and video and changed_run >= VIDEO_MIN_CAPTURES and start > awake_until:
                video_paused = True
                state.metrics.log("video_paused", changed_captures=changed_run)
                reason = await _wait_for_command(state)
                video_paused = False
                changing_since, changed_run = None, 0
                intent_seq, awake_until = state.intent.seq, now() + AWAKE_S
                state.metrics.log("video_resumed", reason=reason)
                request_frame()  # the picture from before the pause is old: send the next one
                continue

            asked = _requested_at is not None and start >= _requested_at
            if (ratio > CHANGE_THRESHOLD or asked) and not paused:
                if asked:
                    _requested_at = None
                frame_id = state.latest_frame.seq + 1  # so Frame.id == slot.seq
                frame = await loop.run_in_executor(_pool, make_frame, shot, frame_id, start, ratio)
                state.latest_frame.put(frame)  # replaces the old frame (dropped, not queued)
                state.state_changed.set()
                last_sent_thumb = thumb
                sent += 1
                total_sent += 1
                state.metrics.log("frame_captured", frame_id=frame.id, changed_ratio=round(ratio, 4),
                                  bytes=len(frame.jpeg), capture_ms=round((now() - start) * 1000, 1))

            if now() - stats_t >= 5.0:  # every 5 s: how many captures were thrown away
                state.metrics.log("observe_stats", captured=captured, sent=sent,
                                  dropped=captured - sent)
                captured = sent = 0
                stats_t = now()

            await asyncio.sleep(max(0.0, period - (now() - start)))
    finally:  # totals for the whole run: proof of back pressure (captured vs sent)
        with contextlib.suppress(ValueError):  # the log may already be closed
            state.metrics.log("observe_stats", captured=captured, sent=sent,
                              dropped=captured - sent, final=True,
                              total_captured=total_captured, total_sent=total_sent)
