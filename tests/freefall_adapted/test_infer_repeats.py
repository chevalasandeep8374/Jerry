"""Jerry's infer loop with a scripted model (agent/brain/infer.py + agent/core/execute.py).

Rewritten for Jerry from the ideas of Freefall's tests (MIT, see THIRD_PARTY_NOTICES.md):
a model that repeats itself must not make Jerry click or type twice, Jerry may not press
dangerous keys on the model's word, and "stop" ends a model that hangs.
Only Gemini is replaced (ScriptedModel); DRY_RUN=1.
"""
from __future__ import annotations

import asyncio
import time

from .jerry_adapter import ScriptedModel, element, named, run_jerry, windows_says

CLICK = ("click", {"x": 500, "y": 500})


def executed(events, kind=None):
    return [f for f in named(events, "command_executed") if kind is None or f["kind"] == kind]


def test_same_click_five_times_runs_once():
    model = ScriptedModel([CLICK, CLICK, CLICK, CLICK, CLICK, ("done", {})])
    with windows_says(at=element("Next")):
        events, _ = asyncio.run(run_jerry(model, "click next"))
    assert len(executed(events, "click")) == 1, executed(events)


def test_same_text_twice_is_typed_once():
    model = ScriptedModel([("type", {"text": "hello world"}), ("type", {"text": "hello world"}), ("done", {})])
    with windows_says(focus=element("Search", control=50004)):
        events, _ = asyncio.run(run_jerry(model, "type hello world"))
    assert len(executed(events, "type")) == 1, executed(events)


def test_alt_f4_from_the_model_is_not_pressed():
    model = ScriptedModel([("key", {"keys": ["alt", "f4"]}), ("done", {})])
    with windows_says():
        events, _ = asyncio.run(run_jerry(model, "go to the next page"))
    assert not executed(events, "key")


def test_stop_ends_a_hanging_model_quickly():
    """The model does not answer; the user says stop: the wait ends at once (no 60 s hang)."""
    model = ScriptedModel([CLICK], hang=True)
    stopped_at: list[float] = []

    async def say_stop(state):
        await asyncio.sleep(0.3)
        stopped_at.append(time.perf_counter())
        state.cancel_all("user said stop")

    with windows_says():
        events, _ = asyncio.run(run_jerry(model, "click next", seconds=0.5, after=say_stop))
    assert model.cancelled.is_set(), "the model call was still waiting after the stop"
    assert not executed(events)


def test_click_after_stop_is_dropped():
    """The model answers late, after the stop: the click must not run."""
    model = ScriptedModel([CLICK], delay=0.4)

    async def say_stop(state):
        await asyncio.sleep(0.1)
        state.cancel_all("user said stop")

    with windows_says(at=element("Next")):
        events, _ = asyncio.run(run_jerry(model, "click next", after=say_stop))
    assert not executed(events, "click"), executed(events)


def test_click_twice_when_asked_runs_twice():
    """Our own check that the fix above keeps wanted repeats: 'click next twice' clicks twice."""
    model = ScriptedModel([CLICK, CLICK, ("done", {})])
    with windows_says(at=element("Next")):
        events, _ = asyncio.run(run_jerry(model, "click next twice"))
    assert len(executed(events, "click")) == 2, executed(events)
