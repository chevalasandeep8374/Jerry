"""Test of Jerry's short task memory (agent/core/memory.py), offline: DRY_RUN=1, no cloud.

- the summary has the request, the steps done and to do, what "it" means, the last actions
- "open it" / "switch to it" / "close it" use the last thing named
- "forget that" clears it (and is not passed on as a command); 10 minutes idle clears it
- infer sends the summary with the instruction (the model sees it as "Context: ...")
- after many tasks the summary is still short: the prompt does not grow

Run:  python -m bench.test_memory
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile

os.environ.update(DRY_RUN="1", JERRY_SPEAK="0")

from agent.contracts import Command, Frame, Intent, LatestSlot, Metrics, SharedState, now  # noqa: E402
from agent.core import desktop, direct, memory, talk  # noqa: E402

RESULTS: list[bool] = []
APPS = {"YouTube": "web", "Notepad": "n", "Google Chrome": "c", "Calculator": "calc"}
BROWSER = desktop.Window(1, "lofi music - YouTube - Google Chrome", "chrome")
NOTEPAD = desktop.Window(2, "Untitled - Notepad", "notepad")


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))


def new_metrics() -> Metrics:
    return Metrics(run="test_memory", log_dir=tempfile.gettempdir())


def executed(metrics: Metrics, kind: str, **args) -> None:
    metrics.log("command_executed", kind=kind, args=args, intent_version=1, dry_run=True)


def summary_checks() -> None:
    metrics = new_metrics()
    memory.watch(metrics)
    check("empty memory: nothing is sent to the model", memory.summary("click save") == "")

    request = "open YouTube, search for lo-fi music and play the first video"
    steps = ["open YouTube", "search for lo-fi music on youtube", "play the first video"]
    metrics.log("plan_made", request=request, steps=steps, done=[])
    executed(metrics, "open", name="YouTube", target="https://youtube.com")
    metrics.log("step_done", goal="open YouTube")
    executed(metrics, "open", name="youtube search: lo-fi music", target="https://youtube.com/results?q=lo-fi")
    metrics.log("step_done", goal="search for lo-fi music on youtube")
    text = memory.summary("play the first video")
    print("     summary:", text)
    check("the summary has the request", "lo-fi music and play the first video" in text)
    check("... the steps done", "Steps done: open YouTube; search for lo-fi music on youtube." in text)
    check("... not the step the model is doing now as 'still to do'", "Still to do" not in text)
    check("... what 'it' means and the last search", "'it' / 'that' = youtube" in text and "last search = lo-fi music" in text)
    check("... the last actions", "Last actions: opened YouTube; searched lo-fi music on youtube." in text)

    metrics.log("request_heard", text="set the volume to 40 percent")
    executed(metrics, "volume", level=40)
    text = memory.summary("mute it")
    check("a new one-step sentence replaces the old request and plan",
          "40 percent" in text and "first video" not in text and "Steps done" not in text, text)

    for i in range(60):  # a long session: many tasks, many actions
        metrics.log("plan_made", request=f"task {i}: " + "open Notepad and type a long line " * 10,
                    steps=[f"step {i}.{j} " + "with many words " * 4 for j in range(12)], done=[])
        for j in range(12):
            executed(metrics, "type_text", text="hello world " * 30)
            metrics.log("step_done", goal=f"step {i}.{j} " + "with many words " * 4)
    long = memory.summary("next")
    check("after 60 tasks and 720 actions the summary is still short", len(long) <= memory.MAX_SUMMARY, f"{len(long)} chars")

    memory.remember("person", "Ravi")
    check("'send that to him': him = the last person", memory.fill_in("send the report to him") == "send the report to Ravi")


def it_checks() -> None:
    metrics = new_metrics()
    memory.watch(metrics)
    desktop.load_apps = lambda: desktop.apps.update(APPS)
    desktop.load_apps()
    desktop.list_windows = lambda: [BROWSER, NOTEPAD]
    desktop.foreground = lambda: BROWSER.hwnd

    check("'open it' with nothing remembered: left to the model", direct.resolve("open it") is None)
    executed(metrics, "open", name="Notepad", target="n")
    executed(metrics, "close", what="window", title="Untitled - Notepad", hwnd=2)
    check("close keeps 'it' = notepad", memory.facts.get("thing") == "notepad", memory.facts.get("thing", ""))
    got = direct.resolve("open it again")
    check("'open it again' opens Notepad again", got and got[0] == "open" and got[1]["name"] == "Notepad", str(got))
    check("'switch to it' -> 'switch to notepad'", memory.fill_in("switch to it") == "switch to notepad")
    got = direct.resolve("close it")
    check("'close it' closes Notepad, not the browser in front", got and got[1].get("hwnd") == NOTEPAD.hwnd, str(got))
    check("'close this tab' is not changed by the memory", direct.resolve("close this tab")[1].get("hwnd") == BROWSER.hwnd)
    check("'pause it' is not changed by the memory", memory.fill_in("pause it") == "pause it")

    executed(metrics, "minimize", title="Calculator", hwnd=9)
    check("minimizing another window makes it 'it'", memory.facts.get("thing") == "calculator")


async def forget_and_idle_checks() -> None:
    metrics = new_metrics()
    memory.watch(metrics)
    cleared: list[str] = []
    metrics.subscribe(lambda t, e, f: cleared.append(f["reason"]) if e == "memory_cleared" else None)
    state = SharedState(metrics=metrics)
    heard, commands = LatestSlot(), LatestSlot()
    loop = asyncio.create_task(talk.run(heard, commands, state))
    await asyncio.sleep(0)

    metrics.log("request_heard", text="open notepad")
    executed(metrics, "open", name="Notepad", target="n")
    heard.put(Intent("Hey Jerry, forget that.", 1, True, now()))
    await asyncio.sleep(0.1)
    check("'forget that' clears the memory", memory.summary("x") == "" and cleared == ["user said forget"], str(cleared))
    check("'forget that' is not passed on as a command", commands.get() is None)

    executed(metrics, "open", name="Notepad", target="n")
    heard.put(Intent("open calculator", 2, True, now()))
    await asyncio.sleep(0.1)
    check("other sentences still go on", commands.get() is not None and commands.get().text == "open calculator")
    loop.cancel()

    memory.IDLE_S = 0.3
    await asyncio.sleep(0.4)
    check("10 minutes without a command (here 0.3 s) clears it", memory.summary("x") == "" and cleared[-1] == "idle", str(cleared))
    memory.IDLE_S = 600


class NotingClient:
    """A model that writes down what it was sent and says done."""

    def __init__(self) -> None:
        self.notes: list[str | None] = []

    async def stream(self, frame: Frame, intent: Intent, *, context_note: str | None = None):
        self.notes.append(context_note)
        await asyncio.sleep(0.05)
        yield Command("done", {}, frame.id, intent.version, now())


async def infer_checks() -> None:
    from agent.brain import infer
    metrics = new_metrics()
    memory.watch(metrics)
    state = SharedState(metrics=metrics)
    client = NotingClient()
    loop = asyncio.create_task(infer.run(state, client, verify_done=False, frame_prefill=False))
    state.latest_frame.put(Frame(1, now(), b"\xff\xd8\xff\xd9", 640, 360, 1920, 1080, 1.0))

    state.intent.put(Intent("click save", 1, True, now()))
    state.state_changed.set()
    await asyncio.sleep(0.5)
    metrics.log("request_heard", text="open notepad")
    executed(metrics, "open", name="Notepad", target="n")
    state.intent.put(Intent("type hello in it", 2, True, now()))
    state.state_changed.set()
    await asyncio.sleep(0.5)
    loop.cancel()
    await asyncio.gather(loop, return_exceptions=True)
    print("     notes:", client.notes)
    check("nothing remembered: no memory in the prompt", len(client.notes) >= 1 and not client.notes[0])
    check("the model gets the memory with the next instruction",
          len(client.notes) >= 2 and "'it' / 'that' = notepad" in (client.notes[-1] or ""))


def main() -> None:
    summary_checks()
    it_checks()
    asyncio.run(forget_and_idle_checks())
    asyncio.run(infer_checks())
    print(f"\n{sum(RESULTS)}/{len(RESULTS)} passed")
    sys.exit(0 if all(RESULTS) else 1)


if __name__ == "__main__":
    main()
