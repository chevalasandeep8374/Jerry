"""Start the concurrent agent: 4 loops share one SharedState.

    (Between listen and infer, two small steps: agent/core/talk.py lets only sentences
    that start like a command through, so no wake word is needed (ACTIVATION=talk, the
    default; wake|ptt|always also work). ACTIVATION=jerry (the Jerry app): a local "Hey Jerry"
    wakes it, and listen and infer only run while it is awake (agent/core/assistant.py). Then agent/core/direct.py handles "open YouTube", "close this
    tab", "search ..." and "scroll down" without the model. DIRECT=0 turns it off.)

    (talk -> agent/core/task.py: a sentence with several steps becomes a plan, run step by step.)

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
import dataclasses
import importlib.util
import inspect
import os
import sys

from dotenv import load_dotenv

from agent.contracts import Intent, LatestSlot, Metrics, SharedState, now
from agent.core import approval, direct, execute, guard, memory, observe, talk, task, telugu


def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Low-latency computer-use agent")
    p.add_argument("--mock", action="store_true", help="use MockModelClient (no API calls)")
    p.add_argument("--text", help="typed instruction instead of the microphone")
    p.add_argument("--change-to", help="with --text: new instruction given halfway")
    p.add_argument("--change-after", type=float, default=0.4,
                   help="seconds after --text before --change-to is given")
    p.add_argument("--warmup", type=float, default=3.0,
                   help="with --text: seconds before the instruction (lets the model "
                        "session connect, like a voice user who speaks after startup)")
    p.add_argument("--run", help="log name: bench/logs/<run>.jsonl")
    p.add_argument("--exit-on-done", action="store_true", help="stop after a 'done' command")
    p.add_argument("--timeout", type=float, default=None, help="stop after this many seconds")
    p.add_argument("--remote", action="store_true",
                   help="take the screen and the mic from a browser over WebRTC (agent/remote)")
    p.add_argument("--remote-port", type=int, default=8770, help="port of the --remote page")
    return p.parse_args(argv)


async def typed_listen(state: SharedState, text: str, change_to: str | None,
                       change_after: float, warmup: float) -> None:
    """Stand-in for listen.run: gives a typed instruction as if it was spoken.

    Does exactly what listen.py does for a final transcript: put a new Intent
    (higher version) and log speech_end. Cancelling the old work is infer's job.
    """
    await asyncio.sleep(warmup)  # the agent is already running when the user speaks
    state.metrics.log("speech_end", source="text", text=text, intent_version=1)
    state.intent.put(Intent(text=text, version=1, final=True, ts=now()))
    state.state_changed.set()
    if change_to:
        await asyncio.sleep(change_after)
        state.metrics.log("speech_end", source="text", text=change_to, intent_version=2)
        state.intent.put(Intent(text=change_to, version=2, final=True, ts=now()))
        state.state_changed.set()
    await asyncio.Future()  # stay alive like a real listen loop


def make_client(mock: bool, metrics: Metrics | None = None):
    """The model client to hand to infer.

    Built here, BEFORE the loops start: importing google-genai takes ~3 s, and doing
    it inside infer.run would freeze every loop (and delay the session pre-connect).
    """
    if not mock:
        if not brain_ready("model"):
            return None
        from agent.brain.model import ModelClient
        return ModelClient(metrics=metrics)
    if importlib.util.find_spec("agent.brain.mock_model"):
        from agent.brain.mock_model import MockModelClient
        return MockModelClient()
    from baseline.temp_mock import TempMockClient  # until agent/brain exists
    return TempMockClient()


def brain_ready(name: str) -> bool:
    return importlib.util.find_spec(f"agent.brain.{name}") is not None


class HeardSlot(LatestSlot):
    """The slot listen writes to. Also logs every partial and final transcript, so a user
    interface can show the words while the user is still speaking."""

    def __init__(self, metrics: Metrics) -> None:
        super().__init__()
        self.metrics = metrics

    def put(self, intent: Intent) -> None:
        super().put(intent)
        self.metrics.log("transcript", text=intent.text, final=intent.final, version=intent.version)


def build_loops(state: SharedState, args: argparse.Namespace) -> list:
    """The 4 concurrent loops, plus the small talk and direct steps between listen and infer."""
    if args.mock:
        os.environ["MOCK_MODEL"] = "1"  # tells agent/brain to use MockModelClient
    # Read the list of installed apps while the slow imports below run.
    loading = direct.start_loading(state) if direct.ENABLED else None
    client = make_client(args.mock, state.metrics)

    # listen -> (talk) -> (direct) -> infer: each step reads the slot the step before writes.
    activation = os.getenv("ACTIVATION", "").strip().lower() or "talk"
    heard = dataclasses.replace(state, intent=HeardSlot(state.metrics))
    state.heard = heard.intent  # so a user interface can also give a typed instruction
    use_talk = activation in ("talk", "jerry") and not args.text
    commands = LatestSlot() if direct.ENABLED else state.intent  # what talk lets through
    steps = []
    if use_talk:
        memory.watch(state.metrics)  # "open it", "send that to him": a short memory of the task
        guard.ENABLED = True  # sending, deleting, paying ... need the user's "yes" (not for --text)
        telugu.prepare()  # its model client, made now (2.5 s) for the first Telugu command
        steps.append(approval.run(state))
        steps.append(talk.run(heard.intent, commands, state))
    if use_talk and direct.ENABLED:  # talk -> task (plans of several steps) -> direct
        planned = LatestSlot()
        talk.mark_additions = True
        steps.append(task.run(commands, planned, heard.intent, state, loading))
        commands = planned
    if direct.ENABLED:
        steps.append(direct.run(commands if use_talk else heard.intent, state, loading))
    if not steps:  # nothing in between: listen talks to infer
        state.intent = heard.intent

    if args.text:
        listen_loop = typed_listen(heard, args.text, args.change_to, args.change_after,
                                   args.warmup)
    elif brain_ready("listen"):
        if activation == "jerry":  # "open YouTube and ...": wait longer for the rest of the sentence
            os.environ.setdefault("INCOMPLETE_PAUSE_GRACE_MS", "1500")
        from agent.brain import listen
        # In talk mode listen passes on everything and talk.py chooses.
        def start_listen():
            return listen.run(heard, activation="always" if activation in ("talk", "jerry") else activation)
        listen_loop = start_listen() if activation != "jerry" else None
    else:
        sys.exit("agent/brain/listen.py does not exist yet: use --text")

    if brain_ready("infer"):
        from agent.brain import infer
        # Pass the client if infer.run accepts one; otherwise MOCK_MODEL=1 does the job.
        takes_client = "client" in inspect.signature(infer.run).parameters

        def start_infer(client=None):
            client = client or make_client(args.mock, state.metrics)
            return infer.run(state, client=client) if takes_client and client else infer.run(state)
        if listen_loop is None:  # ACTIVATION=jerry: listen and infer run only while awake
            from agent.core import assistant
            # infer closes its model client when Jerry goes idle, so each wake needs a new one.
            # Making one takes ~2.5 s (google-genai): never in the agent's loop (it froze
            # everything after "Hey Jerry"), but in a thread, one wake ahead.
            clients: list = [client]

            async def awake_infer():
                ready = clients.pop(0) if clients else asyncio.to_thread(make_client, args.mock, state.metrics)
                ready = await ready if inspect.isawaitable(ready) else ready
                clients.append(asyncio.get_running_loop().run_in_executor(None, make_client, args.mock, state.metrics))
                await start_infer(ready)
            async def warm() -> None:  # the speech-to-text client, ready before the first wake
                listen.prepare()
            return [observe.run(state), assistant.run(state, start_listen, awake_infer),
                    execute.run(state), warm(), *steps]
        infer_loop = start_infer(client)
    elif args.mock:
        print("agent/brain/infer.py missing: using baseline/temp_mock.py", file=sys.stderr)
        from baseline.temp_mock import temp_infer_run
        infer_loop = temp_infer_run(state, client)
    else:
        sys.exit("agent/brain/infer.py does not exist yet: use --mock")

    return [observe.run(state), listen_loop, infer_loop, execute.run(state), *steps]


def start_kill_switch(loop: asyncio.AbstractEventLoop) -> asyncio.Event:
    """Esc (pressed anywhere) sets the returned event (event.listener.stop() ends it). pynput listens in its own thread.

    An Esc that the agent itself presses (execute.own_esc_until) does not count: live, "exit
    full screen" and the model's "click on Escape" stopped the agent.
    """
    from pynput import keyboard

    esc_pressed = asyncio.Event()

    def on_press(key) -> None:
        if key == keyboard.Key.esc and now() >= execute.own_esc_until:
            loop.call_soon_threadsafe(esc_pressed.set)

    listener = keyboard.Listener(on_press=on_press)
    listener.daemon = True
    listener.start()
    esc_pressed.listener = listener
    return esc_pressed


async def start_remote(state: SharedState, args: argparse.Namespace):
    """--remote: screen and mic arrive over WebRTC; the rest of the pipeline is unchanged."""
    from agent.remote import server as remote

    screen = remote.RemoteScreen(*observe.screen_size())  # clicks still happen on this screen
    observe.use_remote(screen)
    mic = None
    if not args.text:  # voice: listen.py imports sounddevice lazily, give it the WebRTC mic
        mic = remote.RemoteMicrophone()
        sys.modules["sounddevice"] = mic.module()
    runner = await remote.start(screen, mic, state.metrics, port=args.remote_port)
    print(f"--remote: open http://127.0.0.1:{args.remote_port}/ in Chrome/Edge, click Start "
          "and share the ENTIRE screen", file=sys.stderr)
    return runner


async def main(args: argparse.Namespace, on_start=None) -> None:
    """Run the agent until it is stopped. on_start(state, stop_event) lets the Jerry app
    listen to the events and stop the agent like the Esc key does."""
    state = SharedState(metrics=Metrics(args.run))
    esc_pressed = start_kill_switch(asyncio.get_running_loop())
    if on_start is not None:
        on_start(state, esc_pressed)
    state.metrics.log("agent_started", mode="concurrent", mock=args.mock,
                      dry_run=execute.dry_run(), text=args.text)
    print(f"logging to {state.metrics.path}  (Esc = stop)", file=sys.stderr)
    remote = await start_remote(state, args) if args.remote else None

    agent = asyncio.gather(*build_loops(state, args))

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

    for task in stoppers:
        task.cancel()
    try:
        if reason == "crash":
            agent.result()  # re-raise the error so it is visible
        agent.cancel()
        try:
            await agent  # let every loop finish cancelling (observe logs its totals)
        except asyncio.CancelledError:
            pass
        if remote is not None:
            await remote.cleanup()
    finally:
        esc_pressed.listener.stop()
        state.metrics.close()


if __name__ == "__main__":
    load_dotenv()  # values already in the environment (e.g. DRY_RUN=1) win
    try:
        asyncio.run(main(parse_args()))
    except KeyboardInterrupt:
        pass
