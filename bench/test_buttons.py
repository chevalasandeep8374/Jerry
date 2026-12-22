"""Offline test of "click <name>" without the model (agent/core/buttons.py). Never clicks (DRY_RUN=1).

  1. names  : which button of a fake page is meant ("model" = not sure, the model decides)
  2. flow   : the real direct loop with a fake window: exact name, longer name, not found, click failed
  3. window : (only with --window) opens bench/test_page.html in a browser and reads its real buttons

Run:  python -m bench.test_buttons [--window]
"""
from __future__ import annotations

import asyncio
import os
import statistics
import subprocess
import sys
import tempfile
import time

os.environ["DRY_RUN"] = "1"
os.environ["DIRECT_CLICK"] = "1"

from agent.contracts import Intent, LatestSlot, Metrics, SharedState, now  # noqa: E402
from agent.core import buttons, desktop, direct, execute  # noqa: E402
from agent.core.buttons import Button  # noqa: E402

PAGE = [Button("Search", "box", 600, 90, 1100, 130), Button("Search", "button", 1100, 90, 1160, 130),
        Button("Skip", "button", 900, 700, 1000, 740), Button("Full screen (f)", "button", 1200, 760, 1240, 800),
        Button("like this video along with 1,234 other people", "button", 500, 850, 600, 890),
        Button("Save", "button", 100, 300, 200, 340), Button("Save as draft", "button", 220, 300, 340, 340),
        Button("Home", "item", 0, 200, 90, 260), Button("Home", "link", 5, 205, 85, 255),  # the link is inside the item
        Button("Reply", "button", 500, 900, 560, 930), Button("Reply", "button", 500, 1000, 560, 1030),
        Button("Jobs", "link", 700, 10, 760, 60), Button("YouTube", "link", 800, 10, 860, 60),
        Button("Pay now", "button", 100, 500, 200, 540), Button("Delete", "button", 100, 600, 200, 640),
        Button("First aid for beginners, full course", "link", 100, 700, 400, 740)]

# sentence -> center of the right button, or "model"
SENTENCES = {
    "click on search bar.": (850, 110), "Click the search button": "model",  # two things are called "Search"
    "click on skip the ad": (950, 720), "skip the ad.": (950, 720), "skip ads": "model",
    "click on full screen": (1220, 780), "like the video": (550, 870),
    "click on Save": (150, 320), "press save": (150, 320), "click save as draft": (280, 320),
    "please click on the home button": (45, 230), "click reply": "model",  # two of them
    "click pay now": "model", "click on delete": "model",  # consequences: the model has safety rules
    "click on first link": "model", "click on full": "model", "click on the green button": "model",
    "click save and type hello": "model", "click on search bar and type cats": "model",
    "open jobs": (730, 35), "open first link": "model",
    "type hello": "model", "I would click on that": "model",
}


def outcome(text: str):
    wanted = buttons.request(direct.clean(text))
    chosen = buttons.choose(wanted, PAGE) if wanted else None
    return chosen[0].center if chosen else "model"


async def play(*said: tuple[float, str, bool], click_works: bool = True) -> tuple[list, list, float | None]:
    """Feed (pause before, text, final) into the real loop -> (clicked names, what infer got, seconds to the click)."""
    state, heard = SharedState(metrics=Metrics("test_buttons", log_dir=tempfile.gettempdir())), LatestSlot()
    clicked, to_infer, times, put = [], [], [], state.intent.put
    state.intent.put = lambda i: (to_infer.append(i.text), put(i))

    async def handle(cmd, _state) -> bool:
        if cmd.kind != "done":
            clicked.append(cmd.args["name"] if cmd.kind == "click" else cmd.kind)
            times.append(now())
        return click_works
    real, execute.handle = execute.handle, handle
    loop = asyncio.create_task(direct.run(heard, state, direct.start_loading(state)))
    for version, (pause, text, final) in enumerate(said, 1):
        await asyncio.sleep(pause)
        heard.put(Intent(text, version, final, now()))
    sent = now()
    await asyncio.sleep(direct.SETTLE_S + 0.3)
    loop.cancel()
    execute.handle = real
    state.metrics.close()
    return clicked, [t for t in to_infer if t], times[0] - sent if times else None


async def flow() -> list[tuple[str, bool]]:
    start = now()
    buttons.warm_up()
    buttons._thread.submit(int).result()  # like the app: ready before the first sentence
    print(f"one-time start of UI Automation: {(now() - start) * 1000:.0f} ms")
    exact, model, t = await play((0.3, "Click on Save.", True))
    longer, _, t2 = await play((0.3, "Like the video.", True))
    unknown, passed, _ = await play((0.3, "Click on the green button.", True))
    twice, passed2, _ = await play((0.3, "Click on Save", True), (0.3, "Click on the save.", True))
    speaking, _, _ = await play((0.3, "Click on Save", False))
    _, back, _ = await play((0.3, "Click on Save", True), click_works=False)
    jobs, _, _ = await play((0.3, "Open jobs.", True))
    site, _, _ = await play((0.3, "Open YouTube.", True))
    covered, passed3, _ = await play((0.3, "Click on full screen", True))
    print(f"exact name -> click: {t * 1000:.0f} ms; longer name -> click: {t2 * 1000:.0f} ms")
    return [("an exact name is clicked at once, the model gets nothing", exact == ["Save"] and model == [] and t < 0.1),
            ("a longer name waits for a correction first", len(longer) == 1 and t2 >= direct.SETTLE_S),
            ("an unknown name goes to the model", unknown == [] and passed == ["Click on the green button."]),
            ("the corrected sentence does not click twice", twice == ["Save"] and passed2 == []),
            ("no click while the user is still speaking", speaking == []),
            ("'open jobs' clicks the link with that name", jobs == ["Jobs"]),
            ("'open YouTube' still opens the website, not a link", site == ["open"]),
            ("a button under a pop-up is not clicked", covered == [] and passed3 == ["Click on full screen"]),
            ("a click that was refused goes to the model", back == ["Click on Save"])]


def window() -> list[tuple[str, bool]]:
    """A real browser window with the test page; read its buttons, click nothing."""
    page = "file:///" + os.path.join(os.path.dirname(os.path.abspath(__file__)), "test_page.html").replace("\\", "/")
    edge = os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
        browser = subprocess.Popen([edge, f"--app={page}", f"--user-data-dir={profile}", "--no-first-run"])
        try:
            time.sleep(4)
            import psutil
            pids = {browser.pid, *(p.pid for p in psutil.Process(browser.pid).children(recursive=True))}
            hwnd = next(w.hwnd for w in real_windows() if pid_of(w.hwnd) in pids)
            ms = []
            for _ in range(20):
                start = time.perf_counter()
                found = buttons._thread.submit(buttons.list_buttons, hwnd).result()
                ms.append((time.perf_counter() - start) * 1000)
            names = sorted(b.name for b in found)
            top = {b.name: buttons._thread.submit(buttons.on_top, b).result() for b in found}
            print("really on top:", top)
            print(f"{len(found)} controls: {names}\nfirst {ms[0]:.0f} ms, then p50 {statistics.median(ms[1:]):.0f}, "
                  f"max {max(ms[1:]):.0f} ms")
            return [(f"the real page has a button {name!r}", buttons.choose(name, found) is not None)
                    for name in ("save", "cancel")]
        finally:
            subprocess.run(["taskkill", "/PID", str(browser.pid), "/T", "/F"], capture_output=True)


def pid_of(hwnd: int) -> int:
    import ctypes
    pid = ctypes.c_ulong()
    ctypes.windll.user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid))
    return pid.value


real_windows = desktop.list_windows


def main() -> None:
    results = [(f"{text!r} -> {outcome(text)}", outcome(text) == want) for text, want in SENTENCES.items()]
    results.append(("'full screen' is the exact name of 'Full screen (f)' (no extra wait)",
                    buttons.choose("full screen", PAGE)[1] is True))
    if "--window" in sys.argv:
        results += window()
    desktop.load_apps = lambda: None
    desktop.list_windows = lambda: [desktop.Window(1, "page - Google Chrome", "chrome")]
    buttons.list_buttons = lambda hwnd: PAGE
    buttons.on_top = lambda button: button.name != "Full screen (f)"  # as if a pop-up covers this one
    buttons.observe.screen_size = lambda: (1920, 1080)
    results += asyncio.run(flow())
    for name, ok in results:
        print("ok  " if ok else "FAIL", name)
    failed = sum(not ok for _, ok in results)
    print(f"{len(results) - failed}/{len(results)} passed")
    sys.exit(failed > 0)


if __name__ == "__main__":
    main()
