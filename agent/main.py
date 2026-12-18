"""Start the concurrent agent: 4 loops share one SharedState.

    observe  -> state.latest_frame  (newest changed screen)
    listen   -> state.intent        (what the user wants)
    infer    -> state.actions       (commands, streamed as the model answers)
    execute  <- state.actions       (checks every command is still valid, then acts)

Usage:
    python -m agent.main                       # voice, real model
    python -m agent.main --mock                # voice, fake model (no API calls)
    python -m agent.main --text "click Save"   # typed instruction (used by the benchmark)
    DRY_RUN=1 python -m agent.main --mock --text "click Save"   # never touches the mouse
Press Esc at any time to stop everything.
"""
from __future__ import annotations

import argparse
import asyncio
import importlib.util
import inspect
import os
import sys

from dotenv import load_dotenv

from agent.contracts import Intent, Metrics, SharedState, now
from agent.core import execute, observe


def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Low-latency computer-use agent")
    p.add_argument("--mock", action="store_true", help="use MockModelClient (no API calls)")
    p.add_argument("--text", help="typed instruction instead of the microphone")
    p.add_argument("--change-to", help="with --text: new instruction given halfway")
    p.add_argument("--change-after", type=float, default=0.4,
                   help="seconds after --text before --change-to is given")
    p.add_argument("--warmup", type=float, default=1.0,
                   help="with --text: seconds of watching the screen before the instruction")
    p.add_argument("--run", help="log name: bench/logs/<run>.jsonl")
    p.add_argument("--exit-on-done", action="store_true", help="stop after a 'done' command")
    p.add_argument("--timeout", type=float, default=None, help="stop after this many seconds")
    return p.parse_args(argv)


async def typed_listen(state: SharedState, text: str, change_to: str | None,
                       change_after: float, warmup: float) -> None:
    """Stand-in for listen.run: gives a typed instruction as if it was spoken."""
    await asyncio.sleep(warmup)  # the agent is already watching when the user speaks
    state.metrics.log("speech_end", text=text, version=1)
    state.intent.put(Intent(text=text, version=1, final=True, ts=now()))
    if change_to:
        await asyncio.sleep(change_after)
        state.cancel_all("intent changed")  # stop work for the old instruction
        state.metrics.log("intent_changed", text=change_to, version=2)
        state.metrics.log("speech_end", text=change_to, version=2)
        state.intent.put(Intent(text=change_to, version=2, final=True, ts=now()))
    await asyncio.Future()  # stay alive like a real listen loop


def make_client(mock: bool):
    """The model client to hand to infer (None = let infer pick its own)."""
    if not mock:
        return None
    if importlib.util.find_spec("agent.brain.mock_model"):
        from agent.brain.mock_model import MockModelClient
        return MockModelClient()
    from baseline.temp_mock import TempMockClient  # until agent/brain exists
    return TempMockClient()


def brain_ready(name: str) -> bool:
    return importlib.util.find_spec(f"agent.brain.{name}") is not None


def build_loops(state: SharedState, args: argparse.Namespace) -> list:
    """The 4 concurrent loops."""
    if args.mock:
        os.environ["MOCK_MODEL"] = "1"  # tells agent/brain to use MockModelClient
    client = make_client(args.mock)

    if args.text:
        listen_loop = typed_listen(state, args.text, args.change_to, args.change_after,
                                   args.warmup)
    elif brain_ready("listen"):
        from agent.brain import listen
        listen_loop = listen.run(state)
    else:
        sys.exit("agent/brain/listen.py does not exist yet: use --text")

    if brain_ready("infer"):
        from agent.brain import infer
        # Pass the client if infer.run accepts one; otherwise MOCK_MODEL=1 does the job.
        takes_client = "client" in inspect.signature(infer.run).parameters
        infer_loop = infer.run(state, client=client) if takes_client and client else infer.run(state)
    elif args.mock:
        print("agent/brain/infer.py missing: using baseline/temp_mock.py", file=sys.stderr)
        from baseline.temp_mock import temp_infer_run
        infer_loop = temp_infer_run(state, client)
    else:
        sys.exit("agent/brain/infer.py does not exist yet: use --mock")

    return [observe.run(state), listen_loop, infer_loop, execute.run(state)]


def start_kill_switch(loop: asyncio.AbstractEventLoop) -> asyncio.Event:
    """Esc (pressed anywhere) sets the returned event. pynput listens in its own thread.

    Note: if the agent itself presses Esc, it also stops. That is the safe side.
    """
    from pynput import keyboard

    esc_pressed = asyncio.Event()

    def on_press(key) -> None:
        if key == keyboard.Key.esc:
            loop.call_soon_threadsafe(esc_pressed.set)

    listener = keyboard.Listener(on_press=on_press)
    listener.daemon = True
    listener.start()
    return esc_pressed


async def main(args: argparse.Namespace) -> None:
    state = SharedState(metrics=Metrics(args.run))
    state.metrics.log("agent_started", mode="concurrent", mock=args.mock,
                      dry_run=execute.dry_run(), text=args.text)
    print(f"logging to {state.metrics.path}  (Esc = stop)", file=sys.stderr)

    agent = asyncio.gather(*build_loops(state, args))
    esc_pressed = start_kill_switch(asyncio.get_running_loop())

    # Stop on whichever comes first: a loop crashes, Esc, "done", or the timeout.
    stoppers = [asyncio.ensure_future(esc_pressed.wait())]
    if args.exit_on_done:
        stoppers.append(asyncio.ensure_future(execute.task_done.wait()))
    await asyncio.wait([agent, *stoppers], timeout=args.timeout,
                       return_when=asyncio.FIRST_COMPLETED)

    if esc_pressed.is_set():
        state.cancel_all("esc pressed")
        reason = "esc"
    elif args.exit_on_done and execute.task_done.is_set():
        reason = "done"
    elif agent.done():
        reason = "crash"
    else:
        reason = "timeout"
    state.metrics.log("agent_stopped", reason=reason)
    state.metrics.close()

    for task in stoppers:
        task.cancel()
    if reason == "crash":
        agent.result()  # re-raise the error so it is visible
    agent.cancel()
    try:
        await agent  # let every loop finish cancelling
    except asyncio.CancelledError:
        pass


if __name__ == "__main__":
    load_dotenv()  # values already in the environment (e.g. DRY_RUN=1) win
    try:
        asyncio.run(main(parse_args()))
    except KeyboardInterrupt:
        pass
