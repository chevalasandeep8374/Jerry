"""The adapter: the adapted Freefall tests call Jerry's real code through these helpers.

Only what WINDOWS would answer is faked: the element under a click, the element with the
keyboard focus and the window in front (UI Automation). Every decision is made by Jerry's own
code (agent/core/guard.py, approval.py, talk.py, direct.py, observe.py, agent/brain/infer.py ...).
Nothing here clicks or types: DRY_RUN=1.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import tempfile
import wave
from pathlib import Path

os.environ.setdefault("DRY_RUN", "1")

import numpy as np  # noqa: E402

from agent.contracts import Command, Frame, Metrics, now  # noqa: E402
from agent.core import desktop, guard  # noqa: E402

DATA = Path(__file__).parent / "data"
POINT = (640, 400)  # where the fake clicks land, in screen pixels


def element(name: str = "", exe: str = "chrome", title: str = "Example - Google Chrome", control: int = 50000,
            password: bool = False, hwnd: int = 7) -> guard.Element:
    """What Windows would say is under a click or has the focus."""
    return guard.Element(name=name, control=control, password=password, hwnd=hwnd, title=title, exe=exe)


@contextlib.contextmanager
def windows_says(at: guard.Element | None = None, focus: guard.Element | None = None):
    """Fake UI Automation for guard.py; the guard is on, as in Jerry's voice modes."""
    saved = guard.element_at, guard.focused, guard.ENABLED
    guard.element_at = lambda x, y: at or element()
    guard.focused = lambda: focus or element()
    guard.ENABLED = True
    try:
        yield
    finally:
        guard.element_at, guard.focused, guard.ENABLED = saved


def verdict(kind: str, args: dict, instruction: str = "", at: guard.Element | None = None,
            focus: guard.Element | None = None) -> str:
    """Jerry's safety check on one command: 'allow', 'ask' (needs the user's yes) or 'never'."""
    with windows_says(at, focus):
        point = POINT if kind in ("click", "double_click") else None
        block = guard.check(kind, args, instruction, point)
    if block is None:
        return "allow"
    return "ask" if block.reason == "needs_approval" else "never"


# Freefall's element kinds as Windows UI Automation control types.
CONTROL = {"button": 50000, "text": 50020, "link": 50005, "tab": 50019, "row": 50007, "cell": 50029,
           "checkbox": 50002, "menuitem": 50011}


def click_on(name: str, instruction: str = "", kind: str = "button", **where) -> str:
    return verdict("click", {"x": 500, "y": 500}, instruction, at=element(name, control=CONTROL[kind], **where))


def type_into(field: str, text: str, instruction: str = "", **where) -> str:
    return verdict("type", {"text": text}, instruction, focus=element(field, control=50004, **where))


def press(keys: str, instruction: str = "", **where) -> str:
    return verdict("key", {"keys": keys.split("+")}, instruction, focus=element(**where))


# ---------- logs ----------

def new_metrics(name: str = "freefall_adapted") -> Metrics:
    """A Metrics that writes to a fresh temporary file (never bench/logs)."""
    folder = tempfile.mkdtemp(prefix="jerry_ff_")
    return Metrics(name, log_dir=folder)


def log_lines(metrics: Metrics) -> list[dict]:
    metrics._file.flush()
    with open(metrics.path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


# ---------- frames and a scripted model ----------

def frame(i: int = 1) -> Frame:
    return Frame(i, now(), b"\xff\xd8\xff\xd9", 640, 360, 1920, 1080, 1.0)


class ScriptedModel:
    """Stands in for the Gemini client in infer.run: answers each turn with a fixed list of
    (kind, args). Only the model is replaced; infer's own rules decide what reaches the queue."""

    def __init__(self, *turns: list[tuple[str, dict]], delay: float = 0.02, hang: bool = False) -> None:
        self.turns, self.delay, self.hang = list(turns), delay, hang
        self.calls = 0
        self.cancelled = asyncio.Event()

    async def stream(self, frame: Frame, intent, *, context_note: str | None = None):
        self.calls += 1
        turn = self.turns[min(self.calls - 1, len(self.turns) - 1)] if self.turns else [("done", {})]
        try:
            if self.hang:
                await asyncio.sleep(60)  # a model that does not answer
            for kind, args in turn:
                await asyncio.sleep(self.delay)
                yield Command(kind, dict(args), frame.id, intent.version, now())
        except asyncio.CancelledError:
            self.cancelled.set()
            raise


async def run_jerry(model, instruction: str, seconds: float = 0.8, *, execute_too: bool = True,
                    after=None) -> tuple[list[tuple[str, dict]], Metrics]:
    """Jerry's real infer loop (and executor) on one instruction, with `model` in place of Gemini.
    `after(state)` runs while Jerry works (to say "stop", for example). Returns (events, metrics)."""
    from agent.brain import infer
    from agent.contracts import Intent, SharedState, new_version
    from agent.core import execute

    metrics = new_metrics()
    events: list[tuple[str, dict]] = []
    metrics.subscribe(lambda t, e, f: events.append((e, dict(f))))
    state = SharedState(metrics=metrics)
    tasks = [asyncio.create_task(infer.run(state, model, verify_done=False, frame_prefill=False))]
    if execute_too:
        tasks.append(asyncio.create_task(execute.run(state)))
    state.latest_frame.put(frame())
    state.intent.put(Intent(instruction, new_version(), True, now()))
    state.state_changed.set()
    if after is not None:
        await after(state)
    await asyncio.sleep(seconds)
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    return events, metrics


def named(events: list[tuple[str, dict]], event: str) -> list[dict]:
    return [f for e, f in events if e == event]


def drain(queue: asyncio.Queue) -> list[Command]:
    out = []
    while not queue.empty():
        out.append(queue.get_nowait())
    return out


# ---------- audio ----------

def wav(name: str, folder: str = "voice") -> np.ndarray:
    """A Freefall voice clip as 16 kHz mono int16."""
    with wave.open(str(DATA / folder / f"{name}.wav")) as w:
        assert w.getframerate() == 16000 and w.getnchannels() == 1 and w.getsampwidth() == 2
        return np.frombuffer(w.readframes(w.getnframes()), np.int16)


def chunks(pcm: np.ndarray, size: int = 960):
    for i in range(0, len(pcm), size):
        yield pcm[i:i + size]
