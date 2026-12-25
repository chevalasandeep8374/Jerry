"""Test of Telugu commands (agent/core/telugu.py) with a fake model, no cloud:

    1. what counts as Telugu (Telugu letters, Telugu words in English letters), and what never
       goes to the model (an English command, English talk)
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
    answers = {"video aapu": "pause the video", "nenu bagunnanu": "NONE"}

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
    check("translate: the English command", await telugu.translate("video aapu", metrics) == "pause the video")
    check("translate: 'NONE' (not a command) -> nothing", await telugu.translate("nenu bagunnanu") is None)
    check("translate: no answer in time -> nothing", await telugu.translate("slow") is None)
    check("translate: an error -> nothing", await telugu.translate("broken", metrics) is None)
    metrics.close()
    check("each translation is logged (with the time, and the error)",
          [e for e, _ in logged] == ["translated", "translated"] and "ms" in logged[0][1]
          and "error" in logged[1][1], logged)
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
    check("talk: an English command is not translated", await say("Open YouTube.") == ["Open YouTube."])
    approval.pending = approval.Request("email", "x", "send", "Should I send it?")
    asked: list[str] = []
    answers["avunu pampu"] = "yes, send it"
    real_hear, approval.hear = approval.hear, lambda text: (asked.append(text), True)[1]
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
    asyncio.run(translate_checks())
    plan_checks()
    if "--live" in sys.argv:
        asyncio.run(live_checks())
    print(f"{sum(results)}/{len(results)} passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
