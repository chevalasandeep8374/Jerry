"""Record YOUR voice to test the wake word (about 7 minutes). Run it yourself in a terminal:

    python -m bench.wake.record                     -> bench/wake/recordings/
    python -m bench.wake.record --folder set2 --without talk   -> a second set, for a fair test
    python -m bench.wake.record --telugu            -> Telugu and English commands (about 4 min),
                                                       for bench/test_telugu_voice.py

Each phrase: a beep, then speak while the line says RECORDING. Files go to
bench/wake/recordings/ (git ignores this folder: your voice is never committed).
Already recorded files are skipped, so you can stop with Ctrl+C and continue later.
To redo one take, delete its .wav file and run the script again.
"""
from __future__ import annotations

import argparse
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


# Telugu: each command once, "Hey Jerry" and the command in one breath, as you would use it.
# The English ones check that listening for Telugu too does not make your English worse.
TELUGU_SETS = [
    ("te_cmd", "Hey Jerry, YouTube lo Mahesh Babu songs pettu", 1, 5.0),
    ("te_cmd", "Hey Jerry, volume konchem penchu", 1, 5.0),
    ("te_cmd", "Hey Jerry, sound tagginchu", 1, 5.0),
    ("te_cmd", "Hey Jerry, video aapu", 1, 5.0),
    ("te_cmd", "Hey Jerry, Notepad open cheyyi", 1, 5.0),
    ("te_cmd", "Hey Jerry, next song pettu", 1, 5.0),
    ("te_cmd", "Hey Jerry, ee tab close cheyyi", 1, 5.0),
    ("te_cmd", "Hey Jerry, kindaki scroll cheyyi", 1, 5.0),
    ("te_cmd", "Hey Jerry, mundu song pettu", 1, 5.0),
    ("te_cmd", "Hey Jerry, full screen cheyyi", 1, 5.0),
    ("en_cmd", "Hey Jerry, open YouTube and search for Mahesh Babu songs", 1, 6.0),
    ("en_cmd", "Hey Jerry, increase the volume", 1, 5.0),
    ("en_cmd", "Hey Jerry, pause the video", 1, 5.0),
    ("en_cmd", "Hey Jerry, close this tab", 1, 5.0),
    ("en_cmd", "Hey Jerry, scroll down", 1, 5.0),
    ("te_talk", "Say 'Hey Jerry', then talk in Telugu as if to a friend (food, your day). NO commands", 1, 30.0),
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


def problem(audio: np.ndarray) -> str:
    """Why a take is no good, or "" if it is fine."""
    frames = audio[: len(audio) // 320 * 320].astype(np.float32).reshape(-1, 320)
    loud = np.flatnonzero(np.sqrt((frames ** 2).mean(axis=1)) > 300)
    if loud.size < 5:
        return "I heard nothing"
    if loud[0] * 0.02 < 0.1:
        return "you started before the beep ended"
    if (loud[-1] + 1) * 0.02 > len(audio) / RATE - 0.1:
        return "you were still speaking when the time ended"
    return ""


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--folder", default="", help="a sub-folder of recordings/, e.g. set2")
    p.add_argument("--without", nargs="*", default=[], help="sets to skip, e.g. talk")
    p.add_argument("--telugu", action="store_true", help="Telugu and English commands instead")
    args = p.parse_args()
    sets = TELUGU_SETS if args.telugu else SETS
    out = os.path.join(OUT, args.folder)
    os.makedirs(out, exist_ok=True)
    print(f"Microphone: {sd.query_devices(kind='input')['name']}")
    print("Sit as you normally use the laptop. Speak at your normal volume.")
    print("Start speaking right AFTER the beep.\n")
    # ONE stream for the whole session: opening a new one after every beep lost the start of "Hey".
    stream = sd.InputStream(samplerate=RATE, channels=1, dtype="int16")
    stream.start()
    counts: dict[str, int] = {}
    for prefix, phrase, times, seconds in sets:
        if prefix in args.without:
            continue
        todo = []
        for _ in range(times):
            counts[prefix] = counts.get(prefix, 0) + 1
            path = os.path.join(out, f"{prefix}_{counts[prefix]:02d}.wav")
            if not os.path.exists(path):
                todo.append(path)
        if not todo:
            continue
        input(f'\nNext: say  "{phrase}"  {len(todo)} time(s). Press Enter to start...')
        i = 0
        while i < len(todo):
            time.sleep(0.6)
            beep()
            stream.read(stream.read_available)  # forget what came before the end of the beep
            print(f"  [{i + 1}/{len(todo)}] RECORDING {seconds:.0f} s ...", end="", flush=True)
            audio, _ = stream.read(int(seconds * RATE))
            audio = audio[:, 0].copy()
            why = problem(audio) if not prefix.endswith("talk") else ""
            if why:
                print(f" {why}: once more")
                continue
            save(todo[i], audio)
            i += 1
            print(" saved")
    stream.stop()
    print(f"\nDone. {len(os.listdir(out))} files in {out}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nStopped. Run it again to continue where you left off.")
