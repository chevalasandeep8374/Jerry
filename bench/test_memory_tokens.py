"""Do the model's tokens grow in a long session? Real model, DRY_RUN=1 (nothing is clicked).

14 instructions one after the other on the benchmark page, as in a long session with Jerry.
Each turn the model gets: the instruction + Jerry's short memory + the newest screenshot.
Logs input tokens per turn (model_usage) and the memory's size, and checks they stay flat.

Run:  python -m bench.test_memory_tokens         (about 1 minute, ~14 model calls)
"""
from __future__ import annotations

import asyncio
import json
import os
import sys

os.environ.update(DRY_RUN="1", JERRY_SPEAK="0")

from agent.brain import infer  # noqa: E402
from agent.contracts import Frame, Intent, Metrics, SharedState, new_version, now  # noqa: E402
from agent.core import execute, memory  # noqa: E402
from agent.main import make_client  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
PICTURE = os.path.join(HERE, "selftest", "captured_frame.jpg")
# (what Jerry heard, the plan it made or None for one step)
TURNS = [
    ("click Save", None),
    ("click Cancel", None),
    ("type Ravi in the name field", None),
    ("click the search box and type lo-fi music", ["click the search box", "type lo-fi music"]),
    ("tick I agree to the terms", None),
    ("click Delete", None),
    ("double-click notes.txt", None),
    ("open report.pdf", None),
    ("click the Moving button", None),
    ("click Save, then click Cancel", ["click Save", "click Cancel"]),
    ("type hello in the name field", None),
    ("click it again", None),
    ("click the Save button", None),
    ("click Cancel", None),
]
TURN_S = 20.0


async def main() -> int:
    metrics = Metrics(run="memory_tokens")
    memory.watch(metrics)
    state = SharedState(metrics=metrics)
    client = make_client(False, metrics)
    if client is None:
        print("no model client (agent/brain/model.py or the API key is missing)")
        return 1
    usage: dict[int, dict] = {}
    finished: dict[int, asyncio.Event] = {}
    loop = asyncio.get_running_loop()

    def on_event(t: float, event: str, f: dict) -> None:
        version = f.get("intent_version")
        if event == "model_usage" and version is not None:
            usage.setdefault(version, f)  # the first model turn of this instruction
        if event == "command_executed" and f.get("kind") == "done" and version in finished:
            loop.call_soon_threadsafe(finished[version].set)
    metrics.subscribe(on_event)

    with open(PICTURE, "rb") as fh:
        jpeg = fh.read()
    frame_id = 1
    state.latest_frame.put(Frame(frame_id, now(), jpeg, 768, 432, 1920, 1080, 0.0))
    loops = [asyncio.create_task(infer.run(state, client)), asyncio.create_task(execute.run(state))]
    await asyncio.sleep(4)  # the session connects

    rows = []
    for said, plan in TURNS:
        if plan:
            metrics.log("plan_made", request=said, steps=plan, done=[])
        else:
            metrics.log("request_heard", text=said)
        for goal in plan or [said]:
            frame_id += 1  # a fresh picture each turn, as after a real action
            state.latest_frame.put(Frame(frame_id, now(), jpeg, 768, 432, 1920, 1080, 0.05))
            version = new_version()
            finished[version] = asyncio.Event()
            note = memory.summary(goal)
            state.intent.put(Intent(goal, version, True, now()))
            state.state_changed.set()
            try:
                await asyncio.wait_for(finished[version].wait(), TURN_S)
            except asyncio.TimeoutError:
                pass
            if plan:
                metrics.log("step_done", goal=goal)
            u = usage.get(version, {})
            rows.append((len(rows) + 1, goal, len(note), u.get("input_tokens"), u.get("output_tokens")))
            print(f"turn {rows[-1][0]:2}  memory {len(note):3} chars  input {u.get('input_tokens')} tokens  {goal}")
            await asyncio.sleep(0.5)

    for t in loops:
        t.cancel()
    await asyncio.gather(*loops, return_exceptions=True)

    tokens = [r[3] for r in rows if r[3]]
    third = max(1, len(tokens) // 3)
    first, last = tokens[:third], tokens[-third:]
    ok = bool(tokens) and len(tokens) >= len(rows) - 2 and max(last) <= max(first) * 1.3
    out = os.path.join(HERE, "memory_tokens.md")
    with open(out, "w", encoding="utf-8") as fh:
        fh.write("# Tokens per model turn in a long session (bench/test_memory_tokens.py)\n\n")
        fh.write("Real model, DRY_RUN=1. Each turn: instruction + Jerry's memory summary + the newest "
                 "screenshot (768x432). Not the whole history.\n\n")
        fh.write("| turn | instruction | memory (chars) | input tokens | output tokens |\n|---|---|---|---|---|\n")
        for r in rows:
            fh.write(f"| {r[0]} | {r[1]} | {r[2]} | {r[3] if r[3] is not None else '-'} | "
                     f"{r[4] if r[4] is not None else '-'} |\n")
        fh.write(f"\nFirst third: {first}, last third: {last}. "
                 f"{'Flat: they do not grow.' if ok else 'They GREW (or turns were missing).'}\n")
    print(json.dumps({"first": first, "last": last, "ok": ok}))
    print(("PASS" if ok else "FAIL") + " tokens per turn do not grow  -> " + os.path.relpath(out))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
