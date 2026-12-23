"""Train the small "Hey Jerry" / stop classifier on top of openWakeWord's audio features.

Training audio comes ONLY from the Windows voices (bench/wake/synth.py), never from the user's
recordings: those are kept for the test (bench/wake/compare.py), so the test is fair.

    python -m bench.wake.train_oww      (about 10 minutes, CPU)  -> models/hey_jerry_oww.npz
"""
from __future__ import annotations

import os
import random
import time

import numpy as np
from sklearn.neural_network import MLPClassifier

from agent.core.wake import MODELS
from bench.wake.synth import RATE, say, voices

WAKE = ["Hey Jerry", "Hey, Jerry", "Hey Jerry!", "Hey Jerry."]
STOP = ["Hey Jerry, stop", "Hey Jerry stop", "Stop now", "Stop now!", "Go to sleep", "Jerry, stop"]
NEGATIVE = [
    # sound-alikes
    "Hey Jenny", "Hey Cherry", "Hey, very good", "Hey, sorry", "Hey there", "Hey Siri", "Hey Google", "Hey John",
    "Jerry is my friend", "Hey Terry", "Hey Jelly", "Hey merry Christmas", "Cherry pie", "Hey, Jay", "Hey, Jimmy",
    "Stop the music", "Stop it", "Stop the video", "Go to settings", "Go to school", "Go to sleep mode settings later",
    "Sleep well", "Not now", "Stop", "Hey", "Jerry", "Okay Jerry",
    # commands and talk
    "Open YouTube", "Close this tab", "Scroll down", "Play the next song", "Pause the video", "Increase the volume",
    "Search for lo-fi music", "Open Gmail and write an email", "What time is it", "I went to the market yesterday",
    "Can you call me later", "The weather is nice today", "Let us watch a movie tonight", "My phone battery is low",
    "I will send you the file", "Where are you going", "This is a very good song", "Please tell me the answer",
    "We have a meeting at three", "Did you finish your homework", "Turn off the lights", "I am feeling hungry",
    "Can you hear me", "Let me check", "Very nice", "Thank you so much", "How much does it cost",
    "The train is late again", "Open the door please", "Send me the photos", "I don't know",
]
RATES = (0.75, 0.9, 1.0, 1.15, 1.3)
PITCHES = ("-15%", "+0%", "+15%")
WINDOW = int(2.0 * RATE)  # 2 s of audio per training example -> the last 16 feature frames


def noise(n: int) -> np.ndarray:
    """Room noise: white noise filtered a bit (pinkish), random level."""
    white = np.random.randn(n)
    pink = np.convolve(white, np.ones(8) / 8, mode="same")
    return pink * random.uniform(20, 400)


def place(clip: np.ndarray, end_s: float, before: np.ndarray | None = None) -> np.ndarray:
    """A 2 s window in which the clip ends end_s seconds before the window ends."""
    out = noise(WINDOW)
    end = WINDOW - int(end_s * RATE)
    if end > WINDOW:  # the clip goes on after the window: keep only what fits
        clip, end = clip[: max(0, len(clip) - (end - WINDOW))], WINDOW
    start = end - len(clip)
    if before is not None and start > 0:  # other speech just before
        piece = before[-start:]
        out[start - len(piece):start] += piece * random.uniform(0.3, 1.0)
    out[max(0, start):end] += clip[max(0, -start):] * random.uniform(0.4, 1.6)
    return out.clip(-32768, 32767).astype(np.int16)


def synthesize() -> dict[str, list[np.ndarray]]:
    """All training clips, made once and kept in models/ (about 3 minutes to make)."""
    cache = os.path.join(MODELS, "oww_train_clips.npz")
    if os.path.exists(cache):
        saved = np.load(cache, allow_pickle=True)
        return {k: list(saved[k]) for k in saved.files}
    clips: dict[str, list[np.ndarray]] = {"wake": [], "stop": [], "neg": []}
    for v in voices():
        for r in RATES:
            for p in PITCHES:
                clips["wake"] += [say(x, v, r, p) for x in WAKE]
                clips["stop"] += [say(x, v, r, p) for x in STOP]
        for r in (0.9, 1.15):
            clips["neg"] += [say(x, v, r, random.choice(PITCHES)) for x in NEGATIVE]
    os.makedirs(MODELS, exist_ok=True)
    np.savez(cache, **{k: np.array(v, dtype=object) for k, v in clips.items()})
    return clips


def main() -> None:
    random.seed(1)
    np.random.seed(1)
    t = time.time()
    clips = synthesize()
    print({k: len(v) for k, v in clips.items()}, f"clips in {time.time() - t:.0f} s")

    windows, labels = [], []
    talk = clips["neg"]
    for label, name in ((1, "wake"), (2, "stop")):
        for c in clips[name]:
            for _ in range(3):  # ends 0-0.25 s before the window ends: the detector may fire a bit late
                windows.append(place(c, random.uniform(0.0, 0.25), random.choice(talk) if random.random() < 0.4 else None))
                labels.append(label)
            cut = c[: int(len(c) * random.uniform(0.3, 0.6))]  # only the start ("Hey Je..."): not yet
            windows.append(place(cut, random.uniform(0, 0.2)))
            labels.append(0)
    for c in clips["neg"]:
        for _ in range(4):
            windows.append(place(c, random.uniform(-0.5, 0.6), random.choice(talk) if random.random() < 0.5 else None))
            labels.append(0)
    for _ in range(400):  # only room noise
        windows.append(noise(WINDOW).astype(np.int16))
        labels.append(0)
    print(len(windows), "windows; counts", np.bincount(labels))

    from openwakeword.utils import AudioFeatures
    features = AudioFeatures(inference_framework="onnx")
    x = features.embed_clips(np.stack(windows), batch_size=64)[:, -16:, :].reshape(len(windows), -1)
    y = np.array(labels)
    print("features", x.shape, f"{time.time() - t:.0f} s")

    clf = MLPClassifier(hidden_layer_sizes=(64,), alpha=1e-3, max_iter=400, early_stopping=True, random_state=1)
    clf.fit(x, y)
    print("validation accuracy", round(clf.best_validation_score_, 3))
    weights = {}
    for i, (w, b) in enumerate(zip(clf.coefs_, clf.intercepts_)):
        weights[f"W{i}"], weights[f"b{i}"] = w.astype(np.float32), b.astype(np.float32)
    os.makedirs(MODELS, exist_ok=True)
    np.savez(os.path.join(MODELS, "hey_jerry_oww.npz"), **weights)
    print(f"saved models/hey_jerry_oww.npz in {time.time() - t:.0f} s")


if __name__ == "__main__":
    main()
