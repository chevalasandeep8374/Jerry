"""Record YOUR voice to test the wake word (about 7 minutes). Run it yourself in a terminal:

    python -m bench.wake.record

Each phrase: a beep, then speak while the line says RECORDING. Files go to
bench/wake/recordings/ (git ignores this folder: your voice is never committed).
Already recorded files are skipped, so you can stop with Ctrl+C and continue later.
To redo one take, delete its .wav file and run the script again.
"""
from __future__ import annotations

import os
import sys
import time
import wave

import numpy as np
import sounddevice as sd

RATE = 16000
OUT = os.path.join(os.path.dirname(__file__), "recordings")

# (file prefix, what to say, how many times, seconds per take)
SETS = [
    ("hey_jerry", "Hey Jerry", 20, 2.5),
    ("hey_jerry_cmd", "Hey Jerry, open YouTube   (in one breath, no pause)", 5, 4.0),
    ("stop", "Hey Jerry, stop", 10, 2.5),
    ("stop_now", "Stop now", 5, 2.0),
    ("sleep", "Go to sleep", 5, 2.5),
    ("not_stop", "Stop the music   (a normal command, must NOT stop Jerry)", 5, 2.5),
    ("near", "Hey Jenny", 2, 2.5), ("near", "Hey Cherry", 2, 2.5), ("near", "Hey, very good", 2, 2.5),
    ("near", "Jerry is my friend", 2, 3.0), ("near", "Hey, sorry", 2, 2.5),
    ("talk", "Talk normally about anything (your day, a movie, in English or Telugu)", 1, 180.0),
]


def beep() -> None:
    if sys.platform == "win32":
        import winsound
        winsound.Beep(880, 120)


def save(path: str, audio: np.ndarray) -> None:
    with wave.open(path, "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(RATE)
        f.writeframes(audio.tobytes())


def main() -> None:
    os.makedirs(OUT, exist_ok=True)
    print(f"Microphone: {sd.query_devices(kind='input')['name']}")
    print("Sit as you normally use the laptop. Speak at your normal volume.\n")
    counts: dict[str, int] = {}
    for prefix, phrase, times, seconds in SETS:
        todo = []
        for _ in range(times):
            counts[prefix] = counts.get(prefix, 0) + 1
            path = os.path.join(OUT, f"{prefix}_{counts[prefix]:02d}.wav")
            if not os.path.exists(path):
                todo.append(path)
        if not todo:
            continue
        input(f'\nNext: say  "{phrase}"  {len(todo)} time(s). Press Enter to start...')
        for i, path in enumerate(todo, 1):
            time.sleep(0.6)
            beep()
            print(f"  [{i}/{len(todo)}] RECORDING {seconds:.0f} s ...", end="", flush=True)
            audio = sd.rec(int(seconds * RATE), samplerate=RATE, channels=1, dtype="int16")
            sd.wait()
            save(path, audio[:, 0])
            level = int(np.abs(audio).max())
            print(" saved" + ("   (very quiet: speak a bit louder?)" if level < 1500 else ""))
    print(f"\nDone. {len(os.listdir(OUT))} files in {OUT}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nStopped. Run it again to continue where you left off.")
