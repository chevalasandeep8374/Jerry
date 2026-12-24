"""Spec tasks 2 and 3, LIVE: real speech-to-text, real model, REAL clicks (DRY_RUN=0).

A fake microphone plays a Windows voice (your microphone is not used):
    "Hey Jerry, open YouTube, search for lo-fi music and play the first video"     (task 2)
    ... 45 s ...
    "Hey Jerry, open Notepad, set the volume to 40 percent and play the next song" (task 3)
One round = both tasks in one agent run. After each round the runner cleans up: it closes the
browser tabs Jerry opened (counted in its log), Notepad windows that were not open before,
and puts the volume back. Esc stops the agent.

Measured per task: success (checked on the PC, not only Jerry's word), end of speech -> first
action, end of speech -> task finished, model calls, tokens.

Run:  python -m bench.live_tasks 5        (about 2 minutes per round; leave the PC alone)
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time

LOGS = os.path.join("bench", "logs")
T2 = "Hey Jerry, open YouTube, search for lo-fi music and play the first video"
T3 = "Hey Jerry, open Notepad, set the volume to 40 percent and play the next song"
GAP_S, TAIL_S = 45.0, 30.0
BROWSERS = ("chrome", "msedge", "brave", "firefox", "opera")


def child(run: str) -> None:
    """One round, in its own process (a clean agent every round)."""
    os.environ.update(ACTIVATION="jerry", DRY_RUN="0", JERRY_SPEAK="0")
    from dotenv import load_dotenv
    load_dotenv()
    os.environ["DRY_RUN"] = "0"
    import asyncio
    from agent import main as agent_main
    from agent.contracts import now
    from agent.core import desktop, media
    from bench.test_assistant import FakeMic, build
    from bench.wake.synth import RATE, say, voices

    # bench.test_assistant (imported above) sets DRY_RUN=1 and FOLLOW_UP_S=4 for its own test.
    os.environ.update(DRY_RUN="0", FOLLOW_UP_S="15")
    import faulthandler  # a crash inside Windows code: Python prints nothing else
    stacks = open(os.path.join(LOGS, run + ".stacks.txt"), "w")
    # Not faulthandler.dump_traceback_later: it reads the other threads while they run, and
    # crashed the agent itself (access violation in a live round).
    faulthandler.enable(file=stacks)
    voice = [v for v in voices() if "Heera" in v][0]
    audio, ends = build([2.0, ("t2", say(T2, voice)), GAP_S, ("t3", say(T3, voice)), TAIL_S])
    mic = FakeMic(audio)
    sys.modules["sounddevice"] = mic.module()
    seen: list = []

    def look(label: str, delay: float = 4.0) -> None:
        """What is on the PC now (in a thread: a metrics subscriber must not wait)."""
        def run_look() -> None:
            time.sleep(delay)  # the video / the next song needs a moment to start
            windows = desktop.list_windows()
            front = windows[0] if windows and windows[0].hwnd == desktop.foreground() else None
            seen.append({"label": label, "t": now(), "playing": media.now_playing(), "volume": media.get_volume(),
                         "front": front.title if front else "", "notepad": [w.title for w in windows if w.exe == "notepad"],
                         "windows": [f"{w.exe}: {w.title[:60]}" for w in windows[:6]]})
            try:  # a picture to look at later (git-ignored: it can show private windows)
                import mss, mss.tools
                with (getattr(mss, "MSS", None) or mss.mss)() as grab:
                    shot = grab.grab(grab.monitors[1])
                    mss.tools.to_png(shot.rgb, shot.size, output=os.path.join(LOGS, f"{run}_{len(seen)}.png"))
            except Exception as error:  # the numbers above still count
                print("screenshot failed:", error)
        threading.Thread(target=run_look, daemon=True).start()

    original_main = agent_main.build_loops

    def build_loops(state, args):
        state.metrics.subscribe(lambda t, e, f: look(f"finished {len(seen)}") if e == "task_finished" else None)
        state.metrics.subscribe(lambda t, e, f: look("first plan of task 3", 0.0)
                                if e == "plan_made" and "notepad" in str(f.get("steps")).lower() else None)
        return original_main(state, args)
    agent_main.build_loops = build_loops

    asyncio.run(agent_main.main(agent_main.parse_args(["--run", run, "--timeout", f"{len(audio) / RATE + 5:.0f}"])))
    time.sleep(5)
    at = lambda sample: mic.started + sample / RATE  # noqa: E731
    with open(os.path.join(LOGS, run + ".looks.json"), "w", encoding="utf-8") as f:
        json.dump({"ends": {k: [at(a), at(b)] for k, (a, b) in ends.items()}, "looks": seen}, f, indent=1)


def all_windows() -> dict[int, tuple[str, str]]:
    """Every app window, minimized ones too: {hwnd: (exe, title)}."""
    import ctypes
    from ctypes import wintypes

    import psutil
    u, found = ctypes.windll.user32, {}

    def one(hwnd, _):
        title = ctypes.create_unicode_buffer(300)
        if u.IsWindowVisible(hwnd) and not u.GetWindow(hwnd, 4) and u.GetWindowTextW(hwnd, title, 300):
            pid = wintypes.DWORD()
            u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            try:
                exe = psutil.Process(pid.value).name().lower().removesuffix(".exe")
            except psutil.Error:
                exe = ""
            found[hwnd] = (exe, title.value)
        return True
    u.EnumWindows(ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)(one), 0)
    return found


def _uia():
    import comtypes.client
    comtypes.client.GetModule("UIAutomationCore.dll")
    from comtypes.gen import UIAutomationClient as U
    return U, comtypes.client.CreateObject(U.CUIAutomation._reg_clsid_, interface=U.IUIAutomation)


def tabs(hwnd: int) -> list:
    """The browser tabs of a window (UI Automation elements; .CurrentName = the tab's title).
    Only the tab strip's tabs (class "Tab"), not tabs inside a web page (YouTube's "All", "For you")."""
    try:
        U, uia = _uia()
        condition = uia.CreatePropertyCondition(U.UIA_ControlTypePropertyId, U.UIA_TabItemControlTypeId)
        found = uia.ElementFromHandle(hwnd).FindAll(U.TreeScope_Descendants, condition)
        return [t for t in (found.GetElement(i) for i in range(found.Length)) if t.CurrentClassName == "Tab"]
    except Exception:
        return []


def snapshot() -> dict:
    from agent.core import media
    windows = all_windows()
    return {"windows": windows, "volume": media.get_volume()[0],
            "tabs": {h: [t.CurrentName for t in tabs(h)] for h, (exe, _) in windows.items() if exe in BROWSERS}}


def close_new_tabs(hwnd: int, old: list[str]) -> list[str]:
    """In a browser window that was open before: close the tabs Jerry added. Chrome adds them at
    the END, so only tabs after the old count are closed, and only while the old tabs are still
    in their places (names cut short: Chrome adds "- Audio playing", "- High memory usage").
    The last tab is selected, the window title checked, then Ctrl+W."""
    import ctypes

    import pyautogui
    from agent.core import desktop
    U, _ = _uia()
    u, done = ctypes.windll.user32, []
    short = lambda name: name.split(" \u2013 ")[0][:12]  # noqa: E731  ("YouTube – Audio playing")
    if len(tabs(hwnd)) <= len(old):
        return done
    was_minimized = bool(u.IsIconic(hwnd))
    desktop.switch_to(hwnd)
    time.sleep(1.0)
    for _ in range(10):
        now_tabs = tabs(hwnd)
        if len(now_tabs) <= len(old):
            break
        if [short(t.CurrentName) for t in now_tabs[:len(old)]] != [short(n) for n in old]:
            done.append("the old tabs moved: nothing more closed")
            break
        tab = now_tabs[-1]
        name = tab.CurrentName
        try:
            tab.GetCurrentPattern(U.UIA_SelectionItemPatternId).QueryInterface(
                U.IUIAutomationSelectionItemPattern).Select()
        except Exception:
            done.append(f"could not select tab '{name[:30]}': left open")
            break
        time.sleep(0.7)
        title = all_windows().get(hwnd, ("", ""))[1]
        if desktop.foreground() != hwnd or not title.startswith(short(name)):
            done.append(f"tab '{name[:30]}' not in front: left open")
            break
        pyautogui.hotkey("ctrl", "w")
        done.append(f"closed tab: {name[:40]}")
        time.sleep(0.8)
    if was_minimized:
        desktop.minimize_window(hwnd)
    return done


def clean_up(before: dict) -> list[str]:
    """Close only what Jerry opened in this round, and put the volume back.
    - a NEW browser or Notepad window: closed (a Notepad with unsaved text "*..." is left alone);
    - in a browser window that was already open: only the tabs that are new are closed.
    Everything else is left as it is, and reported."""
    from agent.core import desktop, media
    done = []
    for hwnd, (exe, title) in all_windows().items():
        new = hwnd not in before["windows"]
        if new and exe == "notepad" and title.startswith("*"):
            done.append(f"LEFT OPEN (unsaved text): {title[:40]}")
        elif new and (exe == "notepad" or exe in BROWSERS):
            desktop.close_window(hwnd)
            done.append(f"closed {exe}: {title[:40]}")
        elif exe in BROWSERS:
            done += close_new_tabs(hwnd, before["tabs"].get(hwnd, []))
    time.sleep(1.0)
    media.set_volume(level=before["volume"])
    done.append(f"volume {before['volume']}")
    return done


def measure(run: str) -> list[dict]:
    events = [json.loads(line) for line in open(os.path.join(LOGS, run + ".jsonl"), encoding="utf-8")]
    extra = json.load(open(os.path.join(LOGS, run + ".looks.json"), encoding="utf-8"))
    ends, looks = extra["ends"], extra["looks"]
    rows = []
    for name, until in (("t2", ends["t3"][0]), ("t3", float("inf"))):
        start, end = ends[name]
        mine = [e for e in events if start <= e["t"] < until]
        # speech-to-text may cut the sentence: then there are 2 tasks; the last one ends the request
        finished = next((e for e in reversed(mine) if e["event"] == "task_finished"), None)
        acts = [e for e in mine if e["event"] == "command_executed" and e["kind"] != "done"]
        first = acts[0] if acts else None  # often before the sentence ends: "open ..." starts early
        after_end = next((e for e in acts if e["t"] >= end), None)
        calls = sum(1 for e in mine if e["event"] == "model_request_sent")
        usage = [e for e in mine if e["event"] == "model_usage"]
        heard = [e["text"] for e in mine if e["event"] == "transcript" and e.get("final")]
        steps_done = [e["goal"] for e in mine if e["event"] == "step_done"]
        after = [lk for lk in looks if lk["label"].startswith("finished") and start <= lk["t"] < until]
        look = after[-1] if after else {}
        if name == "t2":
            playing = look.get("playing") or ["", False]
            front = look.get("front", "").lower()
            ok_screen = bool(playing[1]) and "youtube" in front and not front.startswith("lo-fi music")
            why = f"playing={playing[1]} '{playing[0][:40]}', front='{look.get('front', '')[:50]}'"
        else:
            before = next((lk for lk in looks if lk["label"] == "first plan of task 3"), {})
            old_title = (before.get("playing") or [""])[0]
            new_title, playing = look.get("playing") or ["", False]
            # Jerry's Notepad is a new "Untitled" one; it may be behind the player after "next song"
            notepad = any(t.startswith("Untitled") for t in look.get("notepad", []))
            ok_screen = notepad and look.get("volume", [0])[0] == 40 and new_title != old_title
            why = (f"notepad open={notepad}, volume={look.get('volume', ['?'])[0]}, "
                   f"song '{old_title[:25]}' -> '{new_title[:25]}'")
        rows.append({
            "task": 2 if name == "t2" else 3, "ok": bool(finished and finished["ok"] and ok_screen),
            "jerry_said_ok": bool(finished and finished["ok"]), "screen": why,
            "first_action_ms": round((first["t"] - end) * 1000) if first else None,
            "first_action_after_end_ms": round((after_end["t"] - end) * 1000) if after_end else None,
            "total_s": round(finished["t"] - end, 1) if finished else None,
            "model_calls": calls, "input_tokens": sum(e.get("input_tokens") or 0 for e in usage),
            "output_tokens": sum(e.get("output_tokens") or 0 for e in usage),
            "heard": heard, "steps_done": steps_done,
            "why_not": finished.get("why", "") if finished and not finished["ok"] else ("" if finished else "not finished"),
        })
    return rows


def main(rounds: int) -> int:
    all_rows = []
    for r in range(1, rounds + 1):
        run = f"p7_tasks_{r}"
        for old in os.listdir(LOGS):  # this runner's files from an earlier try (the log appends)
            if old.startswith(run + ".") or old.startswith(run + "_"):
                os.remove(os.path.join(LOGS, old))
        before = snapshot()
        print(f"round {r}/{rounds} ...", flush=True)
        child = subprocess.run([sys.executable, "-m", "bench.live_tasks", "--child", run], check=False,
                               env=dict(os.environ, PYTHONIOENCODING="utf-8"))
        events = [json.loads(line) for line in open(os.path.join(LOGS, run + ".jsonl"), encoding="utf-8")]
        started = next((e for e in events if e["event"] == "agent_started"), {})
        print("   dry_run:", started.get("dry_run"), "| clean up:", clean_up(before), flush=True)
        if not os.path.exists(os.path.join(LOGS, run + ".looks.json")):  # the agent did not end normally
            print(f"   the agent stopped early (exit code {child.returncode}): this round counts as failed",
                  flush=True)
            all_rows += [{"round": r, "task": t, "ok": False, "why_not": f"agent stopped early ({child.returncode})"}
                         for t in (2, 3)]
            time.sleep(3)
            continue
        rows = measure(run)
        if started.get("dry_run") is not False:
            print("   NOT a live run (dry_run is not false): stopping here")
            return 1
        for row in rows:
            row["round"] = r
            print(f"   task {row['task']}: {'OK ' if row['ok'] else 'NO '} first action {row['first_action_ms']} ms "
                  f"(after the end: {row['first_action_after_end_ms']} ms), "
                  f"total {row['total_s']} s, {row['model_calls']} model calls, {row['input_tokens']} in / "
                  f"{row['output_tokens']} out tokens | {row['screen']} {row['why_not']}", flush=True)
        all_rows += rows
        time.sleep(3)
    with open(os.path.join("bench", "results_live_tasks.json"), "w", encoding="utf-8") as f:
        json.dump(all_rows, f, indent=1)
    return 0


def rescore(rounds: int) -> None:
    """Score the saved logs again (no clicks): python -m bench.live_tasks --rescore 5"""
    rows = []
    for r in range(1, rounds + 1):
        if not os.path.exists(os.path.join(LOGS, f"p7_tasks_{r}.looks.json")):
            rows += [{"round": r, "task": t, "ok": False, "why_not": "agent stopped early"} for t in (2, 3)]
            print(r, "the agent stopped early")
            continue
        for row in measure(f"p7_tasks_{r}"):
            rows.append({**row, "round": r})
            print(r, row["task"], row["ok"], row["first_action_ms"], row["first_action_after_end_ms"],
                  row["total_s"], row["model_calls"], row["input_tokens"], row["screen"], row["why_not"])
    with open(os.path.join("bench", "results_live_tasks.json"), "w", encoding="utf-8") as f:
        json.dump(rows, f, indent=1)


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--rescore":
        rescore(int(sys.argv[2]))
    elif len(sys.argv) > 2 and sys.argv[1] == "--child":
        child(sys.argv[2])
    else:
        sys.exit(main(int(sys.argv[1]) if len(sys.argv) > 1 else 5))
