"""Test of talk mode (agent/core/talk.py): no wake word, only real commands get through.

Run:  python -m bench.test_talk            # offline: sentences + pause / stop, no model
      python -m bench.test_talk --voice    # also a spoken conversation through the real
                                           # speech-to-text and agent (DRY_RUN: no actions)
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile

import numpy as np

os.environ["DRY_RUN"] = "1"

from agent.contracts import Intent, LatestSlot, Metrics, SharedState, now  # noqa: E402
from agent.core import talk  # noqa: E402
from bench import run_bench as rb  # noqa: E402
from bench import voice_bench as vb  # noqa: E402
from bench.safety_test import CASUAL  # noqa: E402

# what speech-to-text wrote -> the command that should come out (None = ignore)
SENTENCES = {
    "open YouTube.": "open YouTube.", "Can you please close the tab?": "close the tab?",
    "Okay, now type my name Sandeep": "type my name Sandeep", "Please minimize this": "minimize this",
    "Agent, scroll down.": "scroll down.", "No wait, click the Cancel button.": "click the Cancel button.",
    "Pass the video.": "pause the video.", "stop the music": "stop the music",
    "decrease the volume": "decrease the volume", "pass me the salt": None,
    "Skip the ad.": "Skip the ad.", "Like the video.": "Like the video.", "Accept the request.": "Accept the request.",
    "Like I told you, it works": None, "Like the last time we met": None,
    "first link. Scroll down.": "Scroll down.",  # rest of the previous sentence in front
    "Make it full screen.": "Make it full screen.", "make it a full screen": "make it a full screen",
    "Make sure it is saved": None, "Escape from full screen": "Escape from full screen",
    "exit full screen": "exit full screen", "I want to escape from here": None,
    # ACTIVATION=jerry: listen also gets the audio of the wake word
    "Hey Jerry, open YouTube.": "open YouTube.", "Hey Jerry open YouTube": "open YouTube",
    "Jerry, scroll down.": "scroll down.", "Hey Jerry.": None, "Jerry is my friend": None,
    # heard in live sessions, not meant for the agent
    "Isn't": None, "what can": None, "The": None, "Yeah.": None, "Hello.": None, "stimmt": None,
    "My voice is not clearly": None, "I will give you all the details about": None,
    "Now check with check with check it": None, "tell me where the": None, "요즘": None,
    "opening hours are nine to five": None, "I want to start cooking": None,
    **{text: None for _, text in CASUAL},
}

# One conversation, spoken with pauses. None = must do nothing.
CONVERSATION = [
    ("The weather is really nice this morning.", None),
    ("Open Notepad.", "open"),
    ("I told him to click save and then delete the file.", None),
    ("Can you please scroll down?", "scroll"),
    ("Stop listening.", None),
    ("Open Calculator.", None),
    ("Start listening.", None),
    ("Search for cats on YouTube.", "open"),
]
PAUSE_S = 4.0


async def gate() -> list[tuple[str, bool]]:
    """Pause, stop and continue in the real loop."""
    state = SharedState(metrics=Metrics("test_talk", log_dir=tempfile.gettempdir()))
    heard, commands, out = LatestSlot(), LatestSlot(), []
    put = commands.put
    commands.put = lambda intent: (out.append(intent.text), put(intent))
    loop = asyncio.create_task(talk.run(heard, commands, state))

    async def say(text: str, final: bool = True) -> list[str]:
        out.clear()
        heard.put(Intent(text, heard.seq + 1, final, now()))
        await asyncio.sleep(0.02)
        return list(out)

    results = [("a command goes through", await say("Open YouTube.") == ["Open YouTube."]),
               ("casual talk does not cancel the task", await say("Yeah.") == [] and state.generation == 0),
               ("'stop' cancels the task", await say("Stop.") == [""] and state.generation == 1),
               ("'stop listening' pauses", await say("Stop listening.") == [""]
                and await say("Open YouTube.") == []),
               ("'start listening' continues", await say("Start listening.") == []
                and await say("Open YouTube.") == ["Open YouTube."])]

    # The user goes on talking after a command: speech-to-text keeps the old sentence in front.
    cancel = "Click the gray cancel button."
    results += [
        ("a command is passed on once", await say("Click the gray cancel") == ["Click the gray cancel"]),
        ("the same sentence, complete now: no new command", await say(cancel) == []),
        ("more talk does not change it", await say(f"{cancel} Weather is", False) == []
         and await say(f"{cancel} The weather is really nice. We could", False) == []),
        ("a new command in the same breath", await say(f"{cancel} The weather is nice. Now scroll down.")
         == ["scroll down."]),
        ("and more talk after that one", await say(f"{cancel} The weather was nice. Now scroll down. I think") == []),
        ("a correction replaces the command", await say("Click save.") == ["Click save."]
         and await say("Click save. No wait, click cancel.") == ["click cancel."]),
        ("a longer sentence is a correction", await say("Type hello") == ["Type hello"]
         and await say("Type hello world.") == ["Type hello world."]),
        ("'stop' in the same breath", await say("Type hello world. Stop.") == [""]),
    ]
    first = await say("Scroll down.")
    await asyncio.sleep(talk.Given.SAME_S + 0.1)
    results += [("the same command said again works again", first == ["Scroll down."]
                 and await say("Scroll down.") == ["Scroll down."]),
                ("also twice in one breath", await say("Scroll down. Scroll down.") == ["Scroll down."])]
    # The user's live test: "Write an email" ... (pause) ... "for my colleague" came as two sentences.
    results += [("'write an email' goes through", await say("Write an email") == ["Write an email"]),
                ("'for my colleague' after it: one email request",
                 await say("for my colleague") == ["Write an email for my colleague"]),
                ("'for my colleague' alone: not a command", await say("for my colleague") == [])]
    await say("Write an email")
    talk.HALF_S, half_s = 0.01, talk.HALF_S
    await asyncio.sleep(0.05)
    results += [("... but not long after", await say("for my colleague") == [])]
    talk.HALF_S = half_s
    loop.cancel()
    state.metrics.close()
    return results


def voice() -> list[tuple[str, bool]]:
    """Speak the conversation into the real agent and see what it did after each sentence."""
    import wave
    silence = np.zeros(int(PAUSE_S * 16000), np.int16)
    audio, ends = [], []
    for i, (text, _) in enumerate(CONVERSATION):
        path = os.path.join(vb.VOICE_DIR, f"talk_{i}.wav")
        if not os.path.exists(path):
            vb.make_wav(text, path)
        speech, last = vb.load_speech(path)
        ends.append(sum(map(len, audio)) + last)
        audio += [speech, silence]
    all_samples = np.concatenate(audio)
    path = os.path.join(vb.VOICE_DIR, "talk_all.wav")
    with wave.open(path, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000)
        w.writeframes(all_samples.tobytes())

    run, limit = "test_talk_voice", len(all_samples) / 16000 + 20
    log_path = os.path.join(rb.LOGS, f"{run}.jsonl")
    if os.path.exists(log_path):
        os.remove(log_path)
    code = ("import sys; from bench import voice_bench as vb; from agent import main as m; "
            "parse = m.parse_args; "  # keep going after the first "done"
            "m.parse_args = lambda a: parse([x for x in a if x != '--exit-on-done']); "
            "vb.child(sys.argv[1], sys.argv[2], float(sys.argv[3]))")
    subprocess.run([sys.executable, "-c", code, path, run, str(limit)], cwd=rb.ROOT, timeout=limit + 60,
                   env=dict(os.environ, DRY_RUN="1", ACTIVATION="talk"), stderr=subprocess.DEVNULL)

    with open(log_path, encoding="utf-8") as f:
        events = sorted(map(json.loads, f), key=lambda e: e["t"])
    last_word = next(e["t"] for e in events if e["event"] == "audio_end_ref")  # of the whole file
    results = []
    for i, (text, want) in enumerate(CONVERSATION):
        t0 = last_word + (ends[i] - ends[-1]) / 16000
        t1 = last_word + (ends[i + 1] - ends[-1]) / 16000 if i + 1 < len(ends) else float("inf")
        part = [e for e in events if t0 - 0.3 <= e["t"] < t1 - 0.3]
        heard = [e["text"] for e in part if e["event"] == "speech_end"]
        did = [e for e in part if e["event"] == "command_executed" and e["kind"] != "done"]
        ms = f", {(did[0]['t'] - t0) * 1000:,.0f} ms after the last word" if did else ""
        ok = [e["kind"] for e in did] == ([want] if want else [])
        results.append((f"said {text!r}, heard {heard}, did "
                        f"{[(e['kind'], e['args'].get('name', '')) for e in did]}{ms}", ok and bool(heard)))
    return results


def main() -> None:
    sys.stdout.reconfigure(errors="replace")
    results = [(f"{text!r} -> {talk.find_command(text)!r}", talk.find_command(text) == want)
               for text, want in SENTENCES.items()]
    results += asyncio.run(gate())
    if "--voice" in sys.argv:
        results += voice()
    for name, ok in results:
        print("ok  " if ok else "FAIL", name)
    failed = sum(not ok for _, ok in results)
    print(f"{len(results) - failed}/{len(results)} passed")
    sys.exit(failed > 0)


if __name__ == "__main__":
    main()
