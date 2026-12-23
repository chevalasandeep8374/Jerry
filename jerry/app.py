"""The Jerry app: overlay + tray icon + hotkeys in front, the agent behind.

    main thread   : the overlay (tkinter) and everything the user clicks
    agent thread  : asyncio with the four loops, exactly agent/main.py
    small helpers : tray icon, hotkeys, microphone callback, execute and capture workers

The agent thread never waits for the main thread: events go out through Feed (a deque),
orders come in with loop.call_soon_threadsafe().
"""
from __future__ import annotations

import asyncio
import ctypes
import os
import queue
import sys
import threading
import time
import traceback

from agent import main as agent_main
from agent.contracts import Intent, new_version, now
from agent.core import assistant, execute, observe, talk
from jerry import mic, startup, win
from jerry.feed import Feed


class PreciseLoop(asyncio.ProactorEventLoop):
    """asyncio on Windows reads a clock that only moves every 15.6 ms, so each timer is up to
    15.6 ms late. This loop reads the precise clock instead (Python 3.13 does the same)."""

    def __init__(self) -> None:
        super().__init__()
        self._clock_resolution = 0.001

    def time(self) -> float:
        return time.perf_counter()


class AgentThread:
    """Runs agent/main.py in a background thread. Can be stopped and started again."""

    def __init__(self, feed: Feed, arguments: list[str] = (), on_state=None, loop_factory=PreciseLoop) -> None:
        self.feed, self.arguments, self.on_state = feed, list(arguments), on_state
        self.loop_factory = loop_factory
        self.thread: threading.Thread | None = None
        self.loop = self.state = self.stop_event = None
        self.paused = False
        self.stopping = False  # Stop was pressed (also while the agent is still starting)

    def running(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def start(self) -> None:
        if not self.running():
            self.stopping = False
            self.loop = self.state = self.stop_event = None  # nothing of the last run is left
            self.thread = threading.Thread(target=self._run, name="agent", daemon=True)
            self.thread.start()

    def _run(self) -> None:
        win.full_speed()
        try:
            mic.install(self.feed, lambda: self.paused)
            with asyncio.Runner(loop_factory=self.loop_factory) as runner:
                runner.run(agent_main.main(agent_main.parse_args(self.arguments), self._started))
        except BaseException as exc:  # a missing key, no microphone, a crashed loop ...
            traceback.print_exc()
            self.feed.on_event(now(), "agent_stopped", {"reason": "crash", "error": str(exc)})
        finally:
            ctypes.windll.winmm.timeEndPeriod(1)

    def _started(self, state, stop_event) -> None:
        """Called by agent.main in the agent's loop, before the four loops start."""
        self.loop, self.state, self.stop_event = asyncio.get_running_loop(), state, stop_event
        state.metrics.subscribe(self.feed.on_event)
        if self.on_state is not None:
            self.on_state(state)
        if self.stopping:
            stop_event.set()

    def call(self, fn, *args) -> None:
        """Run fn in the agent's loop. Returns at once."""
        if self.running() and self.loop is not None:
            try:
                self.loop.call_soon_threadsafe(fn, *args)
            except RuntimeError:  # the loop closed just now
                pass

    def stop(self) -> None:
        """The same as the Esc key: every loop ends and the model sessions are closed."""
        self.stopping = True
        if self.stop_event is not None:
            self.call(self.stop_event.set)

    def pause(self, on: bool) -> None:
        """Pause: microphone silent, no frames to the model, current task cancelled."""
        self.paused = observe.paused = on
        self.call(self._pause_in_loop, on)

    def type_instruction(self, text: str) -> None:
        """A typed instruction takes the same way as a spoken one."""
        def put() -> None:
            slot, metrics = self.state.heard, self.state.metrics
            version = new_version((slot.get().version if slot.get() else 0) + 1)
            metrics.log("speech_end", source="text", text=text, intent_version=version)
            slot.put(Intent(text, version, True, now()))
            self.state.state_changed.set()
        self.call(put)

    def wake(self) -> None:
        """The play button after the user SAID "Stop listening", or while Jerry sleeps (Idle)."""
        talk.awake = True
        if assistant.current is not None:  # ACTIVATION=jerry: the same as saying "Hey Jerry"
            self.call(assistant.current.wake, "play button")
        else:
            self.call(lambda: self.state.metrics.log("listening", text="play button"))

    def _pause_in_loop(self, on: bool) -> None:
        state = self.state
        state.metrics.log("paused" if on else "resumed")
        if not on:
            observe.request_frame()
            return
        state.cancel_all("paused")
        intent = state.intent.get()
        if intent is not None:  # an empty intent: the model has nothing to do any more
            state.intent.put(Intent("", intent.version, True, now()))
            state.state_changed.set()


class App:
    """Everything the user can do: buttons, hotkeys and tray menu all end up here."""

    def __init__(self, arguments: list[str] = (), visible_to_recorders: bool = False,
                 agent: AgentThread | None = None, tray: bool = True) -> None:
        from jerry.overlay import Overlay
        self.feed = agent.feed if agent else Feed()
        self.agent = agent or AgentThread(self.feed, arguments)
        self.asked: queue.SimpleQueue = queue.SimpleQueue()  # orders from other threads
        self.after_stop = None  # what to do when the agent thread has ended
        self.started_overlay: dict = {}
        self.overlay = Overlay(self.feed, self.toggle_pause, self.stop, self._log, visible_to_recorders,
                               on_answer=self.answer_approval)
        self.hotkeys = win.Hotkeys({"S": lambda: self.ask(self.toggle_overlay),
                                    "P": lambda: self.ask(self.toggle_pause),
                                    "T": lambda: self.ask(self.toggle_click_through)})
        self.hotkeys.start()
        self.icon = None
        if tray:
            from jerry import tray as tray_module
            self.icon = tray_module.create(self)
            self.icon.run_detached()
        self.overlay.root.after(50, self._work)

    def answer_approval(self, approve: bool) -> None:
        """The card's Approve / Don't button (a person's click): answered in the agent's loop."""
        from agent.core import approval
        self.agent.call(approval.button, approve)

    @property
    def paused(self) -> bool:
        return self.agent.paused

    def running(self) -> bool:
        return self.agent.running()

    def mode(self) -> str:
        return os.getenv("ACTIVATION", "").strip().lower() or "talk"

    def _log(self, event: str, **fields) -> None:
        """Log in the agent's file if it runs; else remember it for when it starts."""
        state = self.agent.state
        if self.running() and state is not None and not self.agent.stopping:
            self.agent.call(lambda: state.metrics.log(event, **fields))
        else:
            self.started_overlay[event] = fields

    def ask(self, fn, *args) -> None:
        """From any thread: run fn in the UI thread."""
        self.asked.put((fn, args))

    def _work(self) -> None:
        while not self.asked.empty():
            fn, args = self.asked.get()
            fn(*args)
        if self.after_stop is not None and not self.running():
            todo, self.after_stop = self.after_stop, None
            todo()
        if self.running() and self.agent.state is not None and self.started_overlay:
            waiting, self.started_overlay = self.started_overlay, {}
            for event, fields in waiting.items():
                self._log(event, **fields)
        self.overlay.root.after(50, self._work)

    # ---------- what the user can do ----------

    def start(self) -> None:
        self.agent.pause(False)
        self.overlay.status.paused = False
        self.overlay.status.note = "starting..."
        self.agent.start()

    def stop(self) -> None:
        self.agent.stop()

    def restart(self) -> None:
        """New settings (activation mode) are read when the agent starts."""
        self.after_stop = self.start
        self.agent.stop()

    def toggle_pause(self) -> None:
        if not self.running():
            self.start()
            return
        if self.overlay.status.state in ("Paused", "Idle") and not self.paused:
            self.agent.wake()
            return
        self.agent.pause(not self.paused)
        self.overlay.status.set_paused(self.paused)

    def toggle_overlay(self) -> None:
        self.overlay.show(not self.overlay.visible)

    def toggle_click_through(self) -> None:
        self.overlay.set_click_through(not self.overlay.click_through)

    def toggle_dry_run(self) -> None:
        os.environ["DRY_RUN"] = "0" if execute.dry_run() else "1"  # read before every action

    def toggle_startup(self) -> None:
        startup.set_start_with_windows(not startup.starts_with_windows())

    def set_mode(self, mode: str) -> None:
        if mode != self.mode():
            os.environ["ACTIVATION"] = mode
            self.restart()

    def quit(self) -> None:
        self.after_stop = self._close
        self.agent.stop()
        self.overlay.root.after(8000, self._close)  # do not hang if the network does

    def _close(self) -> None:
        if self.icon is not None:
            self.icon.stop()
        self.overlay.root.quit()

    def run(self) -> None:
        self.start()
        self.overlay.root.mainloop()


def main(arguments: list[str], visible_to_recorders: bool = False) -> None:
    if not win.only_instance():
        win.user32.MessageBoxW(None, "Jerry is already running. Look for its icon in the system tray.",
                               "Jerry", 0x40)
        return
    if not os.getenv("GEMINI_API_KEY"):
        os.makedirs(startup.CONFIG_DIR, exist_ok=True)
        win.user32.MessageBoxW(None, "No Gemini API key found. Put this line in the file\n"
                               f"{startup.CONFIG}\n\nGEMINI_API_KEY=your key", "Jerry", 0x30)
        sys.exit(1)
    App(arguments, visible_to_recorders).run()
