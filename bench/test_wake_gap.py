"""Test of two fixes from the 30-minute false-wake test (bench/test_idle_stop.py talk30), with
no microphone and no cloud:

    1. "She bought cherry tomatoes": the Indian Vosk model heard "hey jerry", with a 0.36 s gap
       between "hey" and "jerry". A gap like that is not a wake word: a wake from a final
       result does not fire, a wake from a partial result is taken back ("not_wake").
    2. Jerry goes back to IDLE on "not_wake" (only if that wake woke it, and soon after).
    3. Talk that is not a command does not keep Jerry awake (the false wake in the test then
       stayed LISTENING for 1.3 minutes while people talked).

Run:  python -m bench.test_wake_gap      (1 s)
"""
from __future__ import annotations

import asyncio
import json
import os
import tempfile

os.environ["DRY_RUN"] = "1"

from agent.contracts import Metrics, SharedState, now  # noqa: E402
from agent.core import assistant, wake  # noqa: E402

results: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append(ok)
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))


def words(*spec):
    return [{"word": w, "start": a, "end": b, "conf": 1.0} for w, a, b in spec]


class FakeRecognizer:
    """Gives scripted Vosk results: a partial text, or ("final", words)."""

    def __init__(self, script: list) -> None:
        self.script, self.now = list(script), None

    def AcceptWaveform(self, _data) -> bool:
        self.now = self.script.pop(0)
        return isinstance(self.now, tuple)

    def PartialResult(self) -> str:
        return json.dumps({"partial": self.now})

    def Result(self) -> str:
        found = self.now[1]
        return json.dumps({"text": " ".join(w["word"] for w in found), "result": found})


def spotter_events(script: list, loud: tuple = ()) -> list:
    """loud: the steps where the person is still speaking (the others are quiet)."""
    import numpy as np
    s = object.__new__(wake.VoskSpotter)  # no model: the recognizer is a fake
    s.min_conf, s.use_partial, s.fired, s.last_partial, s.peak, s.quiet = 0.0, True, set(), None, 0.0, 0
    s.rec = FakeRecognizer(script)
    speech = (np.sin(np.arange(960) / 3) * 3000).astype(np.int16)
    return [e for e in (s.feed(speech if i in loud else np.zeros(960, np.int16)) for i in range(len(script))) if e]


TOGETHER = words(("hey", 0.21, 0.42), ("jerry", 0.42, 0.90))       # the user's take 02
GAP = words(("hey", 241.59, 241.92), ("jerry", 242.28, 242.67), ("to", 242.67, 242.8))  # "she bought cherry to..."


def test_wake() -> None:
    check("1a. 'hey jerry' said together", wake.said_together(TOGETHER))
    check("1b. 'hey ... jerry' with a 0.36 s gap", not wake.said_together(GAP))
    check("1c. other words: nothing to measure", wake.said_together(words(("hey", 0, 0.2), ("to", 0.5, 0.6))))
    got = spotter_events(["hey jerry", "hey jerry", ("final", TOGETHER)])
    check("1d. partial wake, final together -> only 'wake'", got == ["wake"], str(got))
    got = spotter_events(["hey jerry", "hey jerry", "hey jerry to", ("final", GAP)])
    check("1e. partial wake, final with the gap -> 'wake', then 'not_wake'", got == ["wake", "not_wake"], str(got))
    got = spotter_events([("final", GAP)])
    check("1f. only a final with the gap -> nothing", got == [], str(got))
    got = spotter_events([("final", words(("hey", 0, 0.2), ("jerry", 0.6, 1.0), ("stop", 1.0, 1.4)))])
    check("1g. a stop phrase is still a stop", got == ["stop"], str(got))
    # "Hey Jerry, scroll down": at "scr..." the words so far were "hey jerry stop" (all 5 voices).
    got = spotter_events(["hey jerry", "hey jerry", "hey jerry stop", "hey jerry stop", "hey jerry stop",
                          "hey jerry stop [unk]", ("final", words(("hey", 0, .2), ("jerry", .2, .6), ("stop", .6, .8),
                                                                  ("[unk]", .8, 1.2)))], loud=range(7))
    check("4a. 'hey jerry s(croll down)' while still speaking: a wake, NOT a stop", got == ["wake"], str(got))
    got = spotter_events(["hey jerry stop"] * 2 + ["hey jerry stop"] * (wake.QUIET_CHUNKS + 1), loud=(0, 1))
    check("4b. 'hey jerry stop', then quiet: a stop", got == ["stop"], str(got))
    check("4c. 'stop the music' is no stop", wake.kind_of("stop the music") is None
          and wake.kind_of("[unk] hey jerry stop") == "stop")


async def test_assistant() -> None:
    assistant.beep = lambda high: None  # no sound in the test
    state = SharedState(metrics=Metrics("test_wake_gap", log_dir=tempfile.gettempdir()))

    async def fake_loop():
        await asyncio.Event().wait()

    a = assistant.Assistant(state, fake_loop, fake_loop)
    a.sleep("started")

    a.heard("wake", now())
    a.heard("not_wake", now())
    check("2a. woken by the word, then not_wake -> IDLE", a.mode == assistant.IDLE, a.mode)

    a.wake("typed")
    a.heard("wake", now())      # awake already: this wake did not wake it
    a.heard("not_wake", now())
    check("2b. awake (typed), then a wake and not_wake -> stays awake", a.mode == assistant.LISTENING, a.mode)
    a.sleep("test")

    a.heard("wake", now())
    a.woke_at -= assistant.NOT_WAKE_S + 1
    a.heard("not_wake", now())
    check("2c. not_wake long after the wake -> stays awake", a.mode == assistant.LISTENING, a.mode)

    # 3. People keep talking after a wake, but say nothing Jerry should do.
    a.last_command = now() - assistant.FOLLOW_UP_S - 1  # the wake was a while ago
    a.on_event(now(), "transcript", {"text": "she bought cherry tomatoes"})
    a.tick()
    check("3a. while someone talks -> stays awake", a.mode == assistant.LISTENING, a.mode)
    a.on_event(now(), "speech_ignored", {"text": "she bought cherry tomatoes"})
    a.tick()
    check("3b. the sentence was not a command -> IDLE (FOLLOW_UP_S after the wake)",
          a.mode == assistant.IDLE, a.mode)

    a.heard("wake", now())
    a.on_event(now(), "model_request_sent", {})
    a.on_event(now(), "speech_ignored", {"text": "thanks"})
    a.tick()
    check("3c. after a command, small talk -> still awake for the follow-up time", a.mode != assistant.IDLE, a.mode)
    a.sleep("end")
    for t in a.awake_tasks:
        t.cancel()


def main() -> int:
    test_wake()
    asyncio.run(test_assistant())
    print(f"{sum(results)}/{len(results)} passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
