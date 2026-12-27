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


import numpy as np  # noqa: E402

from agent import main as agent_main  # noqa: E402
from bench.run_bench import pct  # noqa: E402
from bench.test_assistant import FakeMic, build  # noqa: E402
from bench.wake.synth import RATE, say, voices  # noqa: E402
from tests.freefall_adapted.freefall_data import VOICE, VOICE_BENCH  # noqa: E402
from tests.freefall_adapted.jerry_adapter import wav  # noqa: E402

HERE = Path(__file__).parent
CLIPS = [("voice", n, t) for n, t in VOICE.items()] + [("voice_bench", n, t) for n, t in VOICE_BENCH.items()]
GAP_S = 6.0


def timeline() -> tuple[np.ndarray, dict]:
    """The audio of one pass: 2 s quiet, then per clip "Hey Jerry," + the clip + GAP_S quiet."""
    voice = next((v for v in voices() if "Heera" in v), voices()[0])
    hey = say("Hey Jerry,", voice)
    parts: list = [2.0]
    for folder, name, _ in CLIPS:
        parts += [(f"hey:{name}", hey), 0.15, (name, wav(name, folder)), GAP_S]
    return build(parts)


def analyze(events: list[dict], at, ends: dict, rep: int) -> list[dict]:
    """What Jerry did with each clip. Times are from the true end of the clip (audio_end_ref).
      heard     the final transcript of the sentence (the last one in the clip's window)
      end_ms    the LAST speech_end: when Jerry treated the whole sentence as finished
      vad_ms    the last local-VAD audio_end (the VAD's own idea of the end of speech)
      early     a speech_end BEFORE the clip ended: Jerry closed the sentence at a pause
      acted     what ran (dry run); stopped: a cancel by 'stop' / 'Hey Jerry, stop'"""
    rows = []
    for _, name, text in CLIPS:
        start, end = ends[f"hey:{name}"][0], ends[name][1]
        t_end = at(end)
        part = [e for e in events if at(start) <= e["t"] < t_end + GAP_S]
        finals = [e for e in part if e["event"] == "transcript" and e.get("final")]
        speech_ends = [e for e in part if e["event"] == "speech_end"]
        vad_ends = [e for e in part if e["event"] == "audio_end" and e.get("source") == "local_vad"]
        ms = lambda e: None if e is None else round((e["t"] - t_end) * 1000)  # noqa: E731
        rows.append({
            "rep": rep, "clip": name, "said": text,
            "heard": finals[-1].get("text") if finals else (speech_ends[-1].get("text") if speech_ends else None),
            "end_ms": ms(speech_ends[-1] if speech_ends else None),
            "vad_ms": ms(vad_ends[-1] if vad_ends else None),
            "early": [e.get("text") for e in speech_ends if e["t"] < t_end - 0.05 and ends[f"hey:{name}"][1] < end],
            "woke": any(e["event"] == "wake_word" and e.get("kind") == "wake" for e in part),
            "stopped": any((e["event"] == "cancelled" and e.get("reason") in ("user said stop", "hey jerry stop"))
                           or (e["event"] == "wake_word" and e.get("kind") == "stop") for e in part),
            "acted": [f'{e["kind"]} {e.get("args", {}).get("name") or e.get("args", {}).get("text") or ""}'.strip()
                      for e in part if e["event"] == "command_executed" and e.get("kind") != "done"],
        })
        r = rows[-1]
        print(f"{rep} {name:13} heard {r['heard']!r:58} end {r['end_ms']} ms  vad {r['vad_ms']} ms  "
              f"early={r['early']} stop={r['stopped']} acted={r['acted']}", flush=True)
    return rows


def one_pass(rep: int) -> tuple[list[dict], dict]:
    audio, ends = timeline()
    mic = FakeMic(audio)
    sys.modules["sounddevice"] = mic.module()
    run = time.strftime(f"run_ff_voice_clips_{rep}_%Y%m%d_%H%M%S")  # run_*: not in git
    seconds = len(audio) / RATE + 5
    asyncio.run(agent_main.main(agent_main.parse_args(["--mock", "--run", run, "--timeout", str(round(seconds))])))
    log = os.path.join("bench", "logs", run + ".jsonl")
    events = [json.loads(line) for line in open(log, encoding="utf-8")]
    at = lambda sample: mic.started + sample / RATE  # noqa: E731
    return analyze(events, at, ends, rep), {"rep": rep, "log": log, "mic_started": mic.started}


def reanalyze(results: Path) -> tuple[list[dict], list[dict]]:
    """Read the logs of an earlier run again. If the microphone's start time was not saved (the
    first version of this script), it is recovered from the first clip: its first speech_end was
    stored as heard_ms after the clip's true end."""
    old = json.loads(results.read_text(encoding="utf-8"))
    _, ends = timeline()
    passes = old["passes"] if isinstance(old, dict) else None
    reps = sorted({r["rep"] for r in (old["rows"] if passes else old)})
    rows, found = [], []
    for rep in reps:
        if passes:
            info = next(p for p in passes if p["rep"] == rep)
            log, started = info["log"], info["mic_started"]
        else:
            log = sorted(Path("bench", "logs").glob(f"run_ff_voice_clips_{rep}_*.jsonl"))[-1]
            first_row = next(r for r in old if r["rep"] == rep and r["clip"] == CLIPS[0][1])
            events = [json.loads(line) for line in open(log, encoding="utf-8")]
            first_end = next(e["t"] for e in events if e["event"] == "speech_end")
            started = first_end - first_row["heard_ms"] / 1000 - ends[CLIPS[0][1]][1] / RATE
        events = [json.loads(line) for line in open(log, encoding="utf-8")]
        rows += analyze(events, lambda sample, s0=started: s0 + sample / RATE, ends, rep)
        found.append({"rep": rep, "log": str(log), "mic_started": started, "recovered": not passes})
    return rows, found


def report(rows: list[dict], n: int) -> str:
    f = lambda v: "-" if v is None else f"{v:,.0f}"  # noqa: E731
    lines = [f"# Freefall voice clips through Jerry (real speech-to-text, mock screen model), N={n}", "",
             "Times from the true end of the clip. end = Jerry treats the sentence as finished (last "
             "speech_end); vad = local VAD's end of speech; early = Jerry closed the sentence at a pause "
             "inside the clip and acted on the first part.", "",
             "| clip | said | heard (last pass) | end p50 / p95 ms | vad p50 ms | early | stopped | acted (last pass) |",
             "|---|---|---|---:|---:|---:|---:|---|"]
    for _, name, text in CLIPS:
        rs = [r for r in rows if r["clip"] == name]
        lines.append(f"| {name} | {text or '-'} | {rs[-1]['heard'] or '-'} | "
                     f"{f(pct([r['end_ms'] for r in rs], 50))} / {f(pct([r['end_ms'] for r in rs], 95))} | "
                     f"{f(pct([r['vad_ms'] for r in rs], 50))} | {sum(bool(r['early']) for r in rs)}/{len(rs)} | "
                     f"{sum(r['stopped'] for r in rs)}/{len(rs)} | {', '.join(rs[-1]['acted']) or '-'} |")
    return "\n".join(lines)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser()
    p.add_argument("--n", type=int, default=5)
    p.add_argument("--reanalyze", action="store_true", help="read the logs of the last run again (no cloud)")
    a = p.parse_args()
    out = HERE / "results_voice_clips.json"
    if a.reanalyze:
        rows, passes = reanalyze(out)
        n = len(passes)
    else:
        done = [one_pass(rep) for rep in range(1, a.n + 1)]
        rows, passes, n = [r for rs, _ in done for r in rs], [info for _, info in done], a.n
    out.write_text(json.dumps({"passes": passes, "rows": rows}, indent=1, ensure_ascii=False), encoding="utf-8")
    text = report(rows, n)
    (HERE / "results_voice_clips.md").write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
