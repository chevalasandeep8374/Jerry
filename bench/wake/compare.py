"""Compare the two local wake-word detectors on YOUR recordings (bench/wake/record.py).

    python -m bench.wake.compare            -> table + bench/wake/results.md

Per detector: "Hey Jerry" found (target >= 18/20), one-breath "Hey Jerry, open YouTube" found,
stop phrases found and how fast after the end of the phrase (target < 300 ms), "Stop the
music" must NOT stop, sound-alikes and 3 minutes of normal talk must not wake it.
Only the summary numbers are written to the results file, never the audio.
"""
from __future__ import annotations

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


def files(prefix: str) -> list[str]:
    return sorted(glob.glob(os.path.join(REC, f"{prefix}_[0-9]*.wav")))


def evaluate(name: str, spotter) -> dict:
    r: dict = {"name": name}
    started = time.process_time()
    audio_s = 0.0

    def run(prefix: str, want: str | None) -> tuple[int, int, list[float], int]:
        nonlocal audio_s
        hit = n = wrong = 0
        delays = []
        for f in files(prefix):
            a = load(f)
            audio_s += len(a) / RATE + 1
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
    talk = files("talk")
    r["talk_events"], r["talk_min"] = 0, 0.0
    for f in talk:
        a = load(f)
        audio_s += len(a) / RATE
        r["talk_events"] += len(events(spotter, a))
        r["talk_min"] += len(a) / RATE / 60
    r["cpu"] = (time.process_time() - started) / max(audio_s, 1)  # CPU seconds per second of audio
    return r


def fmt(hit_n_delays) -> str:
    hit, n, delays, _ = hit_n_delays
    text = f"{hit}/{n}"
    if delays:
        text += f" ({statistics.median(delays):.0f} ms after the end, max {max(delays):.0f})"
    return text


def main() -> None:
    if not files("hey_jerry"):
        raise SystemExit("No recordings yet: run  python -m bench.wake.record  first.")
    detectors = [("Vosk, Indian English model", lambda: wake.VoskSpotter("vosk-model-small-en-in-0.4")),
                 ("Vosk, US English model", lambda: wake.VoskSpotter("vosk-model-small-en-us-0.15"))]
    if os.path.exists(os.path.join(wake.MODELS, "hey_jerry_oww.npz")):
        detectors.append(("openWakeWord + our classifier", lambda: wake.OwwSpotter()))
    rows = [evaluate(name, make()) for name, make in detectors]
    lines = ["| Detector | \"Hey Jerry\" found | one breath + command | stop found | \"Stop the music\" stopped it "
             "| sound-alikes that fired | false events in normal talk | CPU |",
             "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['name']} | {fmt(r['wake'])} | {fmt(r['wake_cmd'])} | {fmt(r['stop'])} "
                     f"| {r['not_stop'][3]}/{r['not_stop'][1]} | {r['near'][3]}/{r['near'][1]} "
                     f"| {r['talk_events']} in {r['talk_min']:.1f} min | {r['cpu'] * 100:.1f}% of one core |")
    table = "\n".join(lines)
    print(table)
    with open(os.path.join(HERE, "results.md"), "w", encoding="utf-8") as f:
        f.write("# Wake word: Vosk vs openWakeWord on the user's voice\n\n"
                f"Run {time.strftime('%Y-%m-%d %H:%M')}. Recordings: bench/wake/record.py (not in git).\n\n"
                + table + "\n")


if __name__ == "__main__":
    main()
