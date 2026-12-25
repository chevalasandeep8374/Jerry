"""Spec tests 7 and 8 with the whole agent (real wake word, speech-to-text and model), DRY_RUN=1:
nothing is clicked or typed.

    idle  (test 8): 5 minutes of normal talk without "Hey Jerry" -> 0 cloud calls.
    talk30 (test 1, second half): 30 minutes of normal talk and video-like narration in all
                    5 Windows voices, with sound-alike words, without "Hey Jerry" -> at most 1
                    false wake (and no cloud call while IDLE).
                    Counted two ways: the cloud events in the log (speech-to-text or model
                    connected, a model request, a transcript), and the agent's own internet
                    connections (TCP port 443), looked at every 5 s.
    stop  (test 7): "Hey Jerry, open YouTube, search for lo-fi music and play the first video",
                    then "Hey Jerry, stop" while the plan runs -> the plan ends, Jerry is IDLE,
                    no action after the stop.

A fake microphone plays a Windows voice (your microphone is not used).

Run:  python -m bench.test_idle_stop idle      (5 min 20 s)
      python -m bench.test_idle_stop talk30    (31 min)
      python -m bench.test_idle_stop stop      (about 40 s)
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time

LOGS = os.path.join("bench", "logs")
IDLE_S = 300.0
TALK = [  # everyday talk; none of it is "Hey Jerry"
    "The weather is nice today, let us go to the market in the evening.",
    "Did you finish the report for the meeting tomorrow morning?",
    "I think we should order some food, I am really hungry now.",
    "My brother is coming home this weekend with his family.",
    "Please remember to call the bank about the new card.",
    "The train was late again, so I reached the office at ten.",
    "Can you open the window, it is very hot in this room.",
    "We watched a movie last night, it was really funny.",
    "Let us play some music while we clean the kitchen.",
    "Send me the photos from the trip when you are free.",
]
MORE_TALK = [  # more everyday talk, some with words that sound a bit like the name
    "Hey there, how was your day at college?",
    "I am very tired, I will sleep early tonight.",
    "Sorry, I could not hear you, the fan is too loud.",
    "We need to hurry, the bus leaves in five minutes.",
    "She bought cherry tomatoes and some fresh bread.",
    "The ferry to the island was full this morning.",
    "My uncle Gerald lives in Hyderabad with his kids.",
    "Merry Christmas to you and your whole family.",
    "Is it going to rain tomorrow, or will it be sunny?",
    "Every Sunday we visit my grandmother in the village.",
    "Do you want tea or coffee with your breakfast?",
    "The jelly in the fridge is for the children.",
    "Hey, did you see the cricket match yesterday?",
    "That was a very close game, India won in the last over.",
    "I have to submit my assignment before Friday.",
    "Can you help me move this table to the other room?",
    "Our neighbour's dog keeps barking all night.",
    "The price of vegetables has gone up again this week.",
    "I forgot my charger at home, can I borrow yours?",
    "We should plan a trip to Goa in January.",
    "He is learning to play the guitar on weekends.",
    "Turn left at the temple and the shop is on your right.",
    "My phone battery dies so fast these days.",
    "Let me check my calendar and I will call you back.",
    "The new restaurant near the station is really good.",
    "Please do not forget to water the plants.",
    "I watched a documentary about the ocean last night.",
    "Jenny and Harry are coming to the party on Saturday.",
    "The kids are playing football in the park.",
    "Who left the lights on in the kitchen?",
]
NARRATION = [  # like a video or a podcast: long, with short pauses
    "Welcome back to the channel. In today's video we are going to look at five simple ways to save "
    "money every month. The first tip is very easy, and most people never think about it.",
    "The city was quiet in the early morning. Fishermen were already at the harbour, and the first "
    "ferry of the day was getting ready to leave for the island.",
    "Now add two cups of water, a pinch of salt and the chopped onions. Stir it well and let it cook "
    "on a low flame for about ten minutes, until it turns golden brown.",
    "In the second half the home team played much better. They scored twice in ten minutes, and the "
    "crowd was on its feet until the very last whistle.",
    "Scientists say the new telescope can see galaxies that are more than ten billion years old. "
    "This could change what we know about the early universe.",
    "If you liked this video, do not forget to like and subscribe, and tell me in the comments what "
    "you want to see next. See you in the next one.",
]
CLOUD = ("stt_connected", "live_connected", "model_request_sent", "model_usage", "frame_prefilled",
         "transcript", "model_first_token")
T2 = "Hey Jerry, open YouTube, search for lo-fi music and play the first video"


def child(mode: str, run: str) -> None:
    os.environ.update(ACTIVATION="jerry", JERRY_SPEAK="0")
    from dotenv import load_dotenv
    load_dotenv()
    import asyncio

    import psutil

    from agent import main as agent_main
    from bench.test_assistant import FakeMic, build
    from bench.wake.synth import RATE, say, voices

    from agent.core import assistant
    os.environ.update(DRY_RUN="1")
    assistant.FOLLOW_UP_S = 15.0  # the real default: importing bench.test_assistant set it to 4
    voice = [v for v in voices() if "Heera" in v][0]
    if mode == "talk30":
        import random
        rng, parts, total = random.Random(7), [], 0.0
        everyone, cache = voices(), {}
        lines = [(t, 0) for t in TALK + MORE_TALK] + [(t, 1) for t in NARRATION]
        while total < 1800.0:
            text, narration = rng.choice(lines)
            who = rng.choice(everyone)
            if (text, who) not in cache:
                cache[text, who] = say(text, who)
            clip = cache[text, who]
            gap = rng.uniform(0.2, 0.6) if narration else rng.uniform(0.5, 4.0)
            parts += [("talk", clip), gap]
            total += len(clip) / RATE + gap
        audio, ends = build(parts)
        audio = audio[:int(1800.0 * RATE)]
    elif mode == "idle":
        parts, total = [], 0.0
        while total < IDLE_S:
            for text in TALK:
                clip = say(text, voice)
                parts += [("talk", clip), 4.0]
                total += len(clip) / RATE + 4.0
        audio, ends = build(parts)
        audio = audio[:int(IDLE_S * RATE)]
    else:
        audio, ends = build([2.0, ("task", say(T2, voice)), 1.0, ("stop", say("Hey Jerry, stop", voice)), 12.0])
    mic = FakeMic(audio)
    sys.modules["sounddevice"] = mic.module()

    connections: list = []

    def watch_net() -> None:  # the agent's own open internet connections, every 5 s
        me = psutil.Process()
        while True:
            try:
                open_443 = [c for c in me.net_connections(kind="tcp")
                            if c.raddr and c.raddr.port == 443 and c.status == "ESTABLISHED"]
            except psutil.Error:
                open_443 = []
            connections.append([time.time(), len(open_443)])
            time.sleep(5)
    threading.Thread(target=watch_net, daemon=True).start()
    if sys.platform == "win32":  # the PC went to sleep after 26 min of the first talk30 run:
        import ctypes            # keep it awake while this process runs (ends with the process)
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)  # CONTINUOUS | SYSTEM_REQUIRED

    asyncio.run(agent_main.main(agent_main.parse_args(["--run", run, "--timeout", f"{len(audio) / RATE + 3:.0f}"])))
    at = lambda sample: mic.started + sample / RATE  # noqa: E731
    with open(os.path.join(LOGS, run + ".extra.json"), "w", encoding="utf-8") as f:
        json.dump({"ends": {k: [at(a), at(b)] for k, (a, b) in ends.items()} if mode == "stop" else {},
                   "mic_started": mic.started, "connections": connections}, f)


def read(run: str) -> tuple[list[dict], dict]:
    events = [json.loads(line) for line in open(os.path.join(LOGS, run + ".jsonl"), encoding="utf-8")]
    extra = json.load(open(os.path.join(LOGS, run + ".extra.json"), encoding="utf-8"))
    return events, extra


def report_idle(run: str, wakes_allowed: int = 0) -> bool:
    events, extra = read(run)
    started = next(e for e in events if e["event"] == "agent_started")
    cloud = [e for e in events if e["event"] in CLOUD]
    heard = [e for e in events if e["event"] == "wake_word" and e.get("kind") == "wake"]
    taken_back = [e for e in events if e["event"] == "jerry_state" and e.get("reason") == "not 'Hey Jerry' after all"]
    # a false wake that Jerry took back (wake.py: "hey ... jerry" with a gap) is not counted
    wakes = [w for w in heard if not any(0 < b["t"] - w["t"] < 10 for b in taken_back)]
    stops = [e for e in events if e["event"] == "wake_word" and e.get("kind") == "stop"]  # in IDLE: nothing
    states = [e.get("state") for e in events if e["event"] == "jerry_state"]
    open_now = [n for _, n in extra["connections"]]
    minutes = (events[-1]["t"] - extra["mic_started"]) / 60
    print(f"dry_run={started['dry_run']} | {minutes:.1f} min of talk without 'Hey Jerry'")
    stamps = [t for t, _ in extra["connections"]]  # every 5 s while the process runs
    paused = sum(b - a for a, b in zip(stamps, stamps[1:]) if b - a > 60)
    if paused:
        print(f"WARNING: nothing ran for {paused / 60:.0f} min (the PC slept?): only "
              f"{minutes - paused / 60:.0f} min of the talk was played")
    print(f"cloud events: {len(cloud)} {sorted({e['event'] for e in cloud})}")
    print(f"false wakes: {len(wakes)} | a stop phrase heard while IDLE (does nothing): "
          f"{len(stops)} | Jerry states: {sorted(set(s for s in states if s))}")
    print(f"open internet connections (every 5 s): max {max(open_now, default=0)}, "
          f"samples with any: {sum(1 for n in open_now if n)}/{len(open_now)}")
    awake, since = 0.0, None
    for e in (e for e in events if e["event"] == "jerry_state"):
        if e.get("state") != "idle" and since is None:
            since = e["t"]
        elif e.get("state") == "idle" and since is not None:
            awake, since = awake + e["t"] - since, None
    print(f"'Hey Jerry' heard {len(heard)}x, taken back {len(taken_back)}x (a gap between the words) | "
          f"awake {awake:.0f} s in all")
    for e in heard:
        back = next((b for b in taken_back if 0 < b["t"] - e["t"] < 10), None)
        print(f"   wake at {(e['t'] - extra['mic_started']) / 60:.1f} min: "
              + (f"taken back {back['t'] - e['t']:.1f} s later" if back else "kept (a false wake)"))
    if wakes_allowed:  # a false wake opens speech-to-text: then cloud calls are expected
        ok = len(wakes) <= wakes_allowed
        print(f"FALSE WAKE TEST: {'PASS' if ok else 'FAIL'} ({len(wakes)} in {minutes:.0f} min, "
              f"target <= {wakes_allowed})")
        return ok
    ok = not cloud and not wakes and max(open_now, default=0) == 0
    print("IDLE TEST:", "PASS (0 cloud calls)" if ok else "FAIL")
    return ok


def report_stop(run: str) -> bool:
    events, extra = read(run)
    started = next(e for e in events if e["event"] == "agent_started")
    stop_end = extra["ends"]["stop"][1]
    plans = [e for e in events if e["event"] in ("plan_made", "plan_extended")]
    steps_before = [e["goal"] for e in events if e["event"] == "step_done" and e["t"] < stop_end]
    idle = next((e for e in events if e["event"] == "jerry_state" and e.get("state") == "idle"
                 and e["t"] > extra["ends"]["stop"][0]), None)
    finished = next((e for e in events if e["event"] == "task_finished" and e["t"] > extra["ends"]["task"][0]), None)
    after = [e for e in events if e["event"] == "command_executed" and idle and e["t"] > idle["t"]]
    heard_stop = next((e for e in events if e["event"] == "wake_word" and e.get("kind") == "stop"), None)
    print(f"dry_run={started['dry_run']} | plan: {plans[-1]['steps'] if plans else None}")
    print(f"steps done before the stop: {steps_before}")
    print(f"task finished: {finished and {k: finished[k] for k in ('ok', 'why') if k in finished}}")
    if idle:
        print(f"IDLE {round((idle['t'] - stop_end) * 1000)} ms after the end of 'Hey Jerry, stop' "
              f"(reason: {idle.get('reason')})")
    print(f"actions after IDLE: {len(after)} {[e['kind'] for e in after]}")
    if finished and heard_stop and finished["ok"] and finished["t"] <= heard_stop["t"]:
        print("STOP TEST: INCONCLUSIVE (the plan ended before the stop was heard: run it again)")
        return False
    ok = bool(plans) and finished is not None and not finished["ok"] and idle is not None and not after
    print("STOP TEST:", "PASS" if ok else "FAIL")
    return ok


def main(mode: str) -> int:
    run = f"p7_{mode}"
    for old in (run + ".jsonl", run + ".extra.json"):
        if os.path.exists(os.path.join(LOGS, old)):
            os.remove(os.path.join(LOGS, old))
    subprocess.run([sys.executable, "-m", "bench.test_idle_stop", "--child", mode, run], check=False,
                   env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    ok = report_stop(run) if mode == "stop" else report_idle(run, 1 if mode == "talk30" else 0)
    return 0 if ok else 1


if __name__ == "__main__":
    if len(sys.argv) > 3 and sys.argv[1] == "--child":
        child(sys.argv[2], sys.argv[3])
    else:
        sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "stop"))
