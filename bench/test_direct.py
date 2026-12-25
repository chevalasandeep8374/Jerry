"""Offline test of the direct commands (agent/core/direct.py): nothing is opened or closed.

Uses a fake Start menu and fake open windows, and DRY_RUN=1.
  1. sentences : what each sentence turns into ("model" = passed on to infer)
  2. timing    : late speech-to-text corrections, repeats, and cancelling the model's old work

Run:  python -m bench.test_direct
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile

import yaml

os.environ["DRY_RUN"] = "1"

from agent.contracts import Command, Intent, LatestSlot, Metrics, SharedState, now  # noqa: E402
from agent.core import desktop, direct, media  # noqa: E402
from bench import run_bench as rb  # noqa: E402

APPS = {"YouTube": "web", "WhatsApp": "w", "Antigravity": "a", "Google Chrome": "c", "Notepad": "n", "Docker Desktop": "d",
        "Telegram Desktop": "t", "Visual Studio Code": "v", "Settings": "s"}
BROWSER = desktop.Window(1, "lofi music - YouTube - Google Chrome", "chrome")
NOTEPAD = desktop.Window(2, "todo.txt - Notepad", "notepad")
EDITOR = desktop.Window(3, "youtube.py - Antigravity", "antigravity")

# sentence -> expected target (open), (what, hwnd) (close), amount (scroll) or "model"
SENTENCES = {
    "open YouTube.": "YouTube", "Open the YouTube, please": "YouTube", "open anti-gravity.": "Antigravity",
    "open google": "https://www.google.com", "open chrome": "Google Chrome",
    "go to github dot com": "https://github.com", "open VS Code": "Visual Studio Code",
    "open desktop": "model",  # two apps end in "Desktop": do not guess
    "open the settings menu": "model", "open foo bar": "model",
    "search cats on YouTube": direct.SEARCH["youtube"] + "cats",
    "search Google Gemini": direct.SEARCH["youtube"] + "google+gemini",  # YouTube is in front
    "close this tab.": ("tab", 1), "close this": ("tab", 1), "close the window": ("window", 1),
    "close YouTube": ("tab", 1),  # the browser tab, not the editor with youtube.py open
    "close notepad": ("window", 2), "close chrome": ("window", 1), "close the popup": "model",
    "scroll down.": -direct.SCROLL_AMOUNT, "scroll up a little": direct.SCROLL_AMOUNT,
    "minimize this window.": 1, "minimize the tab": 1, "minimize notepad": 2, "minimize": 1,
    "minimize everything": ["win", "m"], "minimize the popup": "model",
    "pause the video.": "pause", "pause": "pause", "stop the music": "pause", "play the video": "play",
    "resume": "play", "play the second video": "model",  # that needs the picture
    "increase the volume": {"change": 10}, "decrease the system volume.": {"change": -10},
    "turn the volume down a little": {"change": -10}, "volume up": {"change": 10},
    "increase the system volume to 60": {"level": 60}, "set the volume to 25%": {"level": 25},
    "decrease the volume by 20": {"change": -20}, "mute": {"mute": True}, "unmute the sound": {"mute": False},
    "increase the system audio.": {"change": 10}, "unmute the volumes": {"mute": False}, "mute the audio": {"mute": True},
    "press enter.": ["enter"], "Press the enter key": ["enter"], "press escape": "model", "press save": "model",
    "reload the page.": ["ctrl", "r"], "refresh": ["ctrl", "r"], "go back": ["alt", "left"], "open a new tab": ["ctrl", "t"],
    "switch to the next tab": ["ctrl", "tab"], "go back to the top": "model",
    "set the volume": "model", "increase the brightness": "model",
    "click on back to top.": "model", "type Sandeep": "model",
    "minimize the screen": 1, "close this screen": ("window", 1),
    "make it full screen": ["f"], "Make it a full screen.": ["f"], "full screen": ["f"],
    "make sure it works": "model",
    "Pause. Pause.": "pause", "pause pause": "pause", "Close close close": ("tab", 1),
    "Search latest Mahesh Babu picture and set it as my WhatsApp status.": "model",
    "search salt and pepper": direct.SEARCH["youtube"] + "salt+and+pepper",
    "search salt and pepper on google": direct.SEARCH["google"] + "salt+and+pepper",
    "Open YouTube and search Mahesh Babu songs.": direct.SEARCH["youtube"] + "mahesh+babu+songs",
    "Escape from full screen.": ["escape"], "exit full screen": ["escape"], "leave the full screen mode": ["escape"],
}


def outcome(text: str):
    action = direct.resolve(text)
    if action is None:
        return "model"
    kind, a = action
    return {"open": a.get("target"), "close": (a.get("what"), a.get("hwnd")), "scroll": a.get("amount"),
            "minimize": a.get("hwnd"), "key": a.get("keys"), "media": a.get("action"), "volume": a}[kind]


async def play(*said: tuple[float, str, bool]) -> tuple[list, list, SharedState]:
    """Feed (pause before, text, final) into the real loop -> (what ran, what infer got, state)."""
    ran, log = [], Metrics("test_direct", log_dir=tempfile.gettempdir())
    windows = [BROWSER, NOTEPAD, EDITOR]
    desktop.list_windows = lambda: list(windows)
    desktop.foreground = lambda: windows[0].hwnd if windows else 0

    def on_event(event: str, **f) -> None:
        if event != "command_executed" or f["kind"] == "done":
            return
        ran.append(f)
        if f["kind"] in ("close", "minimize"):  # like the real desktop: something else is in front now
            i = next(i for i, w in enumerate(windows) if w.hwnd == f["args"]["hwnd"])
            old = windows.pop(i)
            if f["args"].get("what") == "tab":  # the next tab, with another title
                windows.insert(i, desktop.Window(old.hwnd, f"tab {len(ran)} - YouTube - Google Chrome", old.exe))

    log.log = on_event
    state, heard = SharedState(metrics=log), LatestSlot()
    to_infer, put = [], state.intent.put
    state.intent.put = lambda intent: (to_infer.append(intent.text), put(intent))
    state.actions.put_nowait(Command("click", {"x": 1, "y": 1}, 0, 0, now()))  # the model's old work
    loop = asyncio.create_task(direct.run(heard, state, direct.start_loading(state)))
    for version, (pause, text, final) in enumerate(said, 1):
        await asyncio.sleep(pause)
        heard.put(Intent(text, version, final, now()))
    await asyncio.sleep(direct.SETTLE_S + 0.3)
    loop.cancel()
    log.close()
    return [(r["kind"], r["args"].get("name") or r["args"].get("what")) for r in ran], to_infer, state


async def timing() -> list[tuple[str, bool]]:
    late, _, _ = await play((0.2, "open anti", True), (0.5, "open anti-gravity.", True))
    tab, _, _ = await play((0.2, "close this", True), (0.5, "close this window.", True))
    twice, _, _ = await play((0.2, "close this tab", True), (0.5, "close the tab.", True))
    window, _, _ = await play((0.2, "close this window", True), (0.45, "Close this window.", True))
    named, model, _ = await play((0.2, "close notepad", True), (0.45, "Close Notepad.", True))
    small, _, _ = await play((0.2, "minimize this window", True), (0.45, "Minimize the window.", True))
    again, _, _ = await play((0.2, "close this tab", True), (direct.REPEAT_S + 0.3, "close this tab", True))
    both, _, _ = await play((0.2, "close this tab", True), (0.6, "close notepad", True))
    _, partial, _ = await play((0.2, "open YouTube", False))
    _, click, kept = await play((0.2, "click Save", True))
    once, idle, state = await play((0.2, "open YouTube.", True))
    it, _, _ = await play((0.2, "close it", True))
    wa, _, _ = await play((0.2, "open WhatsApp", True))
    return [("'open anti' waits for 'open anti-gravity'", late == [("open", "Antigravity")]),
            ("'close this' waits for 'window'", tab == [("close", "window")]),
            ("a repeated 'close tab' closes one tab", twice == [("close", "tab")]),
            ("a repeated 'close this window' closes one window", window == [("close", "window")]),
            ("a repeated 'close notepad' does not reach the model", named == [("close", "window")] and set(model) == {""}),
            ("a repeated 'minimize' minimizes one window", len(small) == 1),
            ("'close this tab' said again later closes the next tab", again == [("close", "tab")] * 2),
            ("'close this tab' and then 'close notepad' do both", both == [("close", "tab"), ("close", "window")]),
            ("nothing opens while the user is still speaking", partial == []),
            ("other commands reach the model unchanged", click == ["click Save"] and kept.generation == 0),
            ("'close it' does not wait for more words", it == [("close", "tab")] and not direct.may_continue("close it")
             and direct.may_continue("close this")),
            ("'open WhatsApp' opens the app (no wait for 'WhatsApp Web')", wa == [("open", "WhatsApp")]
             and not direct.may_continue("open WhatsApp") and direct.may_continue("open whats")),
            ("a direct command cancels the model's old work",
             once == [("open", "YouTube")] and idle == [""] and state.actions.empty() and state.generation == 1)]


def main() -> None:
    desktop.load_apps = lambda: desktop.apps.update(APPS)
    desktop.list_windows = lambda: [BROWSER, NOTEPAD, EDITOR]
    desktop.foreground = lambda: BROWSER.hwnd
    desktop.load_apps()
    media.has_media = lambda: True
    results = [(f"{text!r} -> {outcome(text)}", outcome(text) == want) for text, want in SENTENCES.items()]
    with open(os.path.join(rb.BENCH, "tasks.yaml"), encoding="utf-8") as f:
        for task in yaml.safe_load(f)["tasks"]:  # the benchmark must keep measuring the model
            for text in filter(None, (task["text"], task.get("change_to"))):
                results.append((f"benchmark {task['id']} -> {outcome(text)}", outcome(text) == "model"))
    desktop.foreground = lambda: 99  # the agent's own terminal is in front (not listed)
    for text in ("close this", "close it", "minimize", "make it full screen"):
        results.append((f"own window in front: {text!r} -> {outcome(text)}", outcome(text) == "model"))
    results.append(("named windows still work then", outcome("close notepad") == ("window", 2)))
    desktop.foreground = lambda: BROWSER.hwnd
    desktop.list_windows = lambda: [NOTEPAD, BROWSER]
    desktop.foreground = lambda: NOTEPAD.hwnd
    results.append(("full screen outside YouTube -> F11", outcome("make it full screen") == ["f11"]
                    and outcome("escape from full screen") == ["f11"]))
    results.append(("YouTube not in front: 'search Mahesh Babu songs' -> Google",
                    outcome("search Mahesh Babu songs") == direct.SEARCH["google"] + "mahesh+babu+songs"))
    desktop.list_windows = lambda: [BROWSER, NOTEPAD]
    desktop.foreground = lambda: BROWSER.hwnd
    results.append(("YouTube in front (the user's live test): 'search Mahesh Babu songs' -> YouTube",
                    outcome("search Mahesh Babu songs") == direct.SEARCH["youtube"] + "mahesh+babu+songs"))
    desktop.list_windows = lambda: [BROWSER, NOTEPAD, EDITOR]
    desktop.foreground = lambda: BROWSER.hwnd
    results += asyncio.run(timing())
    for name, ok in results:
        print("ok  " if ok else "FAIL", name)
    failed = sum(not ok for _, ok in results)
    print(f"{len(results) - failed}/{len(results)} passed")
    sys.exit(failed > 0)


if __name__ == "__main__":
    main()
