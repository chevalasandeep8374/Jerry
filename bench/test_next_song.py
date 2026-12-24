""""Next song" when YouTube ignores Windows' "next": offline, with a fake player and fake windows.

execute.next_song sends "next" at once; a thread (youtube_next) checks: if the song has not changed
after NEXT_WAIT_S it presses YouTube's own key, Shift+N, in the window that shows the video, then
brings back the window that was in front.
No real key is pressed here.

Run:  python -m bench.test_next_song
"""
from __future__ import annotations

import os
import sys
import time

os.environ.setdefault("DRY_RUN", "1")
from agent.core import desktop, execute, guard, media  # noqa: E402

RESULTS: list[bool] = []
VIDEO = "Lo-Fi Chill Music | Piano Music"


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'} {name}" + (f"  ({detail})" if detail else ""))


class Fake:
    """A player and some windows. `obeys_next`: does the player follow Windows' "next"?"""

    def __init__(self, obeys_next: bool, windows: list[desktop.Window], focus_control: int = 50000) -> None:
        self.title, self.obeys_next = VIDEO, obeys_next
        self.windows, self.front, self.focus_control = windows, windows[0].hwnd, focus_control
        self.keys: list[tuple] = []
        self.focused_windows: list[int] = []

    def install(self) -> None:
        media.now_playing = lambda: (self.title, True)
        media.control = self.control
        desktop.list_windows = lambda: list(self.windows)
        desktop.foreground = lambda: self.front
        desktop.focus_window = self.focus
        guard.focused = lambda: guard.Element(control=self.focus_control)
        execute.pyautogui.hotkey = self.hotkey

    def control(self, action: str) -> None:
        if self.obeys_next:
            self.title = "Next video"

    def focus(self, hwnd: int) -> bool:
        self.front = hwnd
        self.focused_windows.append(hwnd)
        return True

    def hotkey(self, *keys: str) -> None:
        self.keys.append(keys)
        if keys == ("shift", "n") and any(w.hwnd == self.front and w.is_browser for w in self.windows):
            self.title = "Next video"


def run_next() -> str:
    """Like the agent: "next" now, then the thread's result."""
    result: list[str] = []
    before = media.now_playing()[0]
    original = execute.youtube_next
    execute.youtube_next = lambda b: result.append(original(b))
    try:
        execute.next_song().join(5)
    finally:
        execute.youtube_next = original
    return result[0] if result else "no result"


def main() -> int:
    execute.NEXT_WAIT_S = 0.5
    notepad = desktop.Window(1, "Untitled - Notepad", "notepad")
    video = desktop.Window(2, f"{VIDEO} - YouTube - Google Chrome", "chrome")
    other_tab = desktop.Window(3, "Gmail - Google Chrome", "chrome")

    fake = Fake(True, [notepad, video])
    fake.install()
    done = run_next()
    check("1. the player follows 'next': no key is pressed", done == "next" and not fake.keys, done)

    fake = Fake(False, [notepad, video])
    fake.install()
    done = run_next()
    check("2. YouTube ignores 'next': Shift+N in the video's window", fake.keys == [("shift", "n")]
          and fake.title == "Next video", f"{done} {fake.keys}")
    check("   the window that was in front (Notepad) comes back", fake.front == notepad.hwnd
          and fake.focused_windows == [video.hwnd, notepad.hwnd], str(fake.focused_windows))

    fake = Fake(False, [notepad, other_tab])
    fake.install()
    done = run_next()
    check("3. the video is not the tab in front: no key, nothing focused", not fake.keys
          and not fake.focused_windows, done)

    fake = Fake(False, [notepad, video], focus_control=50004)  # the YouTube search box has the focus
    fake.install()
    done = run_next()
    check("4. a text box has the focus: no key (it would type an N)", not fake.keys
          and fake.front == notepad.hwnd, done)

    fake = Fake(False, [video, notepad])  # the video window is already in front
    fake.install()
    done = run_next()
    check("5. the video already in front: Shift+N, and it stays in front", fake.keys == [("shift", "n")]
          and fake.front == video.hwnd and fake.focused_windows == [video.hwnd], str(fake.focused_windows))

    fake = Fake(False, [notepad, video])
    fake.title = "Retargeting_Right for me_LP2"  # an ad plays: the window still shows the video's title
    fake.install()
    done = run_next()
    check("6. an ad plays (its title is not in any window): the one YouTube window gets Shift+N",
          fake.keys == [("shift", "n")] and fake.front == notepad.hwnd, done)

    second = desktop.Window(4, "Other video - YouTube - Google Chrome", "chrome")
    fake = Fake(False, [notepad, video, second])
    fake.title = "Retargeting_Right for me_LP2"
    fake.install()
    done = run_next()
    check("   two YouTube windows and an ad: which one is unknown, so no key", not fake.keys, done)

    fake = Fake(False, [notepad, video])  # YouTube ignores "next": the slow case
    fake.install()
    started = time.monotonic()
    watcher = execute.next_song()
    returned = time.monotonic() - started
    watcher.join(5)
    check("7. the 'next' action returns at once; the check and Shift+N come after, in a thread",
          returned < 0.1 and fake.keys == [("shift", "n")],
          f"returned in {returned * 1000:.0f} ms, then {fake.keys}")
    print(f"{sum(RESULTS)}/{len(RESULTS)} passed")
    return 0 if all(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
