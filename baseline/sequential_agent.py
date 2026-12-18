"""The TRADITIONAL computer-use agent, used as the benchmark baseline.

    repeat:
        take a full screenshot
        send it to the model and WAIT for the complete answer
        execute all returned commands
    until the model says "done"

No streaming, no change detection, no stale checks, nothing runs in parallel.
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
import sys

from dotenv import load_dotenv

from agent.contracts import Metrics, now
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
    return p.parse_args(argv)


def make_client(mock: bool):
    if mock:
        return make_mock_client(True)
    if importlib.util.find_spec("agent.brain.model") is None:
        sys.exit("agent/brain/model.py does not exist yet: use --mock")
    from agent.brain.model import ModelClient
    return ModelClient()


async def agent_loop(args, metrics: Metrics, client, instruction: dict) -> str:
    """The sequential loop. Returns why it stopped."""
    for step in range(1, args.max_steps + 1):
        # 1. Full screenshot, every time.
        frame = observe.capture_frame(step)
        metrics.log("frame_captured", frame_id=frame.id, changed_ratio=1.0,
                    bytes=len(frame.jpeg), capture_ms=round((now() - frame.ts) * 1000, 1))

        # 2. Ask the model and wait for the WHOLE answer.
        version = instruction["version"]
        metrics.log("model_request_sent", frame_id=frame.id, intent_version=version)
        commands = await client.decide_once(frame, instruction["text"])
        metrics.log("model_first_token", intent_version=version)  # whole answer at once
        for cmd in commands:
            metrics.log("command_parsed", kind=cmd.kind, args=cmd.args)

        # 3. Execute everything it said, in order.
        for cmd in commands:
            execute.perform(cmd, frame.screen_w, frame.screen_h)
            metrics.log("command_executed", kind=cmd.kind, args=cmd.args, frame_id=frame.id,
                        intent_version=version,
                        latency_ms=round((now() - cmd.created_ts) * 1000, 1),
                        dry_run=execute.dry_run())
        if not commands or any(c.kind == "done" for c in commands):
            return "done"
        await asyncio.sleep(args.settle)
    return "max_steps"


async def change_instruction_later(args, metrics: Metrics, instruction: dict) -> None:
    """The user changes their mind. The loop only notices at its next round."""
    await asyncio.sleep(args.change_after)
    instruction.update(text=args.change_to, version=2)
    metrics.log("intent_changed", text=args.change_to, version=2)
    metrics.log("speech_end", text=args.change_to, version=2)


async def main(args: argparse.Namespace) -> None:
    metrics = Metrics(args.run)
    client = make_client(args.mock)
    metrics.log("agent_started", mode="baseline", mock=args.mock,
                dry_run=execute.dry_run(), text=args.text)
    print(f"logging to {metrics.path}  (Esc = stop)", file=sys.stderr)
    observe.screen_size()  # open the grab handle before the clock starts
    esc_pressed = start_kill_switch(asyncio.get_running_loop())

    instruction = {"text": args.text, "version": 1}
    metrics.log("speech_end", text=args.text, version=1)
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
    metrics.log("agent_stopped", reason=reason)
    metrics.close()


if __name__ == "__main__":
    load_dotenv()
    try:
        asyncio.run(main(parse_args()))
    except KeyboardInterrupt:
        pass
