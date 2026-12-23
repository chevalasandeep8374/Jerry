"""Compare the two local wake-word detectors on YOUR recordings (bench/wake/record.py).

    python -m bench.wake.compare                  -> table + bench/wake/results.md
    python -m bench.wake.compare --folder set2    -> the second set (results_set2.md)

Per detector: "Hey Jerry" found (target >= 18/20), one-breath "Hey Jerry, open YouTube" found,
stop phrases found and how fast after the end of the phrase (target < 300 ms), "Stop the
music" must NOT stop, sound-alikes and 3 minutes of normal talk must not wake it.
Only the summary numbers are written to the results file, never the audio.
"""
from __future__ import annotations

import argparse
import glob
import os
import statistics
import time

import numpy as np

from agent.core import wake
from bench.wake.synth import RATE, load

HERE = os.path.dirname(__file__)
REC = os.path.join(HERE, "recordings")
CHUNK = 960  # 60 ms, like the real microphone stream


def speech_end(audio: np.ndarray) -> float:
    """Seconds: the end of the last 20 ms piece that is clearly louder than the room."""
    frames = audio[: len(audio) // 320 * 320].astype(np.float32).reshape(-1, 320)
    rms = np.sqrt((frames ** 2).mean(axis=1))
    loud = np.flatnonzero(rms > max(rms.max() * 0.12, np.percentile(rms, 20) * 3))
    return (loud[-1] + 1) * 0.02 if loud.size else 0.0


def events(spotter, audio: np.ndarray) -> list[tuple[str, float]]:
    """Feed the audio (+1 s of silence) in 60 ms chunks -> [(event, seconds)]."""
    spotter.reset()
    audio = np.concatenate([audio, np.zeros(RATE, np.int16)])
    found = []
    for i in range(0, len(audio), CHUNK):
        if e := spotter.feed(audio[i:i + CHUNK]):
            found.append((e, (i + CHUNK) / RATE))
    return found


def bad_take(audio: np.ndarray) -> bool:
    """No speech, or speech from the first moment on: the start was cut off (the first recorder
    opened the mic after the beep; record.py's own check is the same, < 0.1 s)."""
    frames = audio[: len(audio) // 320 * 320].astype(np.float32).reshape(-1, 320)
    loud = np.flatnonzero(np.sqrt((frames ** 2).mean(axis=1)) > 300)
    return loud.size < 5 or loud[0] * 0.02 < 0.1


def files(prefix: str) -> list[str]:
    """Only good takes; the bad ones are listed in SKIPPED."""
    good = []
    for f in sorted(glob.glob(os.path.join(REC, f"{prefix}_[0-9]*.wav"))):
        if prefix != "talk" and bad_take(load(f)):
            SKIPPED.add(os.path.basename(f))
        else:
            good.append(f)
    return good


SKIPPED: set[str] = set()
NOTES = """Notes:
- Set 2 has no talk recording: its "normal talk" column uses set 1's 3 minutes.
- Vosk is not perfectly repeatable: on the same talk the US model sometimes hears one "stop"
  (a borderline "hey it ..."), sometimes none. A stop in IDLE does nothing.
- CPU, measured on the live microphone in a quiet room for 60 s (not in this script):
  one Vosk model 3.0% of one core, both models 5.7% of one core (0.4% of the whole CPU).
"""


def evaluate(name: str, spotter) -> dict:
    r: dict = {"name": name}

    def run(prefix: str, want: str | None) -> tuple[int, int, list[float], int]:
        hit = n = wrong = 0
        delays = []
        for f in files(prefix):
            a = load(f)
            got = events(spotter, a)
            n += 1
            kinds = [e for e, _ in got]
            if want and want in kinds:
                hit += 1
                t = next(t for e, t in got if e == want)
                delays.append((t - speech_end(a)) * 1000)
            if want is None and kinds:
                wrong += 1
            if want == "wake" and "stop" in kinds:
                wrong += 1
        return hit, n, delays, wrong

    r["wake"] = run("hey_jerry", "wake")
    r["wake_cmd"] = run("hey_jerry_cmd", "wake")
    stops = [run(p, "stop") for p in ("stop", "stop_now", "sleep")]
    r["stop"] = (sum(s[0] for s in stops), sum(s[1] for s in stops), [d for s in stops for d in s[2]], 0)
    r["not_stop"] = run("not_stop", None)
    r["near"] = run("near", None)
    talk = files("talk") or sorted(glob.glob(os.path.join(HERE, "recordings", "talk_[0-9]*.wav")))  # set 2 has none
    r["talk_events"], r["talk_min"] = 0, 0.0
    for f in talk:
        a = load(f)
        r["talk_events"] += len(events(spotter, a))
        r["talk_min"] += len(a) / RATE / 60
    return r


def fmt(hit_n_delays) -> str:
    hit, n, delays, _ = hit_n_delays
    text = f"{hit}/{n}"
    if delays:
        text += f" ({statistics.median(delays):.0f} ms after the end, max {max(delays):.0f})"
    return text


def main() -> None:
    global REC
    p = argparse.ArgumentParser()
    p.add_argument("--folder", default="")
    args = p.parse_args()
    REC = os.path.join(HERE, "recordings", args.folder)
    if not files("hey_jerry"):
        raise SystemExit("No recordings yet: run  python -m bench.wake.record  first.")
    detectors = [("Vosk, Indian English model", lambda: wake.VoskSpotter("vosk-model-small-en-in-0.4")),
                 ("Vosk, US English model", lambda: wake.VoskSpotter("vosk-model-small-en-us-0.15")),
                 ("Vosk, both models (either one)", lambda: wake.make("vosk2"))]
    if os.path.exists(os.path.join(wake.MODELS, "hey_jerry_oww.npz")):
        detectors.append(("openWakeWord + our classifier", lambda: wake.OwwSpotter()))
    rows = [evaluate(name, make()) for name, make in detectors]
    lines = ["| Detector | \"Hey Jerry\" found | one breath + command | stop found | \"Stop the music\" stopped it "
             "| sound-alikes that fired | false events in normal talk |",
             "|---|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['name']} | {fmt(r['wake'])} | {fmt(r['wake_cmd'])} | {fmt(r['stop'])} "
                     f"| {r['not_stop'][3]}/{r['not_stop'][1]} | {r['near'][3]}/{r['near'][1]} "
                     f"| {r['talk_events']} in {r['talk_min']:.1f} min |")
    table = "\n".join(lines)
    skipped = (f"Skipped {len(SKIPPED)} takes with no speech or a cut-off start: "
               + ", ".join(sorted(SKIPPED))) if SKIPPED else "No takes skipped."
    print(table + "\n" + skipped)
    name = f"results_{args.folder}.md" if args.folder else "results.md"
    with open(os.path.join(HERE, name), "w", encoding="utf-8") as f:
        f.write("# Wake word: Vosk vs openWakeWord on the user's voice\n\n"
                f"Run {time.strftime('%Y-%m-%d %H:%M')}. Recordings: bench/wake/record.py (not in git).\n\n"
                + table + "\n\n" + skipped + "\n\n" + NOTES)


if __name__ == "__main__":
    main()
