"""Test of "Hey Jerry" with the REAL agent and the REAL cloud speech-to-text (mock model, DRY_RUN=1).

A fake microphone plays a Windows voice (Indian English) saying, in one breath:
    "Hey Jerry, open YouTube"   -> listen must hear the WHOLE sentence (audio from before it
                                   connected is given to it) and "open YouTube" runs (dry run)
    ... quiet ...               -> IDLE after FOLLOW_UP_S (4 s here)
    "Hey Jerry, stop"           -> cancelled, IDLE

Costs a few seconds of speech-to-text. Run:  python -m bench.test_wake_stt
"""
from __future__ import annotations

import asyncio
import json
import os
import sys

from dotenv import load_dotenv

os.environ.update(ACTIVATION="jerry", DRY_RUN="1", FOLLOW_UP_S="4")
load_dotenv()

from agent import main as agent_main  # noqa: E402
from bench.test_assistant import FakeMic, build  # noqa: E402
from bench.wake.synth import RATE, say, voices  # noqa: E402

RUN = "test_wake_stt"


def main() -> int:
    voice = [v for v in voices() if "Heera" in v][0]
    audio, ends = build([2.0, ("cmd", say("Hey Jerry, open YouTube", voice)), 7.0,
                         ("stop", say("Hey Jerry, stop", voice)), 3.0])
    mic = FakeMic(audio)
    sys.modules["sounddevice"] = mic.module()
    path = os.path.join("bench", "logs", RUN + ".jsonl")
    if os.path.exists(path):
        os.remove(path)
    asyncio.run(agent_main.main(agent_main.parse_args(["--mock", "--run", RUN, "--timeout", "22"])))

    events = [json.loads(line) for line in open(path, encoding="utf-8")]
    at = lambda sample: mic.started + sample / RATE  # noqa: E731
    find = lambda name, after=0.0, **f: next(  # noqa: E731
        (e for e in events if e["event"] == name and e["t"] >= after and all(e.get(k) == v for k, v in f.items())), None)
    results = []

    def check(name, ok, detail=""):
        results.append(bool(ok))
        print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))

    cmd_start, cmd_end = ends["cmd"]
    heard = [e["text"] for e in events if e["event"] == "transcript" and e.get("final")]
    check("speech-to-text heard the whole sentence, from 'Hey' on",
          any("hey jerry" in t.lower() and "youtube" in t.lower() for t in heard), f"heard {heard}")
    opened = find("command_executed", kind="open")
    check("'open YouTube' ran (dry run)", opened and opened["args"].get("name", "").lower() == "youtube",
          f"{(opened['t'] - at(cmd_end)) * 1000:,.0f} ms after the end of the phrase, connecting included"
          if opened else "")
    idle = find("jerry_state", after=at(cmd_end), state="idle")
    check("IDLE again after the follow-up time", idle and idle.get("reason", "").endswith("without a command"))
    stop_start, stop_end = ends["stop"]
    cancelled = find("cancelled", after=at(stop_start), reason="hey jerry stop")
    check("'Hey Jerry, stop' cancels", cancelled,
          f"{(cancelled['t'] - at(stop_end)) * 1000:+,.0f} ms from the end of the phrase" if cancelled else "")
    last = [e for e in events if e["event"] == "jerry_state"][-1]
    check("ends IDLE", last["state"] == "idle")
    print(f"{sum(results)}/{len(results)} passed  (log: {path})")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
