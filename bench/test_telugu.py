"""Test of Telugu commands (agent/core/telugu.py) with a fake model, no cloud:

    1. what counts as Telugu (Telugu letters, Telugu words in English letters), and what never
       goes to the model (an English command, English talk)
    1b. the rules on this PC: the sentences from the user's live test, no model needed
    2. translate(): the English command; "NONE", an error or a slow answer -> nothing
    3. in talk.py: a Telugu command goes on as the English command; Telugu talk is ignored;
       while Jerry waits for "yes, send it" nothing is translated (approvals stay English)
    4. "play Mahesh Babu songs on YouTube" (what "YouTube lo ... pettu" becomes) -> a search on
       YouTube, then the first video

Run:  python -m bench.test_telugu          (1 s)
      python -m bench.test_telugu --live   (+ the real model on 12 sentences, about 10 s)
"""
from __future__ import annotations

import asyncio
import sys
import tempfile

from agent.contracts import Intent, LatestSlot, Metrics, SharedState, now
from agent.core import approval, task, talk, telugu

results: list[bool] = []
LIVE = {  # sentence -> words the English command must have (None: not a command)
    "YouTube lo Mahesh Babu songs pettu": ("mahesh", "youtube"),
    "యూట్యూబ్ లో మహేష్ బాబు పాటలు పెట్టు": ("mahesh", "youtube"),
    "volume konchem penchu": ("increase", "volume"),
    "సౌండ్ తగ్గించు": ("decrease",),
    "video aapu": ("pause",),
    "Notepad open cheyyi": ("open", "notepad"),
    "next song pettu": ("next",),
    "ee tab close cheyyi": ("close", "tab"),
    "కిందకి scroll చెయ్యి": ("scroll", "down"),
    "inka mundu pettina song pettu": ("previous",),
    "nenu ninna cinema ki vellanu": None,
    "అన్నం తిన్నావా": None,
}


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))


# What speech-to-text wrote in the user's live Telugu test -> what the rules on this PC make of it
# (None: the model is asked). Live, the model timed out or was busy for 6 of these 21 sentences.
RULES = {
    "Chrome open chey.": "open Chrome", "YouTube open chey.": "open YouTube",
    "Full screen pettu.": "make it full screen", "Sound taggichu.": "decrease the volume",
    "Hey Jerry, sound taggincu.": "decrease the volume", "sound తగ్గించు": "decrease the volume",
    "Volume tagginchu.": "decrease the volume", "sound penchu": "increase the volume",
    "volume konchem penchu": "increase the volume", ". YouTube sound unmute chey.": "unmute",
    "Close chey.": "close", "Nice Papa song search chey.": "search Nice Papa song",
    "Mahesh Babu songs ani type chey.": "type Mahesh Babu songs", "first song open chey": "open first song",
    "Hey Jerry, YouTube lo Mahesh Babu songs pettu.": "play Mahesh Babu songs on YouTube",
    "ad skip chey": "skip ad", "next song pettu": "play the next song",
    "inka mundu pettina song pettu": "play the previous song", "కిందకి scroll చెయ్యి": "scroll down",
    "ee tab close cheyyi": "close tab", "Notepad open cheyyi": "open Notepad",
    "Left side lo unna first song pettu.": None, "nenu ninna cinema ki vellanu": None,
}


def rules_checks() -> None:
    wrong = {t: (telugu.by_rules(t), want) for t, want in RULES.items() if telugu.by_rules(t) != want}
    check(f"rules on this PC: {len(RULES) - len(wrong)}/{len(RULES)} of the live sentences right", not wrong, wrong)
    check("a Telugu verb makes it Telugu even after an English command word ('Volume tagginchu')",
          telugu.is_telugu("Volume tagginchu.", True))


def detect_checks() -> None:
    check("Telugu letters", telugu.is_telugu("సౌండ్ తగ్గించు", False))
    check("Telugu words in English letters", telugu.is_telugu("YouTube lo Mahesh Babu songs pettu", False))
    check("an English command never goes to the model", not telugu.is_telugu("open YouTube", True))
    check("English talk never goes to the model", not telugu.is_telugu("The weather is nice today", False))
    check("... but Telugu letters in a command line do", telugu.is_telugu("open యూట్యూబ్", True))


async def translate_checks() -> None:
    real_ask, real_ready = telugu._ask, telugu._ready

    async def ready() -> None:
        return None
    telugu._ready = ready
    answers = {"ee video ni aapandi ra": "pause the video", "nenu bagunnanu": "NONE"}

    async def fake(text: str) -> str:
        if text == "slow":
            await asyncio.sleep(telugu.TIMEOUT_S + 1)
        if text == "broken":
            raise RuntimeError("no network")
        return answers[text]
    telugu._ask = fake
    telugu.TIMEOUT_S, timeout = 0.2, telugu.TIMEOUT_S
    metrics = Metrics("test_telugu", log_dir=tempfile.gettempdir())
    logged: list = []
    metrics.subscribe(lambda t, e, f: logged.append((e, f)))
    answers["sound tagginchu"] = "MODEL WAS ASKED"
    check("translate: the rules answer first, without the model",
          await telugu.translate("sound tagginchu", metrics) == "decrease the volume")
    check("translate: the English command (model)", await telugu.translate("ee video ni aapandi ra", metrics)
          == "pause the video")
    check("translate: 'NONE' (not a command) -> nothing", await telugu.translate("nenu bagunnanu") is None)
    check("translate: no answer in time -> nothing", await telugu.translate("slow") is None)
    check("translate: an error -> nothing", await telugu.translate("broken", metrics) is None)
    metrics.close()
    check("each translation is logged (how, the time, and the error)",
          [(e, f.get("how")) for e, f in logged] == [("translated", "rules"), ("translated", "model"), ("translated", "model")]
          and "ms" in logged[0][1] and "error" in logged[2][1], logged)
    telugu.TIMEOUT_S = timeout

    # 3. in talk.py
    answers.update({"YouTube lo Mahesh Babu songs pettu": "play Mahesh Babu songs on YouTube",
                    "annam tinnava": "NONE", "avunu pampu": "yes, send it"})
    state = SharedState(metrics=Metrics("test_telugu", log_dir=tempfile.gettempdir()))
    heard, commands, out = LatestSlot(), LatestSlot(), []
    put = commands.put
    commands.put = lambda intent: (out.append(intent.text), put(intent))
    loop = asyncio.create_task(talk.run(heard, commands, state))

    async def say(text: str) -> list[str]:
        out.clear()
        heard.put(Intent(text, heard.seq + 1, True, now()))
        await asyncio.sleep(0.05)
        return list(out)

    check("talk: a Telugu command goes on in English",
          await say("YouTube lo Mahesh Babu songs pettu") == ["play Mahesh Babu songs on YouTube"])
    check("talk: Telugu talk is ignored", await say("annam tinnava") == [])
    out.clear()
    heard.put(Intent("Volume tagginchu", heard.seq + 1, False, now()))  # not finished yet
    await asyncio.sleep(0.05)
    check("talk: an unfinished 'Volume tagginchu' is not passed on as English", out == [], out)
    check("talk: the finished one is the English command", await say("Volume tagginchu.") == ["decrease the volume"])
    check("talk: an English command is not translated", await say("Open YouTube.") == ["Open YouTube."])
    approval.pending = approval.Request("email", "x", "send", "Should I send it?")
    asked: list[str] = []
    answers["avunu pampu"] = "yes, send it"
    real_hear, approval.hear = approval.hear, lambda text, said_at=None: (asked.append(text), True)[1]
    got = await say("avunu pampu")
    check("talk: while Jerry waits for 'yes, send it', Telugu is NOT translated (approvals stay English)",
          got == [] and asked == ["avunu pampu"], asked)
    approval.hear, approval.pending = real_hear, None
    loop.cancel()
    state.metrics.close()
    telugu._ask, telugu._ready = real_ask, real_ready


def plan_checks() -> None:
    check("'play Mahesh Babu songs on YouTube' -> search on YouTube, then the first video",
          task.split_steps("play Mahesh Babu songs on YouTube")[0]
          == ["search Mahesh Babu songs on YouTube", "play the first video"])
    check("'play the next video on YouTube' stays one step",
          task.split_steps("play the next video on YouTube")[0] == ["play the next video on YouTube"])


async def live_checks() -> None:
    import time
    await telugu._ready()
    times = []
    for text, want in LIVE.items():
        start = time.perf_counter()
        english = await telugu.translate(text)
        times.append((time.perf_counter() - start) * 1000)
        ok = english is None if want is None else bool(english) and all(w in english.lower() for w in want)
        check(f"live: {text!r} -> {english!r}", ok, f"{times[-1]:.0f} ms")
    times.sort()
    print(f"live model: median {times[len(times) // 2]:.0f} ms, max {times[-1]:.0f} ms")


def main() -> int:
    detect_checks()
    rules_checks()
    asyncio.run(translate_checks())
    plan_checks()
    if "--live" in sys.argv:
        asyncio.run(live_checks())
    print(f"{sum(results)}/{len(results)} passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
