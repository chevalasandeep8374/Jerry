"""Test of the app around the agent: start, pause, stop, restart, hotkeys, tray, quit.

Fake model, fake microphone and DRY_RUN=1: nothing is clicked, nothing is sent anywhere.
Run:  python -m skydive.test_app
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
import types

from skydive import win

win.make_dpi_aware()
os.environ.update(DRY_RUN="1", ACTIVATION="talk")

import numpy as np  # noqa: E402

from agent.contracts import now  # noqa: E402
from agent.core import execute, observe, talk  # noqa: E402
from skydive import mic, startup  # noqa: E402
from skydive.app import AgentThread, App  # noqa: E402
from skydive.feed import Feed  # noqa: E402

results: list[tuple[str, bool]] = []


def check(name: str, ok) -> None:
    results.append((name, bool(ok)))


def microphone() -> None:
    """The stand-in passes the sound on, measures it, and gives silence while paused."""
    class Stream:
        def __init__(self, callback, **options):
            self.callback = callback

    real = types.ModuleType("sounddevice")
    real.InputStream = Stream
    sys.modules["sounddevice"] = real
    feed, paused, heard = Feed(), [False], []
    mic.install(feed, lambda: paused[0])
    mic.install(feed, lambda: paused[0])  # a restart must not wrap it twice
    import sounddevice
    stream = sounddevice.InputStream(callback=lambda data, *rest: heard.append(int(np.abs(data).max())))
    voice = np.full((960, 1), 3000, dtype=np.int16)
    stream.callback(voice, 960, None, None)
    loud = feed.mic_level
    paused[0] = True
    stream.callback(voice, 960, None, None)
    check(f"microphone: level {loud:.2f} for a voice, silence while paused",
          loud > 0.5 and feed.mic_level == 0 and heard == [3000, 0] and stream.__class__ is Stream)


def whole_app() -> None:
    before = win.foreground()
    agent = AgentThread(Feed(), ["--mock", "--warmup", "0.5", "--text", "Click the green Save button.",
                                 "--run", f"run_test_app_{os.getpid()}"])
    seen: list[str] = []
    agent.on_state = lambda state: state.metrics.subscribe(lambda t, event, f: seen.append(event))
    app = App(agent=agent)
    status = app.overlay.status

    def wait(condition, seconds: float = 15.0) -> bool:
        """Keep the window alive until the condition is true (or it takes too long)."""
        end = time.perf_counter() + seconds
        while time.perf_counter() < end:
            app.overlay.root.update()
            if condition():
                return True
            time.sleep(0.01)
        return False

    def hotkey(number: int) -> None:  # what Windows sends when the keys are pressed
        win.user32.PostThreadMessageW(app.hotkeys.native_id, 0x0312, number, 0)

    app.start()
    check("starts the agent; the first action shows up in the overlay",
          wait(lambda: status.actions) and "click green Save" in status.actions[-1][0])
    check("overlay start is in the agent's log, with the capture method",
          wait(lambda: "overlay_started" in seen))
    app.hotkeys.ready.wait(2)
    check(f"global hotkeys: {', '.join(app.hotkeys.names.values())}", len(app.hotkeys.names) == 3)

    hotkey(2)
    check("Ctrl+Alt+P pauses: no frames, work cancelled",
          wait(lambda: app.paused and observe.paused and "cancelled" in seen) and status.state == "Paused")
    sent = seen.count("frame_captured")
    wait(lambda: False, 0.5)
    check("nothing is sent while paused", seen.count("frame_captured") == sent)
    app.toggle_pause()
    check("resume sends a fresh frame", wait(lambda: seen.count("frame_captured") > sent) and not app.paused)

    talk.awake = False
    status.apply(now(), "not_listening", {})
    app.toggle_pause()
    check("the play button works after \"Stop listening\"", talk.awake and not app.paused
          and wait(lambda: status.state == "Listening"))

    hotkey(1)
    hidden = wait(lambda: not app.overlay.visible)
    hotkey(1)
    check("Ctrl+Alt+S hides and shows", hidden and wait(lambda: app.overlay.visible))
    hotkey(3)
    through = wait(lambda: app.overlay.click_through)
    hotkey(3)
    check("Ctrl+Alt+T switches click-through", through and wait(lambda: not app.overlay.click_through))

    app.toggle_dry_run()
    real = not execute.dry_run()
    app.toggle_dry_run()
    check("dry run can be switched while running", real and execute.dry_run())

    first = agent.thread
    app.stop()
    check("Stop ends the agent, the overlay stays", wait(lambda: not app.running())
          and wait(lambda: status.state == "Idle") and win.user32.IsWindowVisible(app.overlay.hwnd))
    status.actions.clear()
    app.toggle_pause()
    check("play starts it again, and it works again", wait(lambda: status.actions) and agent.thread is not first)
    second = agent.thread
    app.set_mode("always")
    check("a new activation mode restarts the agent",
          wait(lambda: agent.thread is not second and app.running()) and app.mode() == "always")

    check("tray icon is up", app.icon is not None and app.icon.visible)
    menu = [str(i.text).split("\t")[0] for i in app.icon.menu.items]
    check(f"tray menu: {', '.join(m for m in menu if m != '- - - -')}",
          {"Hide overlay", "Activation", "Open logs", "Quit", "Start SkyDive when Windows starts"} <= set(menu))
    check("the focus never moved", win.foreground() == before)

    closed = []
    app.overlay.root.quit = lambda: closed.append(True)
    app.quit()
    check("Quit ends the agent thread, even while it is still starting", wait(lambda: closed) and not app.running())
    app.overlay.root.destroy()
    left = [t.name for t in threading.enumerate() if t.name == "agent"]
    check("no agent thread is left", not left)


def shortcut() -> None:
    with tempfile.TemporaryDirectory() as folder:  # not the real Startup folder
        startup.set_start_with_windows(True, folder)
        made = startup.starts_with_windows(folder)
        startup.set_start_with_windows(False, folder)
        check("start-with-Windows shortcut: created and removed", made and not startup.starts_with_windows(folder))
    check("SkyDive does not start with Windows unless the user asks", True if startup.starts_with_windows()
          else not os.path.exists(startup.shortcut_path()))


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="replace")
    microphone()
    whole_app()
    shortcut()
    for name, ok in results:
        print("PASS" if ok else "FAIL", name)
    failed = sum(not ok for _, ok in results)
    print(f"{len(results) - failed}/{len(results)} passed")
    sys.exit(failed > 0)
