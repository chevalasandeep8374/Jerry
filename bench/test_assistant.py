"""Test of Jerry's states (agent/core/assistant.py) with no cloud and no real microphone.

A fake microphone plays speech made by the Windows voices (bench/wake/synth.py) in real time.
listen and infer are fakes that only note when they run. Checks:

    1. normal talk while IDLE              -> stays IDLE, listen and infer never start
    2. "Hey Jerry, open YouTube"            -> beep, LISTENING, listen and infer start, and listen
                                              gets the audio from BEFORE "Hey Jerry" (no lost words)
    3. "Stop the music"                     -> a normal command: NOT a stop
    4. "Hey Jerry, stop"                    -> actions cancelled, listen and infer end, IDLE,
                                              time from the end of the phrase is measured
    5. "Hey Jerry" and then nothing         -> IDLE again after FOLLOW_UP_S (4 s here)
    6. a typed instruction while IDLE       -> wakes it without the wake word

Run:  python -m bench.test_assistant      (about 40 s; WAKE_ENGINE=oww tests the other detector)
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import threading
import time
import types

os.environ["FOLLOW_UP_S"] = "4"
os.environ["DRY_RUN"] = "1"

import numpy as np  # noqa: E402

from agent.contracts import Metrics, SharedState, now  # noqa: E402
from agent.core import assistant  # noqa: E402
from bench.wake.synth import RATE, say, voices  # noqa: E402

CHUNK = assistant.CHUNK


class FakeMic:
    """Plays a long recording in real time, 60 ms per callback, like a microphone."""

    def __init__(self, audio: np.ndarray) -> None:
        self.audio, self.started = audio, 0.0

    def module(self) -> types.ModuleType:
        mic = self

        class InputStream:
            def __init__(self, callback, **_options) -> None:
                self.callback, self.running = callback, True

            def __enter__(self):
                threading.Thread(target=self.play, daemon=True).start()
                return self

            def __exit__(self, *_exc) -> None:
                self.running = False

            def play(self) -> None:
                mic.started = now()
                for i, start in enumerate(range(0, len(mic.audio) - CHUNK, CHUNK)):
                    if not self.running:
                        return
                    wait = mic.started + (i + 1) * CHUNK / RATE - now()
                    if wait > 0:
                        time.sleep(wait)
                    self.callback(mic.audio[start:start + CHUNK].reshape(-1, 1), CHUNK, None, None)

        module = types.ModuleType("sounddevice")
        module.InputStream = InputStream
        return module

    def time_of(self, sample: int) -> float:
        return self.started + sample / RATE


def build(parts: list) -> tuple[np.ndarray, dict]:
    """parts: seconds of quiet, or (name, audio). Returns the audio and where each name ends."""
    out, ends, at = [], {}, 0
    for p in parts:
        clip = np.zeros(int(p * RATE), np.int16) if isinstance(p, (int, float)) else p[1]
        out.append(clip)
        at += len(clip)
        if not isinstance(p, (int, float)):
            ends[p[0]] = (at - len(clip), at)
    audio = np.concatenate(out).astype(np.float32)
    audio += np.random.randn(len(audio)) * 30  # quiet room noise
    return audio.clip(-32768, 32767).astype(np.int16), ends


def make_audio() -> tuple[np.ndarray, dict]:
    voice = [v for v in voices() if "Heera" in v][0]  # Indian English
    print("voice:", voice)
    s = lambda text: say(text, voice)  # noqa: E731
    return build([1.5, ("talk", s("The weather is nice today, let us go to the market.")), 1.5,
                         ("wake", s("Hey Jerry, open YouTube")), 3.0,
                         ("music", s("Stop the music")), 1.5,
                         ("stop", s("Hey Jerry, stop")), 2.5,
                         ("wake2", s("Hey Jerry")), 6.0])


async def main(audio: np.ndarray, ends: dict) -> int:
    mic = FakeMic(audio)
    sys.modules["sounddevice"] = mic.module()

    state = SharedState(metrics=Metrics("test_assistant", log_dir=tempfile.gettempdir()))
    events: list = []
    state.metrics.subscribe(lambda t, e, f: events.append((t, e, f)))
    runs = {"listen": [], "infer": []}
    heard: list[np.ndarray] = []

    async def fake_listen():
        runs["listen"].append(now())
        loop = asyncio.get_running_loop()
        await asyncio.sleep(0.8)  # connecting to speech-to-text takes a while
        import sounddevice as sd  # the assistant's stand-in

        def callback(data, *_):
            chunk = np.array(data).reshape(-1)
            heard.append(chunk)
            if np.sqrt(np.mean(chunk.astype(np.float32) ** 2)) > 300:  # speech: like a partial transcript
                loop.call_soon_threadsafe(lambda: state.metrics.log("transcript", text="...", final=False))
        with sd.InputStream(samplerate=RATE, callback=callback):
            await asyncio.Event().wait()

    async def fake_infer():
        runs["infer"].append(now())
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            state.metrics.log("infer_closed")
            raise

    job = asyncio.create_task(assistant.run(state, fake_listen, fake_infer))
    duration = len(audio) / RATE
    typed_ok = False
    while not mic.started:  # the detector model loads first
        await asyncio.sleep(0.05)
    await asyncio.sleep(duration + 0.5)
    # 6. typed instruction while IDLE
    idle_before = assistant.current is not None and assistant.current.mode == assistant.IDLE
    state.metrics.log("speech_end", source="text", text="open notepad", intent_version=1)
    await asyncio.sleep(0.1)
    typed_ok = idle_before and assistant.current.mode == assistant.LISTENING
    job.cancel()
    await asyncio.gather(job, return_exceptions=True)

    def first(name, after=0.0, **match):
        for t, e, f in events:
            if e == name and t >= after and all(f.get(k) == v for k, v in match.items()):
                return t, f
        return None, None

    seconds = lambda sample: mic.time_of(sample)  # noqa: E731
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))

    w_start, w_end = ends["wake"]
    wake_t, _ = first("jerry_state", state="listening")
    check("1. talk while IDLE: no wake, listen and infer not started",
          wake_t is not None and not [t for t in runs["listen"] if t < seconds(w_start)])
    check("2. 'Hey Jerry, open YouTube' wakes it",
          wake_t is not None and seconds(w_start) < wake_t < seconds(w_end) + 1.5,
          f"{(wake_t - seconds(w_end)) * 1000:+.0f} ms after the end of the phrase" if wake_t else "no wake")
    check("   listen and infer started once", len(runs["listen"]) >= 1 and len(runs["infer"]) >= 1)
    got = np.concatenate(heard) if heard else np.zeros(0, np.int16)
    first_chunk = heard[0] if heard else None
    where = next((i for i in range(0, len(audio) - CHUNK, CHUNK)
                  if first_chunk is not None and np.array_equal(audio[i:i + CHUNK], first_chunk)), None)
    check("   listen got the audio from before 'Hey Jerry' (nothing lost while connecting)",
          where is not None and where <= w_start,
          f"listen's audio starts {(w_start - where) / RATE:.2f} s before the phrase" if where is not None else "")
    m_start, m_end = ends["music"]
    stop_t, stop_f = first("jerry_state", after=seconds(m_start), state="idle")
    s_start, s_end = ends["stop"]
    check("3. 'Stop the music' is not a stop", stop_t is not None and stop_t > seconds(s_start))
    cancel_t, _ = first("cancelled", after=seconds(s_start))
    closed_t, _ = first("infer_closed", after=seconds(s_start))
    delay = (cancel_t - seconds(s_end)) * 1000 if cancel_t else None
    check("4. 'Hey Jerry, stop' cancels and goes IDLE",
          cancel_t is not None and stop_f and stop_f.get("reason") == "stop" and closed_t is not None,
          f"cancelled {delay:+.0f} ms after the end of the phrase" if delay is not None else "")
    check("   stop within 300 ms of the end of the phrase (goal)", delay is not None and delay < 300)
    w2_start, w2_end = ends["wake2"]
    wake2_t, _ = first("jerry_state", after=seconds(w2_start), state="listening")
    idle2_t, idle2 = first("jerry_state", after=seconds(w2_start), state="idle")
    # The 4 s count from the last speech listen got: "Hey Jerry", given to it after 0.8 s connecting.
    quiet = idle2_t - seconds(w2_end) if idle2_t else None
    check("5. 'Hey Jerry' then nothing: IDLE after FOLLOW_UP_S",
          wake2_t is not None and quiet is not None and 4.0 <= quiet < 5.6,
          f"idle {quiet:.2f} s after the end of 'Hey Jerry'" if quiet else "")
    check("   listen started only on the 2 wakes and the typed one", len(runs["listen"]) == 3,
          f"{len(runs['listen'])} starts")
    check("6. a typed instruction wakes it", typed_ok)
    print("states:", [(round(t - mic.started, 2), f["state"], f["reason"]) for t, e, f in events if e == "jerry_state"])
    wakes = [(round((t - mic.started), 2), f["kind"], f["delay_ms"]) for t, e, f in events if e == "wake_word"]
    print("detector events (s into the audio, kind, ms in the queue):", wakes)
    print(f"{sum(results)}/{len(results)} passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main(*make_audio())))
