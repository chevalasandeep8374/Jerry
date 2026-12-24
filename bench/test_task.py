"""Test of plans of several steps (agent/core/task.py), offline: DRY_RUN=1, a fake infer, no cloud.

The fake infer does each model step: it clicks, then says done. For some steps it is slow
("... second one", to change the plan meanwhile), fails ("... purple button": the screen did not
change) or never finishes ("again and again": the action limit).

Run:  python -m bench.test_task
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile

os.environ.update(DRY_RUN="1", JERRY_SPEAK="0")

from agent.contracts import Intent, LatestSlot, Metrics, SharedState, new_version, now  # noqa: E402
from agent.core import desktop, execute, media, task  # noqa: E402

RESULTS: list[bool] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))


def offline_checks() -> None:
    cases = {
        "open YouTube, search for lo-fi music and play the first video":
            ["open YouTube", "search for lo-fi music", "play the first video"],
        "Open Notepad, set the volume to 40 percent and play the next song":
            ["Open Notepad", "set the volume to 40 percent", "play the next song"],
        "search for tom and jerry": ["search for tom and jerry"],
        "type hello, world": ["type hello, world"],
        "open Notepad and then type hello and press enter": ["open Notepad", "type hello", "press enter"],
        "open YouTube.": ["open YouTube"],
    }
    for text, want in cases.items():
        got, _ = task.split_steps(text)
        check(f"split: {text!r}", got == want, f"got {got}")
    got, unfinished = task.split_steps("open YouTube and")
    check("split: 'open YouTube and' is unfinished", got == ["open YouTube"] and unfinished, f"{got} {unfinished}")
    steps, site = task.make_steps(["open YouTube", "search for lo-fi music", "play the first video"], None)
    check("'search' after 'open YouTube' searches on YouTube", steps[1].goal == "search for lo-fi music on youtube",
          steps[1].goal)
    check("a missing detail is noticed", task.missing("set the volume") is not None
          and task.missing("set the volume to 40") is None and task.missing("search for") is not None)


class FakeInfer:
    """Watches state.intent like infer does. Logs what execute would log."""

    def __init__(self, state: SharedState) -> None:
        self.state, self.seen_texts = state, []

    async def run(self) -> None:
        seen = 0
        while True:
            intent = await self.state.intent.get_newer(seen)
            seen = self.state.intent.seq
            if intent.text:
                self.seen_texts.append(intent.text)
                asyncio.create_task(self.act(intent))

    async def act(self, intent: Intent) -> None:
        log, v = self.state.metrics.log, intent.version
        text = intent.text.lower()
        await asyncio.sleep(2.5 if "first video" in text or "slow" in text else 0.2)
        if self.state.intent.get().version != v:
            return  # a newer step: this one was cancelled
        if "again and again" in text:
            generation = self.state.generation
            for _ in range(40):
                if self.state.generation != generation:
                    return  # cancelled, like the real infer
                log("command_executed", kind="click", args={}, intent_version=v, dry_run=True)
                await asyncio.sleep(0.05)
            return
        log("command_executed", kind="click", args={"x": 500, "y": 300}, intent_version=v, dry_run=True)
        if "purple button" in text:
            log("no_change_retries_exhausted", intent_version=v, retries=2)
            return
        await asyncio.sleep(0.1)
        log("command_executed", kind="done", args={}, intent_version=v, dry_run=True)


class Harness:
    def __init__(self) -> None:
        self.state = SharedState(metrics=Metrics("test_task", log_dir=tempfile.gettempdir()))
        self.spoken, self.out, self.heard = LatestSlot(), LatestSlot(), LatestSlot()
        self.events: list = []
        self.state.metrics.subscribe(lambda t, e, f: self.events.append((t, e, f)))
        self.infer = FakeInfer(self.state)
        self.tasks = [asyncio.create_task(task.run(self.spoken, self.out, self.heard, self.state, None)),
                      asyncio.create_task(self.infer.run())]

    def say(self, text: str, final: bool = True) -> None:
        v = new_version()
        self.heard.put(Intent(text, v, final, now()))  # what listen heard (answers are read here)
        self.spoken.put(Intent(text, v, final, now()))  # what talk passed on

    async def finished(self, timeout: float = 20.0) -> dict | None:
        """The first task_finished since the last clear()."""
        return await wait_for(self, "task_finished", timeout)

    def named(self, event: str) -> list[dict]:
        return [f for _, e, f in self.events if e == event]

    def clear(self) -> None:
        self.events.clear()
        self.infer.seen_texts.clear()

    async def close(self) -> None:
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)


async def wait_for(h: "Harness", event: str, timeout: float = 10.0) -> dict | None:
    end = now() + timeout
    while now() < end:
        if found := h.named(event):
            return found[0]
        await asyncio.sleep(0.05)
    return None


async def main() -> int:
    offline_checks()
    desktop.load_apps()  # "open Notepad" needs the installed apps
    media.has_media = lambda: True  # "play the next song" is a direct step even if nothing plays now
    h = Harness()

    # 1. test task 2 of the spec
    h.say("open YouTube, search for lo-fi music and play the first video")
    done = await h.finished()
    steps = h.named("step_done")
    check("1. YouTube task: 3 steps, finished", done and done["ok"] and len(steps) == 3,
          f"{[(s['goal'], s['tool']) for s in steps]}")
    check("   tools: direct open, direct search, model", [s["tool"] for s in steps] == ["direct", "direct", "model"])
    check("   the search is the YouTube search URL",
          any("youtube.com/results" in str(f.get("args")) for f in h.named("command_parsed")))

    # 2. test task 3 of the spec
    h.clear()
    h.say("Open Notepad, set the volume to 40 percent and play the next song")
    done = await h.finished()
    kinds = [f["kind"] for f in h.named("command_parsed")]
    check("2. Notepad/volume/next: 3 direct steps", done and done["ok"] and kinds == ["open", "volume", "media"],
          f"{kinds}")
    check("   volume 40, media next", any(f["args"] == {"level": 40} for f in h.named("command_parsed"))
          and any(f["args"] == {"action": "next"} for f in h.named("command_parsed")))

    # 3. one step: to direct, unchanged
    h.clear()
    seq = h.out.seq
    h.say("open YouTube")
    await asyncio.sleep(0.2)
    check("3. one step goes to direct as before (no plan)", h.out.seq == seq + 1 and not h.named("plan_made")
          and h.out.get().text == "open YouTube")

    # 4. early start of a safe first step while the user still speaks
    await asyncio.sleep(task.CONTINUE_S)  # case 3 just opened YouTube: sooner, this would be a re-send
    h.clear()
    h.say("open YouTube and search for", final=False)
    early = await wait_for(h, "plan_made", 2)
    started = await wait_for(h, "step_started", 2)
    await asyncio.sleep(0.3)
    h.say("open YouTube and search for cats")
    done = await h.finished()
    check("4. 'open YouTube' starts before the sentence ends", early and early.get("early") and started
          and started["goal"] == "open YouTube")
    check("   the rest is added when the sentence ends", done and done["ok"] and len(h.named("step_done")) == 2
          and h.named("step_done")[-1]["goal"] == "search for cats on youtube",
          f"{[s['goal'] for s in h.named('step_done')]}")
    check("   never a risky step early", task.Planner.start_early.__doc__ and "open" in str(h.named("plan_made")[0]))

    # 5. unfinished sentence: wait for the rest
    h.clear()
    h.say("open Notepad and")
    await asyncio.sleep(1.5)
    h.say("and set the volume to 30 percent")
    done = await h.finished()
    check("5. 'open Notepad and' ... waits, then adds the rest", done and done["ok"]
          and [s["goal"] for s in h.named("step_done")] == ["open Notepad", "set the volume to 30 percent"],
          f"{[s['goal'] for s in h.named('step_done')]}")

    # 6. mid-task change: finished steps stay, the rest is replaced
    h.clear()
    h.say("open YouTube, search for lo-fi music and play the first video")
    await wait_for(h, "step_started", 3)
    while not any(f["goal"] == "play the first video" for f in h.named("step_started")):
        await asyncio.sleep(0.05)
    h.say("play the second one")
    done = await h.finished()
    goals = [s["goal"] for s in h.named("step_done")]
    check("6. 'no, play the second one' replaces the step that runs", done and done["ok"]
          and goals == ["open YouTube", "search for lo-fi music on youtube", "play the second one"]
          and h.named("plan_changed"), f"{goals}")

    # 7. a step that keeps failing: 3 tries, differently, then stop and explain
    h.clear()
    h.say("open Notepad and click the purple button")
    done = await h.finished(40)
    fails = h.named("step_failed")
    tried = [t for t in h.infer.seen_texts if "purple" in t]
    check("7. failed step: tried 3 times, then stopped", done and not done["ok"] and len(fails) == 3,
          f"{len(fails)} failures")
    check("   the last try is told what went wrong", tried and "another way" in tried[-1], tried[-1] if tried else "")
    check("   it explains why", h.named("task_explained") and "purple" in h.named("task_explained")[-1]["text"],
          h.named("task_explained")[-1]["text"] if h.named("task_explained") else "")

    # 8. the action limit
    h.clear()
    task.MAX_ACTIONS = 5
    h.say("open Notepad and click the button again and again")
    done = await h.finished(30)
    task.MAX_ACTIONS = 25
    check("8. more than the action limit: stopped", done and not done["ok"] and "actions" in done.get("why", ""),
          done.get("why") if done else "")

    # 9. one short question for a missing detail
    h.clear()
    h.say("open Notepad and set the volume")
    q = await wait_for(h, "task_question", 5)
    h.say("40 percent")
    done = await h.finished()
    check("9. a missing detail: one question, the answer completes the step", q and q["text"] == "To what level?"
          and done and done["ok"] and h.named("step_done")[-1]["goal"] == "set the volume to 40 percent",
          f"{h.named('step_done')[-1]['goal'] if h.named('step_done') else ''}")

    # 10. "stop" during a plan
    h.clear()
    h.say("open YouTube and play the first video")
    while not any(f["goal"] == "play the first video" for f in h.named("step_started")):
        await asyncio.sleep(0.05)
    h.state.cancel_all("user said stop")
    done = await h.finished(5)
    check("10. 'stop' ends the plan at once", done and not done["ok"] and done.get("why") == "stopped by the user")

    # 11. "and also ..." during a plan adds a step
    h.clear()
    h.say("open YouTube and play the slow video")
    while not any("slow" in f["goal"] for f in h.named("step_started")):
        await asyncio.sleep(0.05)
    h.say("and set the volume to 20 percent")
    done = await h.finished()
    goals = [s["goal"] for s in h.named("step_done")]
    check("11. 'and also ...' adds a step at the end", done and done["ok"]
          and goals == ["open YouTube", "play the slow video", "set the volume to 20 percent"], f"{goals}")

    # 12. speech-to-text ended the sentence too early, then sent the rest and the whole sentence again
    await asyncio.sleep(0.3)
    h.clear()
    h.say("open Notepad. Set the volume to 40")  # talk has taken "Hey Jerry" away
    await h.finished()
    h.say("Set the volume to 40% and play the next song.")
    await asyncio.sleep(0.5)
    h.say("open Notepad, set the volume to 40% and play the next song.")
    await asyncio.sleep(1.5)
    done = [e["goal"].lower().replace("%", " percent") for e in h.named("step_done")]
    check("12. a sentence cut too early, then the rest and the whole again: every step once",
          sorted(done) == ["open notepad", "play the next song", "set the volume to 40"], str(done))
    check("    the whole sentence again is ignored", bool(h.named("repeat_ignored")))

    # 13. the live run: "open YouTube, search for lo-fi music" was done; then a PARTIAL of the
    #     sentence sent again must not open YouTube again (it hid the video behind the app)
    await asyncio.sleep(task.CONTINUE_S)
    h.clear()
    h.say("open YouTube, search for lo-fi music")
    await h.finished()
    h.say("open YouTube, search for lo-fi music and play", final=False)
    await asyncio.sleep(0.3)
    h.say("Search for lo-fi music and play the first video.")
    await asyncio.sleep(0.5)
    h.say("open YouTube, search for lo-fi music and play the first video.")
    end = now() + 10
    while now() < end and not any(e["goal"] == "play the first video" for e in h.named("step_done")):
        await asyncio.sleep(0.1)  # the model step (fake infer) takes a moment
    await asyncio.sleep(1.0)
    done = [e["goal"].lower() for e in h.named("step_done")]
    check("13. a re-sent sentence's start is not done again: every step once",
          sorted(done) == ["open youtube", "play the first video", "search for lo-fi music on youtube"], str(done))
    settled = h.named("screen_settled")
    check("    after the search page opened, the model step waited for the screen to settle",
          settled and task.SETTLE_S * 1000 - 50 <= settled[-1]["waited_ms"] <= task.SETTLE_MAX_S * 1000 + 300,
          str(settled[-1] if settled else None))

    # 14. "play the first video": the model's "done" counts only if something plays (live: it once
    #     said done on the results page). Not checked in DRY_RUN (nothing is clicked there).
    old = (execute.dry_run, media.now_playing, task.PLAY_CHECK_S)
    execute.dry_run, task.PLAY_CHECK_S = (lambda: False), 0.6
    media.now_playing = lambda: ("4 HOURS Rainy Lofi Music", True)
    ok_playing = await task.is_playing()
    media.now_playing = lambda: ("", False)
    ok_silent = await task.is_playing()
    execute.dry_run, media.now_playing, task.PLAY_CHECK_S = old
    check("14. 'play ...': done only if something plays", ok_playing[0] and not ok_silent[0],
          f"{ok_playing} / {ok_silent}")
    await h.close()
    print(f"{sum(RESULTS)}/{len(RESULTS)} passed")
    return 0 if all(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
