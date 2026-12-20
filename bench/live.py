"""Try the agent yourself, with your own voice, on the test page.

Opens the test page, starts the real voice agent (python -m agent.main) and prints
what it heard, what it did and how long it took. Press Esc to stop everything.

    python -m bench.live          # REAL clicks
    python -m bench.live --dry    # only shows what it would do
    python -m bench.live --wake   # only obey sentences that start with "Agent"
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time

import yaml

from bench import run_bench as rb

ACTIONS = ("click", "double_click", "type", "key", "scroll")


def mic_level() -> float:
    """Loudest 0.1 s of 3 seconds of microphone sound."""
    import numpy as np
    import sounddevice as sd
    x = sd.rec(3 * 16000, samplerate=16000, channels=1, dtype="int16")
    sd.wait()
    return float(np.sqrt((x.astype(float).reshape(-1, 1600) ** 2).mean(axis=1)).max())


def describe(e: dict, last: dict) -> str | None:
    """One log event -> one line for the user (None = not interesting)."""
    name = e["event"]
    if name == "stt_connected":
        return ("READY. Just talk: 'Open YouTube.'  'Close this tab.'  'Click the green Save button.'\n"
                "       'Stop' cancels, 'Stop listening' pauses, 'Start listening' continues. Esc = end.")
    if name == "audio_end":
        last["audio_end"], last["first"] = e["t"], True
    elif name == "speech_ignored" and e.get("text"):
        why = {"no_wake_word": "no 'Agent' at the start",
               "not_a_command": "not a command", "not_listening": "paused: say 'Start listening'",
               "wake_only": "only 'Agent': say the command without a pause"}.get(e.get("reason"), e.get("reason"))
        return f"ignored: \"{e['text']}\" ({why})"
    elif name == "not_listening":
        return "PAUSED. Say 'Start listening' to continue."
    elif name == "listening":
        return "LISTENING again."
    elif name == "speech_end":
        return f"HEARD: \"{e.get('text')}\""
    elif name == "intent_changed":
        return f"changed to: \"{e.get('text')}\""
    elif name == "command_retargeted":
        return f"button moved {e.get('distance_px')} px, following it"
    elif name == "command_dropped_stale" and e.get("kind") != "done":
        return f"dropped old {e.get('kind')} ({e.get('reason')}), looking again"
    elif name == "command_blocked":
        return f"blocked {e.get('kind')}: {e.get('reason')} {e.get('error', '')}".rstrip()
    elif name in ("stt_error", "infer_error", "live_stream_error", "ptt_unavailable"):
        return f"ERROR {name}: {str(e.get('error'))[:150]}"
    elif name == "command_executed":
        if e["kind"] == "done":
            return "done.\n"
        a = e.get("args") or {}
        what = {"open": a.get("name"), "close": f"{a.get('what')} \"{a.get('title')}\"",
                "minimize": a.get("title"), "media": a.get("action")}.get(e["kind"], a)
        line = f"ACTION: {e['kind']} {what}" + (" (dry run)" if e.get("dry_run") else "")
        if last.pop("first", False):  # only the first action after you stopped talking
            line += f"\n  >> {(e['t'] - last['audio_end']) * 1000:,.0f} ms after you stopped talking"
        return line
    return None


def pin_window_right() -> None:
    """Keep this console visible on the right, next to the page's content (Windows)."""
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND] + [ctypes.c_int] * 4 + [wintypes.UINT]
    ctypes.windll.kernel32.GetConsoleWindow.restype = wintypes.HWND
    hwnd = ctypes.windll.kernel32.GetConsoleWindow()
    w, h = u.GetSystemMetrics(0), u.GetSystemMetrics(1)
    if hwnd:
        u.SetWindowPos(hwnd, wintypes.HWND(-1), int(w * 0.775), int(h * 0.12), int(w * 0.2), int(h * 0.7), 0)


def main() -> None:
    p = argparse.ArgumentParser(description="Try the agent live with your voice")
    p.add_argument("--dry", action="store_true", help="never click, only show the actions")
    p.add_argument("--wake", action="store_true", help="wake word mode: only obey 'Agent, ...'")
    p.add_argument("--timeout", type=float, default=600.0, help="stop by itself after this many seconds")
    args = p.parse_args()
    from dotenv import load_dotenv
    load_dotenv(os.path.join(rb.ROOT, ".env"))

    import sounddevice as sd
    print(f"Microphone: {sd.query_devices(kind='input')['name']}  (Windows Settings > Sound > Input)")
    print("Mic test: count 'one, two, three, four' NOW (3 s)...")
    level = mic_level()
    print(f"mic level {level:.0f} " + ("OK" if level >= 300 else "- TOO QUIET: words will be missed. Move closer or pick another mic."))

    with open(os.path.join(rb.BENCH, "tasks.yaml"), encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    page = rb.Page()
    server = rb.start_server(page, int(cfg.get("port", 8765)))
    page.start_run("live")  # the page shows "Clicked: ..." only during a run
    rb.open_test_page(cfg["url"])
    pin_window_right()

    run = time.strftime("live_%Y%m%d_%H%M%S")
    log_path = os.path.join(rb.LOGS, f"{run}.jsonl")
    env = dict(os.environ, DRY_RUN="1" if args.dry else "0", ACTIVATION="wake" if args.wake else "talk")
    print("Starting..." + (" (dry run)" if args.dry else " REAL CLICKS. Esc = stop"))
    proc = subprocess.Popen([sys.executable, "-m", "agent.main", "--run", run,
                             "--timeout", str(args.timeout)], cwd=rb.ROOT, env=env)
    last: dict = {}
    seen = 0
    try:
        while True:
            ended = proc.poll() is not None  # checked first, so the last lines are still read
            events = rb.read_log(log_path)
            for e in events[seen:]:
                line = describe(e, last)
                if line:
                    print(line, flush=True)
            seen = len(events)
            if ended:
                break
            time.sleep(0.1)
    except KeyboardInterrupt:
        pass
    finally:
        if proc.poll() is None:
            proc.kill()
        server.shutdown()
    print("Stopped.")


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="replace")
    main()
