"""How much latency does WebRTC add, compared with local mss capture?

A small always-on-top square flips black <-> white at known times. Three
detectors note when each flip becomes visible to them:

  display : a tight mss poll of just that square (~1-2 ms per grab). The screen
            itself, our reference.
  local   : full-screen mss grabs in a loop, exactly like observe.py in the
            default mode.
  webrtc  : the browser shares the screen (getDisplayMedia), aiortc decodes the
            frames: exactly the --remote path.

Each flip's delay is measured from the same moment, so the display's own lag
cancels out: webrtc - local is what WebRTC adds for the agent.

The browser is started with its debug port open, and the script calls the page's
start() through it: no clicking needed. Nothing is clicked on the desktop.

With --audio it measures the voice path instead: the page generates a tone,
and we time tone start (page clock) -> tone decoded here. The local mic has no
such transport step, so that delay is what WebRTC adds.

Usage:  python -m bench.webrtc_latency [--flips 40] [--browser edge|chrome]
        python -m bench.webrtc_latency --audio [--beeps 30]
"""
from __future__ import annotations

import argparse
import asyncio
import ctypes
import json
import os
import random
import subprocess
import tempfile
import threading
import time
import urllib.request

import numpy as np

from agent.core import observe
from agent.remote import server as remote
from bench import run_bench as rb

SQUARE = (60, 260, 160)  # left, top, size (screen pixels)
PROBE = 20               # we look at the PROBE x PROBE pixels in the middle of the square
PORT, DEBUG_PORT = 8771, 9333
BROWSERS = {
    "edge": r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    "chrome": r"C:\Program Files\Google\Chrome\Application\chrome.exe",
}


def probe_box() -> tuple[int, int, int, int]:
    left, top, size = SQUARE
    c = size // 2
    return left + c - PROBE // 2, top + c - PROBE // 2, left + c + PROBE // 2, top + c + PROBE // 2


def is_white(pixels: np.ndarray) -> bool:
    return float(pixels.mean()) > 127


class Detector:
    """Remembers when each flip (number n) was first seen."""

    def __init__(self) -> None:
        self.seen: dict[int, float] = {}
        self.last_state: bool | None = None

    def look(self, white: bool, t: float, flip_states: list[tuple[float, bool]]) -> None:
        if white == self.last_state:
            return
        self.last_state = white
        # The newest flip that has already happened and has this colour.
        for n in range(len(flip_states) - 1, -1, -1):
            flip_t, flip_white = flip_states[n]
            if flip_t <= t and flip_white == white:
                self.seen.setdefault(n, t)
                return


def start_browser(name: str, tone: bool = False, extra: list[str] | None = None) -> subprocess.Popen:
    profile = tempfile.mkdtemp(prefix="agent_webrtc_")
    return subprocess.Popen([
        BROWSERS[name], f"--remote-debugging-port={DEBUG_PORT}", f"--user-data-dir={profile}",
        "--no-first-run", "--no-default-browser-check",
        "--auto-select-desktop-capture-source=Entire screen", "--use-fake-ui-for-media-stream",
        *(extra or []),
        "--new-window", f"http://127.0.0.1:{PORT}/" + ("?noscreen&tone" if tone else "?nomic")])


async def cdp(ws_url: str, method: str, params: dict) -> dict:
    import aiohttp
    async with aiohttp.ClientSession() as session:
        async with session.ws_connect(ws_url, max_msg_size=0) as ws:
            await ws.send_json({"id": 1, "method": method, "params": params})
            async for msg in ws:
                data = json.loads(msg.data)
                if data.get("id") == 1:
                    return data


def debug_targets() -> list[dict]:
    with urllib.request.urlopen(f"http://127.0.0.1:{DEBUG_PORT}/json", timeout=2) as r:
        return json.load(r)


async def connect_browser() -> str:
    """Wait for the page, then call start() as if the user clicked (userGesture)."""
    for _ in range(100):
        try:
            page = next(t for t in debug_targets() if t.get("type") == "page" and str(PORT) in t["url"])
            break
        except Exception:
            await asyncio.sleep(0.2)
    else:
        raise RuntimeError("the browser page did not come up")
    # The agent's server may not be up yet: reload until the page script is there.
    for _ in range(40):
        check = await cdp(page["webSocketDebuggerUrl"], "Runtime.evaluate",
                          {"expression": "typeof start", "returnByValue": True})
        if check.get("result", {}).get("result", {}).get("value") == "function":
            break
        await cdp(page["webSocketDebuggerUrl"], "Page.reload", {})
        await asyncio.sleep(0.5)
    else:
        raise RuntimeError("the page script never loaded (is the agent's server running?)")
    result = await cdp(page["webSocketDebuggerUrl"], "Runtime.evaluate",
                       {"expression": "start()", "userGesture": True, "awaitPromise": True})
    if "exceptionDetails" in result.get("result", {}):
        raise RuntimeError(f"start() failed in the page: {result['result']['exceptionDetails']}")
    return page["webSocketDebuggerUrl"]


async def close_browser() -> None:
    with urllib.request.urlopen(f"http://127.0.0.1:{DEBUG_PORT}/json/version", timeout=2) as r:
        await cdp(json.load(r)["webSocketDebuggerUrl"], "Browser.close", {})


def main() -> None:
    p = argparse.ArgumentParser(description="Extra latency of WebRTC screen capture vs local mss")
    p.add_argument("--flips", type=int, default=40)
    p.add_argument("--browser", choices=list(BROWSERS), default="edge")
    p.add_argument("--audio", action="store_true", help="measure the microphone path instead")
    p.add_argument("--beeps", type=int, default=30, help="--audio: how many tones")
    args = p.parse_args()
    if args.audio:
        return main_audio(args)

    ctypes.windll.shcore.SetProcessDpiAwareness(2)  # tkinter in real pixels, like mss
    import tkinter as tk

    flips: list[tuple[float, bool]] = []  # (perf_counter, now white?)
    display, local, webrtc = Detector(), Detector(), Detector()
    x0, y0, x1, y1 = probe_box()
    stop = threading.Event()

    # --- WebRTC side: asyncio loop in a thread
    screen = remote.RemoteScreen(*observe.screen_size())
    screen.on_frame = lambda shot: webrtc.look(is_white(shot.array[y0:y1, x0:x1, :3]),
                                               shot.arrived, flips)
    ready = threading.Event()
    errors: list[str] = []

    def webrtc_thread() -> None:
        async def run() -> None:
            runner = await remote.start(screen, port=PORT)
            browser = start_browser(args.browser)
            try:
                await connect_browser()
                while screen.frames == 0:
                    await asyncio.sleep(0.05)
                ready.set()
                while not stop.is_set():
                    await asyncio.sleep(0.05)
            except Exception as exc:  # noqa: BLE001
                errors.append(str(exc))
                ready.set()
            finally:
                try:
                    await close_browser()
                except Exception:
                    browser.terminate()
                await runner.cleanup()
        asyncio.run(run())

    # --- local side: a tight probe (display) and full-screen grabs (observe-style)
    def poll_display() -> None:
        sct = observe._MSS()
        region = {"left": x0, "top": y0, "width": PROBE, "height": PROBE}
        while not stop.is_set():
            shot = sct.grab(region)
            t = time.perf_counter()
            display.look(is_white(np.frombuffer(shot.bgra, np.uint8)[::4]), t, flips)

    def poll_local() -> None:
        sct = observe._MSS()
        mon = sct.monitors[1]
        while not stop.is_set():
            shot = sct.grab(mon)
            t = time.perf_counter()
            px = np.frombuffer(shot.bgra, np.uint8).reshape(shot.height, shot.width, 4)
            local.look(is_white(px[y0:y1, x0:x1, :3]), t, flips)
            time.sleep(max(0.0, 1 / observe.FPS - (time.perf_counter() - t)))

    threading.Thread(target=webrtc_thread, daemon=True).start()
    print("waiting for the browser to share the screen...")
    if not ready.wait(40) or errors:
        stop.set()
        raise SystemExit(f"WebRTC did not start: {errors or 'timeout'}")
    print(f"WebRTC connected, {args.flips} flips...")
    for fn in (poll_display, poll_local):
        threading.Thread(target=fn, daemon=True).start()

    root = tk.Tk()
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    left, top, size = SQUARE
    root.geometry(f"{size}x{size}+{left}+{top}")
    root.configure(bg="black")
    state = {"white": False, "n": 0}

    def flip() -> None:
        if state["n"] >= args.flips:
            root.after(800, root.destroy)
            return
        state["white"] = not state["white"]
        root.configure(bg="white" if state["white"] else "black")
        root.update_idletasks()
        flips.append((time.perf_counter(), state["white"]))
        state["n"] += 1
        root.after(random.randint(350, 650), flip)  # random gap: no lock-step with frame timing

    root.after(1500, flip)
    root.mainloop()
    stop.set()
    time.sleep(0.5)

    rows = []
    for n, (t, _) in enumerate(flips):
        d, l, w = display.seen.get(n), local.seen.get(n), webrtc.seen.get(n)
        rows.append({"flip": n, "display_ms": None if d is None else round((d - t) * 1000, 1),
                     "local_ms": None if l is None else round((l - t) * 1000, 1),
                     "webrtc_ms": None if w is None else round((w - t) * 1000, 1)})
    added = [r["webrtc_ms"] - r["local_ms"] for r in rows
             if r["webrtc_ms"] is not None and r["local_ms"] is not None]
    summary = {
        "flips": len(flips), "browser": args.browser,
        "frames_received": screen.frames, "frames_skipped": screen.skipped,
        "source_size": screen.source_size, "screen_size": [screen.width, screen.height],
        "seen": {k: sum(r[k] is not None for r in rows) for k in ("display_ms", "local_ms", "webrtc_ms")},
        "display": rb.spread([r["display_ms"] for r in rows]),
        "local": rb.spread([r["local_ms"] for r in rows]),
        "webrtc": rb.spread([r["webrtc_ms"] for r in rows]),
        "added_by_webrtc": rb.spread(added),
        "added_p50_ms": rb.pct(added, 50), "added_p95_ms": rb.pct(added, 95),
    }
    with open(os.path.join(rb.BENCH, "webrtc_results.json"), "w", encoding="utf-8") as f:
        json.dump({"summary": summary, "rows": rows}, f, indent=1)
    for k, v in summary.items():
        print(f"{k:>18}: {v}")


# ---------------------------------------------------------------- microphone

class Onsets:
    """Loudness (RMS) of every 10 ms of audio, with the time it was recorded."""

    def __init__(self) -> None:
        self.windows: list[tuple[float, float]] = []  # (recorded at, rms)

    def feed(self, samples: np.ndarray, arrived: float) -> None:
        win = 160  # 10 ms at 16 kHz
        for i in range(0, len(samples) - win + 1, win):
            rms = float(np.sqrt(np.mean(samples[i:i + win].astype(np.float64) ** 2)))
            self.windows.append((arrived - (len(samples) - i) / remote.SAMPLE_RATE, rms))

    def onset_after(self, t: float, span: float = 1.0) -> float | None:
        """First window after t louder than a quarter of the loudest one in the next `span` s.

        Relative to each path's own peak, because the two paths have very different
        gain (the browser's mic has automatic gain control switched off).
        """
        near = [(wt, r) for wt, r in self.windows if t - 0.05 <= wt <= t + span]
        before = [r for wt, r in self.windows if t - 0.5 <= wt < t - 0.05]
        if not near or not before:
            return None
        peak, floor = max(r for _, r in near), float(np.median(before))
        if peak < 4 * max(floor, 1.0):
            return None  # nothing clearly louder than the background: not heard
        level = max(peak / 4, 2 * floor)
        return next(wt for wt, r in near if r >= level)


def main_audio(args) -> None:
    """WebRTC audio transport delay: tone generated in the page -> decoded here.

    The local mic path has no transport step (sounddevice hands the samples straight
    to listen.py), so this delay is what WebRTC adds for the voice. Both clocks are
    this machine's system clock (browser: performance.timeOrigin + now(), here:
    time.time()). Measured with a generated tone, not speakers + mic: on the test
    laptop the mic stops delivering while the speakers play.
    """
    received = Onsets()
    screen = remote.RemoteScreen(*observe.screen_size())
    starts: list[float] = []
    errors: list[str] = []

    async def run() -> None:
        runner = await remote.start(screen, remote.RemoteMicrophone(), port=PORT,
                                    on_audio=lambda s: received.feed(s, time.time()))
        browser = start_browser(args.browser, tone=True)
        try:
            page = await connect_browser()
            await asyncio.sleep(2.0)  # background level first
            for _ in range(args.beeps):
                result = await cdp(page, "Runtime.evaluate", {
                    "expression": "beep()", "awaitPromise": True, "returnByValue": True,
                    "userGesture": True})
                starts.append(result["result"]["result"]["value"] / 1000)
                await asyncio.sleep(random.uniform(1.0, 1.4))  # no overlap with a late tone
            await asyncio.sleep(1.0)
        except Exception as exc:  # noqa: BLE001
            errors.append(str(exc))
        finally:
            try:
                await close_browser()
            except Exception:
                browser.terminate()
            await runner.cleanup()

    asyncio.run(run())
    if errors:
        raise SystemExit(f"WebRTC audio test failed: {errors}")
    delays = []
    for t in starts:
        onset = received.onset_after(t, span=1.0)
        delays.append(None if onset is None else round((onset - t) * 1000, 1))
    summary = {
        "tones": len(starts), "browser": args.browser,
        "heard": sum(d is not None for d in delays),
        "added_by_webrtc": rb.spread(delays),
        "added_p50_ms": rb.pct(delays, 50), "added_p95_ms": rb.pct(delays, 95),
        "note": "tone starts in the page -> first decoded 10 ms window above 1/4 of its peak "
                "(encode + localhost transport + jitter buffer + decode + resample)",
    }
    with open(os.path.join(rb.BENCH, "webrtc_audio_results.json"), "w", encoding="utf-8") as f:
        json.dump({"summary": summary, "rows": delays}, f, indent=1)
    for k, v in summary.items():
        print(f"{k:>16}: {v}")


if __name__ == "__main__":
    main()
