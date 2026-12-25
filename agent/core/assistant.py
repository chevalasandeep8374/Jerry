"""Jerry's states and the local wake word (ACTIVATION=jerry, the default of the Jerry app).

    IDLE --"Hey Jerry"--> LISTENING --a sentence--> PLANNING --first action--> ACTING
     ^                       ^                                                  |
     |                       +------------ task done (no new action) -----------+
     +-- 15 s without speech after a task (FOLLOW_UP_S)
     +-- "Hey Jerry, stop" / "Stop now" / "Go to sleep": in EVERY state, also while acting

IDLE: listen (cloud speech-to-text) and infer (cloud model) are NOT running. Only
agent/core/wake.py hears the microphone, on this PC. No audio, no screenshots and no model
calls leave the PC. (observe still looks at the screen locally, so a picture is ready.)

On "Hey Jerry": a short beep, LISTENING, listen and infer start (they open their cloud
sessions), and listen first gets the audio from 1.5 s before the wake word on, so
"Hey Jerry open YouTube" in one breath loses no words.

The microphone is opened ONCE, here. listen.py still opens "sounddevice.InputStream", but
gets a stand-in that hands it our chunks (the same trick as jerry/mic.py).
WAITING_APPROVAL: agent/core/approval.py waits for "yes, send it" (it times out there, after 60 s).
"""
from __future__ import annotations

import asyncio
import collections
import contextlib
import os
import queue
import sys
import threading
import types

import numpy as np

from agent.contracts import Intent, SharedState, now
from agent.core import approval, execute, observe, talk, task, voice, wake

IDLE, LISTENING, PLANNING, ACTING, WAITING_APPROVAL = (
    "idle", "listening", "planning", "acting", "waiting_approval")
FOLLOW_UP_S = float(os.getenv("FOLLOW_UP_S", "15"))  # follow-ups without "Hey Jerry", then IDLE
BEFORE_WAKE_S = 1.5    # audio from before the wake word that listen still gets
CHUNK = 960            # 60 ms, the same as listen.py
ACTING_QUIET_S = 2.0   # no new action for this long: the task is over -> LISTENING
PLANNING_QUIET_S = 12.0  # nothing from the model for this long -> LISTENING
MODIFIERS = ("ctrl", "shift", "alt", "win")
current: "Assistant | None" = None  # the running one, for the app's play button
NOT_WAKE_S = 10.0      # "not_wake" (see wake.py) back to IDLE only this soon after the wake
# Events that mean "something is still going on": they keep Jerry awake.
ACTIVE_EVENTS = {"transcript", "audio_end", "speech_end", "intent_changed", "model_request_sent",
                 "command_executed", "plan_made", "plan_extended", "plan_changed", "step_started",
                 "step_done", "step_failed", "task_question", "task_finished", "task_given_up",
                 "approval_needed", "approval_ignored", *(APPROVAL_END := (
                     "approval_given", "approval_denied", "approval_expired", "approval_cancelled"))}
SPEECH_EVENTS = {"transcript", "audio_end", "speech_end", "intent_changed"}  # someone talks


class Microphone:
    """The real microphone. Each 60 ms chunk goes to: a short history (for listen's start),
    the local detector (in its own thread, so it never slows the agent), and listen.py while
    it runs."""

    def __init__(self, on_word) -> None:
        self.history: collections.deque = collections.deque(maxlen=100)  # (time, chunk), 6 s
        self.chunks: queue.Queue = queue.Queue(maxsize=100)  # for the detector thread
        self.listener = None      # listen.py's callback while listen runs
        self.give_from = 0.0      # listen gets the history from this time on
        self.lock = threading.Lock()
        self.on_word = on_word    # on_word(kind, time): called in the detector thread
        self.closed = False
        self.stream = None

    def open(self, sounddevice) -> None:
        self.stream = sounddevice.InputStream(samplerate=wake.RATE, channels=1, dtype="int16",
                                              blocksize=CHUNK, callback=self.callback)
        self.stream.__enter__()

    def close(self) -> None:
        self.closed = True
        if self.stream is not None:
            with contextlib.suppress(Exception):
                self.stream.__exit__(None, None, None)

    def callback(self, data, frames, time_info, status) -> None:  # the audio driver's thread
        chunk = np.array(data, dtype=np.int16)  # a copy: the driver reuses its buffer
        with self.lock:
            self.history.append((now(), chunk))
            if self.listener is not None:  # while Jerry speaks, listen hears silence
                heard = np.zeros_like(chunk) if voice.speaking.is_set() else chunk
                self.listener(heard, frames, time_info, status)
        with contextlib.suppress(queue.Full):
            self.chunks.put_nowait(chunk)

    def detect(self, spotter) -> None:
        """The detector thread: "Hey Jerry" -> on_word("wake"), a stop phrase -> on_word("stop")."""
        while not self.closed:
            try:
                chunk = self.chunks.get(timeout=0.5)
            except queue.Empty:
                continue
            kind = spotter.feed(chunk.reshape(-1))
            if kind:
                self.on_word(kind, now())

    def stand_in(self) -> types.ModuleType:
        """Looks like the sounddevice module to listen.py. Its InputStream gives listen the
        history since give_from first, then every new chunk."""
        mic = self

        class InputStream:
            active = True

            def __init__(self, callback, **_options) -> None:
                self.callback = callback

            def __enter__(self):
                with mic.lock:
                    for t, chunk in mic.history:
                        if t >= mic.give_from:
                            self.callback(chunk, len(chunk), None, None)
                    mic.listener = self.callback
                return self

            def __exit__(self, *_exc) -> None:
                with mic.lock:
                    if mic.listener is self.callback:
                        mic.listener = None

        module = types.ModuleType("sounddevice")
        module.InputStream = InputStream
        return module


def beep(high: bool) -> None:
    """A short beep in its own thread (winsound.Beep waits until it ends)."""
    import winsound
    tone = (1320, 90) if high else (660, 120)
    threading.Thread(target=winsound.Beep, args=tone, daemon=True).start()


def release_keys() -> None:
    """Let go of Ctrl, Shift, Alt and Win, in case a key combination was cut off."""
    if execute.dry_run():
        return
    import pyautogui
    for key in MODIFIERS:
        with contextlib.suppress(Exception):
            pyautogui.keyUp(key)


class Assistant:
    """Owns the listen and infer loops: they only run while Jerry is awake.

    start_listen() and start_infer() return a NEW coroutine each time (infer closes its
    model client when it is cancelled, so every wake gets a fresh one).
    """

    def __init__(self, state: SharedState, start_listen, start_infer) -> None:
        self.state = state
        self.start_listen, self.start_infer = start_listen, start_infer
        self.mode = ""
        self.awake_tasks: list[asyncio.Task] = []
        self.last_activity = 0.0  # anything going on, someone talking included
        self.last_command = 0.0   # the wake or something Jerry did (not just talk)
        self.woke_at = 0.0
        self.woken_by_word = False
        self.loop: asyncio.AbstractEventLoop | None = None
        self.mic: Microphone | None = None

    # ---------- states ----------

    def set(self, mode: str, why: str = "") -> None:
        if mode != self.mode:
            self.mode = mode
            self.state.metrics.log("jerry_state", state=mode, reason=why)

    def wake(self, why: str, heard_at: float | None = None) -> None:
        """IDLE -> LISTENING: beep, start listen and infer."""
        if self.mode != IDLE:
            self.last_activity = self.last_command = now()
            return
        if why != "typed":
            beep(high=True)
        if self.mic is not None:  # listen gets the audio from 1.5 s before the wake word on
            self.mic.give_from = (heard_at - BEFORE_WAKE_S) if heard_at else now()
        talk.awake = True  # "Go to sleep" heard by speech-to-text must not outlive the next wake
        self.last_activity = self.last_command = self.woke_at = now()
        observe.request_frame()  # a fresh picture for the model's first look
        self.awake_tasks = [asyncio.create_task(self.start_listen(), name="listen"),
                            asyncio.create_task(self.start_infer(), name="infer")]
        self.set(LISTENING, why)

    def sleep(self, why: str) -> None:
        """-> IDLE: listen and infer stop, which closes their cloud sessions."""
        for loop_task in self.awake_tasks:
            loop_task.cancel()  # they close their sessions while they end
        self.awake_tasks = []
        # A restarted infer must not pick up the old task again: an empty intent means "nothing".
        old = self.state.intent.get()
        if old is not None and old.text:
            self.state.intent.put(Intent("", old.version, True, now()))
        if self.mode not in ("", IDLE):
            beep(high=False)
        self.set(IDLE, why)

    def stop(self) -> None:
        """"Hey Jerry, stop": cancel the plan, empty the action queue, let go of keys, IDLE."""
        self.state.cancel_all("hey jerry stop")
        release_keys()
        self.sleep("stop")

    # ---------- what happens ----------

    def heard(self, kind: str, heard_at: float) -> None:
        """The local detector heard "wake" or "stop" (runs in the agent's loop)."""
        self.state.metrics.log("wake_word", kind=kind, state=self.mode,
                               delay_ms=round((now() - heard_at) * 1000, 1))
        if kind == "stop":
            if self.mode != IDLE:
                self.stop()
        elif kind == "not_wake":  # the words were "hey ... jerry" with a gap: not a call
            if (self.woken_by_word and self.mode in (LISTENING, PLANNING) and not task.busy()
                    and approval.pending is None and now() - self.woke_at < NOT_WAKE_S):
                self.sleep("not 'Hey Jerry' after all")
        else:
            self.woken_by_word = self.mode == IDLE  # this "wake" woke Jerry up (not_wake may undo it)
            self.wake("hey jerry", heard_at)

    def on_event(self, t: float, event: str, fields: dict) -> None:
        """Metrics subscriber: the other loops' events move the state."""
        if self.mode == IDLE:
            if event == "speech_end" and fields.get("source") == "text":
                self.wake("typed")  # a typed instruction works without "Hey Jerry"
            return
        if event == "speech_ignored":
            # Talk that is not a command does not keep Jerry awake: back to the time of the
            # last command, so people talking in the room send Jerry to sleep on time.
            self.last_activity = self.last_command
        elif event not in ACTIVE_EVENTS:
            return
        else:
            self.last_activity = now()
            if event not in SPEECH_EVENTS:
                self.last_command = now()
        if event == "approval_needed":
            self.set(WAITING_APPROVAL, fields.get("question", ""))
            return
        if event in APPROVAL_END:
            self.set(LISTENING, event)
            return
        if self.mode == WAITING_APPROVAL:
            return
        if event == "task_finished":
            self.set(LISTENING, "task done" if fields.get("ok") else "task stopped")
        elif event == "task_given_up":
            self.set(LISTENING, "gave up: " + fields.get("reason", ""))
        elif task.busy():  # a plan of several steps runs: its own "done"s are not the end
            if event in ("plan_made", "plan_changed") or (event == "step_started" and fields.get("tool") == "model"):
                self.set(PLANNING, event)
            elif event == "command_executed" and fields.get("kind") != "done":
                self.set(ACTING, fields.get("kind", ""))
        elif event == "speech_end" and fields.get("text"):
            self.set(PLANNING, "heard a sentence")
        elif event == "model_request_sent" and self.mode != ACTING:
            self.set(PLANNING, "asked the model")
        elif event == "command_executed":
            if fields.get("kind") == "done":
                self.set(LISTENING, "task done")
            else:
                self.set(ACTING, fields.get("kind", ""))
        elif event == "speech_ignored" and self.mode == PLANNING:
            self.set(LISTENING, "not a command")

    def tick(self) -> None:
        """Every 0.25 s: fall back when nothing happens."""
        for loop_task in self.awake_tasks:
            if loop_task.done() and not loop_task.cancelled() and loop_task.exception() is not None:
                raise loop_task.exception()  # a crashed listen or infer stops the agent, as before
        quiet = now() - self.last_activity
        if task.busy() or approval.pending is not None:
            self.last_activity = now()  # a plan runs, or Jerry waits for "yes, send it": stay awake
        elif self.mode == ACTING and quiet > ACTING_QUIET_S:
            self.set(LISTENING, "no new action")
        elif self.mode == PLANNING and quiet > PLANNING_QUIET_S:
            self.set(LISTENING, "the model said nothing")
        elif self.mode == LISTENING and quiet > FOLLOW_UP_S:
            self.sleep(f"{FOLLOW_UP_S:g} s without a command")

    async def run(self) -> None:
        global current
        self.loop = loop = asyncio.get_running_loop()
        spotter = await asyncio.to_thread(wake.make)  # loading the model takes about 1 s

        def from_thread(kind: str, heard_at: float) -> None:
            loop.call_soon_threadsafe(self.heard, kind, heard_at)

        from agent.brain import listen
        listen.AUDIO_QUEUE_CHUNKS = 100  # 6 s: the history before listen connected fits in
        self.mic = Microphone(from_thread)
        before = sys.modules.get("sounddevice")
        if before is None:
            import sounddevice as before
        self.mic.open(before)  # through jerry/mic.py if the app installed it (level bar, pause)
        sys.modules["sounddevice"] = self.mic.stand_in()  # listen.py now gets our chunks
        self.state.metrics.subscribe(self.on_event)
        threading.Thread(target=self.mic.detect, args=(spotter,), name="wake word", daemon=True).start()
        self.state.metrics.log("wake_ready", engine=type(spotter).__name__, follow_up_s=FOLLOW_UP_S)
        self.sleep("started")
        current = self
        try:
            while True:
                await asyncio.sleep(0.25)
                self.tick()
        finally:
            current = None
            self.mic.close()
            sys.modules["sounddevice"] = before
            for loop_task in self.awake_tasks:
                loop_task.cancel()
            await asyncio.gather(*self.awake_tasks, return_exceptions=True)


async def run(state: SharedState, start_listen, start_infer) -> None:
    await Assistant(state, start_listen, start_infer).run()
