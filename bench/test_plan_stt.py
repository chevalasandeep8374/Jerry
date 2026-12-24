"""Plans from one spoken sentence, with the REAL agent and the REAL cloud speech-to-text
(mock model, DRY_RUN=1: nothing is clicked). A fake microphone plays a Windows voice:

    "Hey Jerry, open YouTube, search for lo-fi music and play the first video"   (spec task 2)
    "Hey Jerry, open Notepad, set the volume to 40 percent and play the next song" (spec task 3)

Checks: the plan has the right steps, every step is done, and how long from the end of the
sentence to the first action. Costs a few seconds of speech-to-text.

Run:  python -m bench.test_plan_stt
"""
from __future__ import annotations

import asyncio
import json
import os
import sys

from dotenv import load_dotenv

os.environ.update(ACTIVATION="jerry", DRY_RUN="1", JERRY_SPEAK="0")
load_dotenv()

from agent import main as agent_main  # noqa: E402
from agent.core import media, task  # noqa: E402
from bench.test_assistant import FakeMic, build  # noqa: E402
from bench.wake.synth import RATE, say, voices  # noqa: E402

TASKS = [
    ("Hey Jerry, open YouTube, search for lo-fi music and play the first video",
     ["open youtube", "search for lo-fi music on youtube", "play the first video"]),
    ("Hey Jerry, open Notepad, set the volume to 40 percent and play the next song",
     ["open notepad", "set the volume to 40 percent", "play the next song"]),
]


def main() -> int:
    media.has_media = lambda: True  # "the next song" is a direct step even if nothing plays now
    voice = [v for v in voices() if "Heera" in v][0]
    parts: list = [2.0]
    for i, (text, _) in enumerate(TASKS):
        parts += [(f"task{i}", say(text, voice)), 12.0]
    audio, ends = build(parts)
    mic = FakeMic(audio)
    sys.modules["sounddevice"] = mic.module()
    run = "test_plan_stt"
    path = os.path.join("bench", "logs", run + ".jsonl")
    if os.path.exists(path):
        os.remove(path)
    asyncio.run(agent_main.main(agent_main.parse_args(
        ["--mock", "--run", run, "--timeout", f"{len(audio) / RATE + 3:.0f}"])))

    events = [json.loads(line) for line in open(path, encoding="utf-8")]
    at = lambda sample: mic.started + sample / RATE  # noqa: E731
    results = []

    def check(name, ok, detail=""):
        results.append(bool(ok))
        print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))

    for i, (text, want) in enumerate(TASKS):
        start, end = ends[f"task{i}"]
        until = at(ends[f"task{i + 1}"][0]) if i + 1 < len(TASKS) else float("inf")
        mine = [e for e in events if at(start) <= e["t"] < until]
        # Speech-to-text may end the sentence early and send the rest (or all of it) again: then
        # there are two plans, or a one-step command and a plan. Together they must do every step once.
        plans = [e for e in mine if e["event"] in ("plan_made", "plan_extended", "plan_changed")]
        steps = list(dict.fromkeys(
            [g for p in plans for g in p["steps"]]
            + [e["text"] for e in mine if e["event"] == "request_heard"]))
        done = [e["goal"].lower() for e in mine if e["event"] == "step_done"] + [
            e["text"].lower() for e in mine if e["event"] == "request_heard"]
        finishes = [e for e in mine if e["event"] == "task_finished"]
        finished = {"ok": all(e["ok"] for e in finishes), "seconds": round(sum(e["seconds"] for e in finishes), 1),
                    "why": [e.get("why") for e in finishes if not e["ok"]]} if finishes or done else None
        first = next((e for e in mine if e["event"] == "command_executed" and e["kind"] != "done"), None)
        heard = [e["text"] for e in mine if e["event"] == "transcript" and e.get("final")]
        print(f"task {i + 2}: heard {heard}")
        # Speech-to-text may send the sentence in pieces: then the order can differ, but every
        # step must be in the plan and done exactly once.
        norm = lambda goals: sorted(task.key(g) for g in goals)  # "40%" == "40 percent" == "40"  # noqa: E731
        check(f"task {i + 2}: plan {steps}", sorted(set(norm(steps))) == norm(want))
        check(f"   all steps done once: {done}", finished and finished["ok"] and norm(done) == norm(want),
              f"{finished.get('seconds')} s {finished.get('why') or ''}" if finished else "not finished")
        check("   first action", first is not None,
              f"{(first['t'] - at(end)) * 1000:+,.0f} ms after the end of the sentence"
              + (" (started before the sentence ended)" if first and first["t"] < at(end) else "")
              if first else "")
    print(f"{sum(results)}/{len(results)} passed  (log: {path})")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
