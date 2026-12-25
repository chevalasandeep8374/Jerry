"""Telugu on YOUR voice: your recordings (python -m bench.wake.record --telugu) through the whole
agent, with the REAL speech-to-text and the real Telugu translation (the screen model is a mock,
DRY_RUN=1: nothing is clicked). Two runs:

    TELUGU=1  speech-to-text hears en-IN, en-US and te-IN; Telugu is translated
    TELUGU=0  as before: English only

Checks: each Telugu command reaches Jerry as the right English command; your English commands
are understood at least as well with Telugu on; 30 s of Telugu talk does nothing.
Prints what was heard, so you can see every mistake. Costs about 3 minutes of speech-to-text.

Run:  python -m bench.test_telugu_voice
"""
from __future__ import annotations

import glob
import json
import os
import subprocess
import sys

REC = os.getenv("TELUGU_REC", os.path.join("bench", "wake", "recordings"))  # (another folder: a self-test)
GAP_S = 10.0
# words the command must have (any one of the choices), in the order of record.py's TELUGU_SETS
WANT = {
    "te_cmd_01": [("mahesh", "youtube")], "te_cmd_02": [("increase",), ("volume", "up")],
    "te_cmd_03": [("decrease",), ("reduce",), ("lower",), ("volume", "down")], "te_cmd_04": [("pause",), ("stop",)],
    "te_cmd_05": [("notepad",)], "te_cmd_06": [("next",)], "te_cmd_07": [("close", "tab")],
    "te_cmd_08": [("scroll", "down")], "te_cmd_09": [("previous",), ("back",)],
    "te_cmd_10": [("full", "screen"), ("fullscreen",)],
    "en_cmd_01": [("youtube", "mahesh")], "en_cmd_02": [("increase", "volume")], "en_cmd_03": [("pause",)],
    "en_cmd_04": [("close", "tab")], "en_cmd_05": [("scroll", "down")],
}


def takes() -> list[str]:
    return sorted(glob.glob(os.path.join(REC, "te_cmd_*.wav")) + glob.glob(os.path.join(REC, "en_cmd_*.wav"))
                  + glob.glob(os.path.join(REC, "te_talk_*.wav")))


def child(run: str) -> None:
    os.environ.update(ACTIVATION="jerry", DRY_RUN="1", JERRY_SPEAK="0")
    if sys.platform == "win32":  # the PC went into standby during a run: keep it (and the screen) on
        import ctypes            # while this process runs (ends with the process)
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001 | 0x00000002)
    from dotenv import load_dotenv
    load_dotenv()
    import asyncio

    from agent import main as agent_main
    from agent.core import media
    from bench.test_assistant import FakeMic, build
    from bench.wake.synth import RATE, load
    media.has_media = lambda: True
    parts: list = [2.0]
    for path in takes():
        parts += [(os.path.basename(path)[:-4], load(path)), GAP_S]
    audio, ends = build(parts)
    mic = FakeMic(audio)
    sys.modules["sounddevice"] = mic.module()
    asyncio.run(agent_main.main(agent_main.parse_args(
        ["--mock", "--run", run, "--timeout", f"{len(audio) / RATE + 3:.0f}"])))
    at = lambda sample: mic.started + sample / RATE  # noqa: E731
    with open(os.path.join("bench", "logs", run + ".ends.json"), "w", encoding="utf-8") as f:
        json.dump({k: [at(a), at(b)] for k, (a, b) in ends.items()}, f)


def report(run: str) -> dict:
    """take -> (what speech-to-text heard, the command that reached Jerry, ok)"""
    events = [json.loads(line) for line in open(os.path.join("bench", "logs", run + ".jsonl"), encoding="utf-8")]
    ends = json.load(open(os.path.join("bench", "logs", run + ".ends.json"), encoding="utf-8"))
    names = sorted(ends, key=lambda k: ends[k][0])
    out = {}
    for i, name in enumerate(names):
        until = ends[names[i + 1]][0] if i + 1 < len(names) else float("inf")
        mine = [e for e in events if ends[name][0] <= e["t"] < until]
        heard = " | ".join(e["text"] for e in mine if e["event"] == "transcript" and e.get("final"))
        command = " | ".join([e["text"] for e in mine if e["event"] == "request_heard"]
                             + [s for e in mine if e["event"] in ("plan_made", "plan_extended") for s in e["steps"]])
        english = " | ".join(e["english"] for e in mine if e["event"] == "translated" and e["english"])
        if name.startswith("te_talk"):
            ok = not command
        else:
            low = command.lower()
            ok = any(all(w in low for w in choice) for choice in WANT.get(name, [()]))
        out[name] = (heard, english, command, ok)
    return out


def main() -> int:
    if not takes():
        raise SystemExit("No Telugu recordings yet: run  python -m bench.wake.record --telugu  first.")
    results = {}
    for telugu in ("1", "0"):
        run = f"test_telugu_voice_{telugu}"
        for old in (run + ".jsonl", run + ".ends.json"):  # a new log for each run
            if os.path.exists(os.path.join("bench", "logs", old)):
                os.remove(os.path.join("bench", "logs", old))
        subprocess.run([sys.executable, "-m", "bench.test_telugu_voice", "--child", run], check=False,
                       env=dict(os.environ, PYTHONIOENCODING="utf-8", TELUGU=telugu))
        results[telugu] = report(run)
    for telugu, title in (("1", "TELUGU ON (en-IN, en-US, te-IN + translation)"), ("0", "TELUGU OFF (English only, as before)")):
        print(f"\n== {title}")
        for name, (heard, english, command, ok) in results[telugu].items():
            print(f"{'ok  ' if ok else 'MISS'} {name}: heard {heard!r}" + (f" -> English {english!r}" if english else "")
                  + f" -> Jerry got {command!r}")
    on, off = results["1"], results["0"]
    te = [n for n in on if n.startswith("te_cmd")]
    en = [n for n in on if n.startswith("en_cmd")]
    talk = [n for n in on if n.startswith("te_talk")]
    print(f"\nTelugu commands understood (Telugu on): {sum(on[n][3] for n in te)}/{len(te)}")
    print(f"English commands understood: Telugu on {sum(on[n][3] for n in en)}/{len(en)}, "
          f"Telugu off {sum(off[n][3] for n in en if n in off)}/{len(en)}")
    print(f"Telugu talk that did nothing (Telugu on): {sum(on[n][3] for n in talk)}/{len(talk)}")
    worse = sum(off[n][3] for n in en if n in off) - sum(on[n][3] for n in en)
    print("English with Telugu on:", "WORSE" if worse > 0 else "not worse")
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "--child":
        child(sys.argv[2])
    else:
        sys.exit(main())
