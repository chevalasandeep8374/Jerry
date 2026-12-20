"""One block of the self-test: the real agent, with or without the overlay, does 5 spoken and
5 typed commands. Started by skydive/selftest.py, which owns the test page and the report.

What is measured, and how:
  heartbeats : every task of a loop is wrapped (Counted), so we know each time asyncio gave
               that loop a turn, and for how long it kept the others waiting
  lag        : a 10 ms timer inside the same event loop; how late does it fire?
  latency    : the fake microphone knows exactly when the voice stops
  focus      : the foreground window is read before and after every overlay update
"""
from __future__ import annotations

import asyncio
import collections.abc
import contextvars
import json
import os
import sys
import threading
import time
import types

import numpy as np

from agent import main as agent_main
from agent.contracts import now
from agent.core import execute, observe
from bench.voice_bench import load_speech
from skydive import win
from skydive.app import AgentThread, App
from skydive.feed import Feed

LOOPS = ("observe", "listen", "infer", "execute", "talk", "direct")  # order of main.build_loops
COMMANDS = [("Click the green Save button.", "save"), ("Click the gray Cancel button.", "cancel"),
            ("Click the red Delete button.", "delete")]
CHAT = "The weather is really nice this morning, so we could have lunch outside."
PER_KIND = 5


# ---------------------------------------------------------------- a microphone that plays WAVs

class ScriptedMic:
    """Silence, until say() adds a sentence. Delivers 60 ms chunks in real time."""

    def __init__(self) -> None:
        self.audio = np.zeros(0, np.int16)
        self.position = 0  # samples delivered so far
        self.start = None
        self.lock = threading.Lock()

    def say(self, wav: str, after_s: float = 0.0) -> tuple[float, float]:
        """Queue a sentence. Returns when its voice starts and ends (perf_counter)."""
        samples, last = load_speech(wav)
        samples = samples[:last + 1]  # text-to-speech adds silence at the end: cut it off
        with self.lock:
            begin = self.position + len(self.audio) + int(16000 * after_s)
            self.audio = np.concatenate([self.audio, np.zeros(int(16000 * after_s), np.int16), samples])
        return self.start + begin / 16000, self.start + (begin + last) / 16000

    def module(self) -> types.ModuleType:
        mic = self

        class InputStream:
            def __init__(self, blocksize, callback, **options):
                self.block, self.callback, self.stop = blocksize, callback, False

            def __enter__(self):
                threading.Thread(target=self.play, daemon=True, name="fake mic").start()
                return self

            def __exit__(self, *exc):
                self.stop = True

            def play(self):
                mic.start = time.perf_counter()
                while not self.stop:
                    time.sleep(max(0.0, mic.start + (mic.position + self.block) / 16000 - time.perf_counter()))
                    with mic.lock:
                        chunk, mic.audio = mic.audio[:self.block], mic.audio[self.block:]
                        mic.position += self.block
                    chunk = np.concatenate([chunk, np.zeros(self.block - len(chunk), np.int16)])
                    self.callback(chunk.reshape(-1, 1), self.block, None, None)

        fake = types.ModuleType("sounddevice")
        fake.InputStream = InputStream
        return fake


# ---------------------------------------------------------------- heartbeats

current_loop = contextvars.ContextVar("current_loop", default=None)
turns: list[tuple[float, float, str]] = []  # (start, seconds, loop name)


class Counted(collections.abc.Coroutine):
    """Wraps a coroutine: notes every turn that asyncio gives it."""

    def __init__(self, coro, name: str) -> None:
        self.coro, self.name = coro, name

    def send(self, value):
        start = time.perf_counter()
        try:
            return self.coro.send(value)
        finally:
            turns.append((start, time.perf_counter() - start, self.name))

    def throw(self, *error):
        return self.coro.throw(*error)

    def close(self):
        return self.coro.close()

    def __await__(self):
        return (yield from self.coro.__await__())


def count_turns() -> None:
    """Wrap the loops that agent.main builds, and every task they start later."""
    build = agent_main.build_loops

    def task_factory(loop, coro, **options):
        name = current_loop.get()
        if name and not isinstance(coro, Counted):
            coro = Counted(coro, name)
        return asyncio.Task(coro, loop=loop, **options)

    async def named(name, coro):
        current_loop.set(name)  # tasks started inside inherit this
        return await coro

    def build_counted(state, args):
        asyncio.get_running_loop().set_task_factory(task_factory)
        return [Counted(named(name, coro), name) for name, coro in zip(LOOPS, build(state, args), strict=True)]

    agent_main.build_loops = build_counted


# ---------------------------------------------------------------- the block

class Block:
    def __init__(self, overlay_on: bool, run: str, wavs: dict, real: bool) -> None:
        self.run, self.wavs, self.real = run, wavs, real
        self.mic = ScriptedMic()
        sys.modules["sounddevice"] = self.mic.module()
        self.events: list[tuple[float, str, dict]] = []
        self.lag: list[float] = []
        self.out = {"overlay": overlay_on, "real": real, "commands": []}
        count_turns()
        agent = AgentThread(Feed(), ["--run", run], self.started)
        self.app = App(agent=agent) if overlay_on else None
        self.agent = agent

    def started(self, state) -> None:
        state.metrics.subscribe(lambda t, event, fields: self.events.append((t, event, fields)))
        self.lag_task = asyncio.get_running_loop().create_task(self.measure_lag())

    async def measure_lag(self) -> None:
        while True:
            start = time.perf_counter()
            await asyncio.sleep(0.010)
            self.lag.append(round((time.perf_counter() - start - 0.010) * 1000, 3))

    def wait(self, condition, seconds: float) -> bool:
        end = time.perf_counter() + seconds
        while time.perf_counter() < end:
            if condition():
                return True
            if not self.agent.running():
                raise RuntimeError("the agent stopped (Esc pressed, or a crash: see the log)")
            time.sleep(0.01)
        return False

    def since(self, t: float, *names: str) -> list[dict]:
        return [f for when, event, f in list(self.events) if when >= t and event in names]

    # ---------- commands ----------

    def command(self, n: int, how: str, chat: bool = False) -> None:
        """Give one command and wait until the model has finished with it."""
        text, target = COMMANDS[n % len(COMMANDS)]
        begin = now()
        if how == "voice":
            start_t, end_t = self.mic.say(self.wavs[text])
            chat_t = self.mic.say(self.wavs[CHAT], after_s=0.35) if chat else None  # the user goes on talking
            self.wait(lambda: now() > end_t, 10)
        else:
            chat_t, start_t, end_t = None, None, now()
            self.agent.type_instruction(text)
        acted = self.wait(lambda: any(f["kind"] != "done" for f in self.since(end_t - 0.5, "command_executed")), 10)
        self.wait(lambda: any(f["kind"] == "done" for f in self.since(begin, "command_executed"))
                  and self.since(end_t, "model_usage"), 6)
        if chat:
            self.wait(lambda: now() > chat_t[1] + 1.5, 10)
        self.out["commands"].append({"how": how, "text": text, "target": target, "chat": chat_t, "acted": acted,
                                     "begin": begin, "start_t": start_t, "end_t": end_t, "until": now()})
        quiet = now()  # a short break, so commands do not touch each other
        self.wait(lambda: now() - quiet > 2.5, 4)

    # ---------- overlay checks (only with the overlay) ----------

    def in_ui(self, fn):
        """Run fn in the UI thread and wait for its result."""
        box, done = [], threading.Event()
        self.app.ask(lambda: (box.append(fn()), done.set()))
        done.wait(5)
        return box[0]

    def watch_focus(self) -> None:
        """Read the foreground window before and after every single overlay update."""
        overlay = self.app.overlay
        log = self.out["focus"] = {"updates": 0, "changes": []}
        self.last_window = win.foreground()

        def check(where: str) -> None:
            window = win.foreground()
            if window != self.last_window:
                log["changes"].append({"t": now(), "where": where, "to": win.owner(window)})
                self.last_window = window

        def watched(name, fn):
            def run(*args):
                check(f"before {name}")  # changed between two updates: not by this one
                fn(*args)
                log["updates"] += 1
                check(f"during {name}")
            return run

        for name in ("redraw", "show", "expand", "set_click_through"):
            setattr(overlay, name, watched(name, getattr(overlay, name)))

    def check_capture(self) -> None:
        """Is the overlay in the pictures we capture? Compare with the overlay really hidden."""
        overlay = self.app.overlay
        x, y = win.rect(overlay.hwnd)[:2]
        area = {"left": x, "top": y, "width": overlay.px(420), "height": overlay.px(56)}

        def picture():
            time.sleep(0.15)  # let Windows compose the new picture
            return np.asarray(observe.grab(area), dtype=int)

        differs = lambda a, b: round(float((np.abs(a - b).max(axis=2) > 8).mean()) * 100, 2)
        frame = list(observe.recent_frames.values())[-1][0]
        with open(os.path.join("bench", "selftest", "captured_frame.jpg"), "wb") as f:
            f.write(frame.jpeg)  # exactly what the model got (before the protection is switched off)
        shown = picture()
        self.in_ui(lambda: overlay.show(False))
        behind = picture()
        self.in_ui(lambda: overlay.show(True))
        self.in_ui(lambda: win.hide_from_capture(overlay.hwnd, False))
        control = picture()  # now it must be visible, else this test proves nothing
        self.in_ui(lambda: win.hide_from_capture(overlay.hwnd, True))
        self.out["capture"] = {"method": overlay.capture_method, "differs_pct": differs(shown, behind),
                               "control_pct": differs(control, behind)}

    def press(self, button: str) -> None:
        """Click a button of the overlay: with the real mouse, or with a fake event in a dry run."""
        overlay = self.app.overlay
        x, y = overlay.px(356 if button == "pause" else 388), overlay.px(28)
        if self.real:
            import pyautogui
            left, top = win.rect(overlay.hwnd)[:2]
            pyautogui.click(left + x, top + y)
        else:
            self.in_ui(lambda: overlay.canvas.event_generate("<Button-1>", x=x, y=y))

    def check_buttons(self) -> None:
        window = win.foreground()
        result = self.out["buttons"] = {}
        self.press("pause")
        result["pause works"] = self.wait(lambda: self.agent.paused, 2)
        result["focus after pause"] = win.foreground() == window
        self.press("pause")
        result["resume works"] = self.wait(lambda: not self.agent.paused, 2)
        result["focus after resume"] = win.foreground() == window
        self.press("stop")
        end = now() + 5
        while self.agent.running() and now() < end:
            time.sleep(0.01)
        result["stop ends the agent"] = not self.agent.running()
        result["focus after stop"] = win.foreground() == window

    # ---------- the script ----------

    def script(self) -> None:
        try:
            if not self.wait(lambda: self.mic.start and {"stt_connected", "live_connected"}
                             <= {e for _, e, _ in list(self.events)}, 30):
                raise RuntimeError("no connection to the model")
            if self.app:
                self.in_ui(self.watch_focus)
            start = now()
            self.wait(lambda: now() - start > 1.5, 3)  # the first frame reaches the model
            self.out["start_t"] = now()
            for n in range(PER_KIND):
                self.command(2 * n, "voice")
                self.command(2 * n + 1, "typed")
            self.command(2 * PER_KIND, "voice", chat=True)
            self.out["end_t"] = now()
            if self.app:
                self.check_capture()
                self.check_buttons()
        except Exception as exc:
            self.out["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            self.agent.stop()
            if self.agent.thread:
                self.agent.thread.join(8)
            self.out["clean_stop"] = not self.agent.running()
            self.out.update(lag=self.lag, turns=turns)
            with open(os.path.join("bench", "logs", f"{self.run}.json"), "w", encoding="utf-8") as f:
                json.dump(self.out, f)
            if self.app:
                self.app.ask(self.app.quit)

    def go(self) -> None:
        threading.Thread(target=self.follow_parent, daemon=True).start()
        worker = threading.Thread(target=self.script, name="script")
        self.agent.start() if self.app is None else self.app.start()
        worker.start()
        if self.app:
            self.app.overlay.root.mainloop()
        worker.join()

    def follow_parent(self) -> None:
        """If the parent dies, nobody guards the focus any more: stop at once."""
        sys.stdin.read()
        if "clean_stop" not in self.out:
            os._exit(3)


def main(overlay_on: bool, run: str) -> None:
    from skydive.selftest import speech_files
    observe.TRACE = True
    Block(overlay_on, run, speech_files(), not execute.dry_run()).go()
