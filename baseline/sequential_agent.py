"""The TRADITIONAL computer-use agent, used as the benchmark baseline.

    repeat:
        take a full screenshot
        send it + the instruction to the model and WAIT for the complete answer
        execute all returned commands
    until the model says "done"

SAME MODEL as the concurrent agent: it calls the same ModelClient.stream()
(LIVE_MODEL over the Live API, same prompt, same tools, same pre-connected
session), but collects the WHOLE streamed turn before executing anything.
(--decide-once uses a plain request/response call instead. The Live model
can't answer those, so model.py falls back to gemini-3.1-flash-lite: a
different model, so the benchmark doesn't use it.)
What differs from the concurrent agent is only the architecture: no acting
on the first command, no change detection, no stale checks, no interrupts,
nothing runs in parallel.

It takes the instruction as typed text (like the concurrent agent's --text
mode) and logs the same events, so the two can be compared fairly.

Usage:
    python -m baseline.sequential_agent --text "click the Save button"
    DRY_RUN=1 python -m baseline.sequential_agent --mock --text "click Save"
"""
from __future__ import annotations

import argparse
import asyncio
import importlib.util
import io
import os
import sys

from dotenv import load_dotenv
from PIL import Image

from agent.contracts import Frame, Intent, Metrics, now
from agent.core import execute, observe
from agent.main import make_client as make_mock_client
from agent.main import start_kill_switch


def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Sequential baseline agent")
    p.add_argument("--text", required=True, help="the instruction")
    p.add_argument("--change-to", help="new instruction given halfway")
    p.add_argument("--change-after", type=float, default=0.4)
    p.add_argument("--mock", action="store_true", help="fake model, no API calls")
    p.add_argument("--run", help="log name: bench/logs/<run>.jsonl")
    p.add_argument("--max-steps", type=int, default=8, help="max screenshot->model rounds")
    p.add_argument("--settle", type=float, default=0.1,
                   help="seconds to wait after acting before the next screenshot")
    p.add_argument("--timeout", type=float, default=None)
    p.add_argument("--decide-once", action="store_true",
                   help="plain request/response call instead of the Live stream")
    return p.parse_args(argv)


class OnlyEvents:
    """Passes only some of the client's own log events through to our log.

    This file logs the timing events itself, so the client must not log them a
    second time. Token counts ("model_usage") only the client knows, so those go through.
    """

    def __init__(self, metrics: Metrics, events: set[str]) -> None:
        self.metrics, self.events = metrics, events

    def log(self, event: str, **fields) -> None:
        if event in self.events:
            self.metrics.log(event, **fields)

    def log_at(self, t: float, event: str, **fields) -> None:
        if event in self.events:
            self.metrics.log_at(t, event, **fields)


def make_client(mock: bool):
    """Same client class and SAME MODEL as the concurrent agent.

    It logs only model_usage (see OnlyEvents): this file logs the timing events itself.
    """
    if mock:
        return make_mock_client(True)
    if importlib.util.find_spec("agent.brain.model") is None:
        sys.exit("agent/brain/model.py does not exist yet: use --mock")
    from agent.brain.model import ModelClient
    return ModelClient(baseline_model=os.getenv("LIVE_MODEL"))  # not a different model


async def ask_model(client, frame, instruction: dict, metrics: Metrics,
                    collect_stream: bool, history: list[str]) -> list:
    """Send screenshot + instruction and wait for the COMPLETE answer."""
    version = instruction["version"]
    text = instruction["text"]
    if history and not collect_stream:
        # decide_once is stateless: tell the model what it already did.
        # (The Live session remembers earlier turns by itself, as for the agent.)
        text += ("\nActions already done: " + "; ".join(history) +
                 ".\nIf the task is now complete on this screen, just call done().")
    metrics.log("model_request_sent", frame_id=frame.id, intent_version=version)
    if not collect_stream:
        commands = await client.decide_once(frame, text, intent_version=version)
        metrics.log("model_first_token", intent_version=version)  # whole answer at once
        for cmd in commands:
            metrics.log("command_parsed", kind=cmd.kind, args=cmd.args)
    else:
        intent = Intent(text=text, version=version, final=True, ts=now())
        commands = []
        async for cmd in client.stream(frame, intent):
            if not commands:
                metrics.log("model_first_token", intent_version=version)
            metrics.log("command_parsed", kind=cmd.kind, args=cmd.args)
            commands.append(cmd)  # collected only: nothing runs before the turn is over
    metrics.log("model_turn_complete", intent_version=version, commands=len(commands))
    return commands


async def warm_up(client, collect_stream: bool) -> None:
    """Open the connection before the clock starts, like the agent pre-connects.

    Without this the first request also pays ~1 s of connection setup.
    """
    if collect_stream:
        if hasattr(client, "connect"):
            await client.connect()
        return
    buf = io.BytesIO()
    Image.new("RGB", (16, 9), "white").save(buf, "JPEG")  # tiny blank image, cheap
    tiny = Frame(id=0, ts=now(), jpeg=buf.getvalue(), width=16, height=9,
                 screen_w=16, screen_h=9, changed_ratio=1.0)
    await client.decide_once(tiny, "This is a connection test. Just call done().")


async def agent_loop(args, metrics: Metrics, client, instruction: dict) -> str:
    """The sequential loop. Returns why it stopped."""
    history: list[str] = []  # e.g. "click(76, 341)", sent from step 2 on
    for step in range(1, args.max_steps + 1):
        # 1. Full screenshot, every time.
        frame = observe.capture_frame(step)
        metrics.log("frame_captured", frame_id=frame.id, changed_ratio=1.0,
                    bytes=len(frame.jpeg), capture_ms=round((now() - frame.ts) * 1000, 1))

        # 2. Ask the model and wait for the WHOLE answer.
        commands = await ask_model(client, frame, instruction, metrics,
                                   not args.decide_once, history)

        # 3. Execute everything it said, in order.
        for cmd in commands:
            if execute.outside_work_area(cmd, frame.screen_w, frame.screen_h):  # same safety rule
                metrics.log("command_blocked", reason="outside_work_area", kind=cmd.kind,
                            args=cmd.args, frame_id=frame.id, intent_version=cmd.intent_version)
                continue
            execute.perform(cmd, frame.screen_w, frame.screen_h)
            metrics.log("command_executed", kind=cmd.kind, args=cmd.args, frame_id=frame.id,
                        intent_version=cmd.intent_version,
                        latency_ms=round((now() - cmd.created_ts) * 1000, 1),
                        dry_run=execute.dry_run())
            history.append(f"{cmd.kind}({', '.join(str(v) for v in cmd.args.values())})")
        if not commands or any(c.kind == "done" for c in commands):
            return "done"
        await asyncio.sleep(args.settle)
    return "max_steps"


async def change_instruction_later(args, metrics: Metrics, instruction: dict) -> None:
    """The user changes their mind. The loop only notices at its next round."""
    await asyncio.sleep(args.change_after)
    instruction.update(text=args.change_to, version=2)
    metrics.log("intent_changed", text=args.change_to, version=2)
    metrics.log("speech_end", source="text", text=args.change_to, intent_version=2)


async def main(args: argparse.Namespace) -> None:
    metrics = Metrics(args.run)
    client = make_client(args.mock)
    if hasattr(client, "metrics"):
        client.metrics = OnlyEvents(metrics, {"model_usage"})
    metrics.log("agent_started", mode="baseline", mock=args.mock,
                call="decide_once" if args.decide_once else "stream_collected",
                dry_run=execute.dry_run(), text=args.text)
    print(f"logging to {metrics.path}  (Esc = stop)", file=sys.stderr)
    observe.screen_size()  # open the grab handle before the clock starts
    await warm_up(client, collect_stream=not args.decide_once)
    esc_pressed = start_kill_switch(asyncio.get_running_loop())

    instruction = {"text": args.text, "version": 1}
    metrics.log("speech_end", source="text", text=args.text, intent_version=1)
    tasks = [asyncio.ensure_future(agent_loop(args, metrics, client, instruction)),
             asyncio.ensure_future(esc_pressed.wait())]
    if args.change_to:
        tasks.append(asyncio.ensure_future(change_instruction_later(args, metrics, instruction)))

    await asyncio.wait(tasks[:2], timeout=args.timeout, return_when=asyncio.FIRST_COMPLETED)
    loop_task = tasks[0]
    if esc_pressed.is_set():
        reason = "esc"
    elif loop_task.done():
        reason = loop_task.result()  # also re-raises a crash
    else:
        reason = "timeout"
    for task in tasks:
        task.cancel()
    if hasattr(client, "close"):
        await client.close()
    metrics.log("agent_stopped", reason=reason)
    metrics.close()


if __name__ == "__main__":
    load_dotenv()
    try:
        asyncio.run(main(parse_args()))
    except KeyboardInterrupt:
        pass
