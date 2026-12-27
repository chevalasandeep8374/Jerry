"""Freefall's voice clips through Jerry's whole listening path, with the REAL speech-to-text.

The clips are Freefall's (MIT, see THIRD_PARTY_NOTICES.md): synthetic voices, 16 kHz mono,
no real person (tests/freefall_adapted/data/). Jerry listens after "Hey Jerry", so each clip
is played right after a "Hey Jerry," said by a Windows voice, like a user would. A fake
microphone plays it all in real time (bench/test_assistant.py's FakeMic). Everything after the
microphone is Jerry's: VAD, Gemini speech-to-text, talk.py, direct.py; the screen model is the
mock (no model cost) and DRY_RUN=1 (nothing is clicked).

Per clip we log what Jerry heard and these times, with bench/voice_bench.py's definitions:
  vad lag        audio_end (Jerry's) - the true end of the clip (audio_end_ref)
  heard          speech_end - true end   (when Jerry treats the sentence as finished)
And what Jerry did: a request, a stop (cancelled), or nothing (silence, a cough).
N passes over all 16 clips. Costs speech-to-text only (about 16 x 6 s of audio a pass).

Run:  python -m bench.freefall_adapted.voice_clips --n 5
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

os.environ.update(ACTIVATION="jerry", DRY_RUN="1", FOLLOW_UP_S="3", JERRY_SPEAK="0")

from dotenv import load_dotenv  # noqa: E402

load_dotenv()


from agent import main as agent_main  # noqa: E402
from bench.run_bench import pct  # noqa: E402
from bench.test_assistant import FakeMic, build  # noqa: E402
from bench.wake.synth import RATE, say, voices  # noqa: E402
from tests.freefall_adapted.freefall_data import VOICE, VOICE_BENCH  # noqa: E402
from tests.freefall_adapted.jerry_adapter import wav  # noqa: E402

HERE = Path(__file__).parent
CLIPS = [("voice", n, t) for n, t in VOICE.items()] + [("voice_bench", n, t) for n, t in VOICE_BENCH.items()]
GAP_S = 6.0


def one_pass(rep: int) -> list[dict]:
    voice = next((v for v in voices() if "Heera" in v), voices()[0])
    hey = say("Hey Jerry,", voice)
    parts: list = [2.0]
    for folder, name, _ in CLIPS:
        parts += [(f"hey:{name}", hey), 0.15, (name, wav(name, folder)), GAP_S]
    audio, ends = build(parts)
    mic = FakeMic(audio)
    sys.modules["sounddevice"] = mic.module()
    run = time.strftime(f"run_ff_voice_clips_{rep}_%Y%m%d_%H%M%S")  # run_*: not in git
    seconds = len(audio) / RATE + 5
    asyncio.run(agent_main.main(agent_main.parse_args(["--mock", "--run", run, "--timeout", str(round(seconds))])))
    events = [json.loads(line) for line in open(os.path.join("bench", "logs", run + ".jsonl"), encoding="utf-8")]
    at = lambda sample: mic.started + sample / RATE  # noqa: E731
    rows = []
    for folder, name, text in CLIPS:
        start, end = ends[f"hey:{name}"][0], ends[name][1]
        t0, t1 = at(start), at(end) + GAP_S
        part = [e for e in events if t0 <= e["t"] < t1]
        first = lambda ev: next((e for e in part if e["event"] == ev), None)  # noqa: E731
        audio_end, speech_end = first("audio_end"), first("speech_end")
        action = next((e for e in part if e["event"] == "command_executed" and e.get("kind") != "done"), None)
        rows.append({
            "rep": rep, "clip": name, "said": text,
            "heard": speech_end.get("text") if speech_end else None,
            "vad_lag_ms": round((audio_end["t"] - at(end)) * 1000) if audio_end else None,
            "heard_ms": round((speech_end["t"] - at(end)) * 1000) if speech_end else None,
            "stopped": any(e["event"] == "cancelled" for e in part),
            "request": next((e.get("text") for e in part if e["event"] == "request_heard"), None),
            "action": action and action.get("kind"),
        })
        r = rows[-1]
        print(f"{rep} {name:13} heard {r['heard']!r:55} vad {r['vad_lag_ms']} ms  end {r['heard_ms']} ms  "
              f"stop={r['stopped']} action={r['action']}", flush=True)
    return rows


def report(rows: list[dict], n: int) -> str:
    f = lambda v: "-" if v is None else f"{v:,.0f}"  # noqa: E731
    lines = [f"# Freefall voice clips through Jerry (real speech-to-text, mock screen model), N={n}", "",
             "| clip | said | heard (last pass) | vad lag p50 ms | heard p50 / p95 ms | stopped | acted |",
             "|---|---|---|---:|---:|---:|---:|"]
    for _, name, text in CLIPS:
        rs = [r for r in rows if r["clip"] == name]
        lines.append(f"| {name} | {text or '-'} | {rs[-1]['heard'] or '-'} | {f(pct([r['vad_lag_ms'] for r in rs], 50))} | "
                     f"{f(pct([r['heard_ms'] for r in rs], 50))} / {f(pct([r['heard_ms'] for r in rs], 95))} | "
                     f"{sum(r['stopped'] for r in rs)}/{len(rs)} | {sum(bool(r['action']) for r in rs)}/{len(rs)} |")
    return "\n".join(lines)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser()
    p.add_argument("--n", type=int, default=5)
    a = p.parse_args()
    rows = [r for rep in range(1, a.n + 1) for r in one_pass(rep)]
    (HERE / "results_voice_clips.json").write_text(json.dumps(rows, indent=1, ensure_ascii=False), encoding="utf-8")
    text = report(rows, a.n)
    (HERE / "results_voice_clips.md").write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
