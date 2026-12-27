"""Approval flow: Jerry's own approval code (agent/core/approval.py, talk.py, execute.py).

Rewritten for Jerry from the ideas of Freefall's confirmation tests (MIT, see
THIRD_PARTY_NOTICES.md): an answer said BEFORE the question is no answer ("type-ahead"), an
approval is good for one action only, and a stop right after "yes" stops the action.

Only Windows is faked (what is under the click). DRY_RUN=1: nothing is clicked.
"""
from __future__ import annotations

import asyncio

import pytest

from agent.contracts import Command, Intent, LatestSlot, SharedState, new_version, now
from agent.core import approval, execute, guard, talk

from .jerry_adapter import element, new_metrics


class Run:
    """Jerry's state with approvals switched on, and the events it logged."""

    def __init__(self) -> None:
        self.state = SharedState(metrics=new_metrics("approval_flow"))
        self.events: list[tuple[str, dict]] = []
        self.state.metrics.subscribe(lambda t, e, f: self.events.append((e, f)))
        approval.start(self.state)

    def named(self, event: str) -> list[dict]:
        return [f for e, f in self.events if e == event]

    def clicks(self) -> list[dict]:
        return [f for f in self.named("command_executed") if f["kind"] == "click"]


@pytest.fixture
def delete_button():
    """The model wants to click a 'Delete' button in Gmail."""
    saved = guard.element_at, guard.focused, guard.ENABLED
    guard.element_at = lambda x, y: element("Delete", title="Inbox - Gmail - Google Chrome")
    guard.focused = lambda: element()
    guard.ENABLED = True
    yield
    guard.element_at, guard.focused, guard.ENABLED = saved
    approval.clear("test over")


async def ask_to_delete(r: Run) -> Command:
    """The executor refuses the click and Jerry asks 'yes, delete it'."""
    version = new_version()
    r.state.intent.put(Intent("delete the first email", version, True, now()))
    click = Command("click", {"x": 300, "y": 400}, 0, version, now())
    done = await execute.handle(click, r.state)
    assert not done and approval.pending is not None and approval.pending.phrase == "yes, delete it"
    return click


def test_approved_click_happens_once(delete_button):
    """Freefall test_repeat_sends idea: one 'yes' is good for ONE action."""
    async def go():
        r = Run()
        click = await ask_to_delete(r)
        approval.hear("yes, delete it")
        await asyncio.sleep(0.3)
        assert len(r.clicks()) == 1
        version = new_version()
        r.state.intent.put(Intent("delete it", version, True, now()))
        again = await execute.handle(Command("click", click.args, 0, version, now()), r.state)
        assert not again, "the same click a second time must ask again"
        assert len(r.named("approval_needed")) == 2
    asyncio.run(go())


def test_refused_then_asked_again_still_needs_yes(delete_button):
    """Freefall test_refused_retry_asks_again idea: after 'no', a retry asks again (no click)."""
    async def go():
        r = Run()
        click = await ask_to_delete(r)
        approval.hear("no")
        await asyncio.sleep(0.1)
        assert approval.pending is None and r.named("approval_denied")
        version = new_version()
        r.state.intent.put(Intent("delete it", version, True, now()))
        done = await execute.handle(Command("click", click.args, 0, version, now()), r.state)
        assert not done and not r.clicks() and len(r.named("approval_needed")) == 2
    asyncio.run(go())


def test_answer_said_before_the_question_is_not_an_answer(delete_button):
    """Freefall test_confirm_typeahead idea: the user said "yes, delete it" (to something else,
    or out of habit) BEFORE Jerry asked. That sentence reaches talk.run late (speech-to-text
    lag), after the question. It must not approve: its time is before the question."""
    async def go():
        r = Run()
        heard: LatestSlot[Intent] = LatestSlot()
        commands: LatestSlot[Intent] = LatestSlot()
        said_at = now()            # the user speaks ...
        await asyncio.sleep(0.05)
        await ask_to_delete(r)     # ... then Jerry asks ...
        loop = asyncio.create_task(talk.run(heard, commands, r.state))
        heard.put(Intent("Yes, delete it.", new_version(), True, said_at))  # ... then the text arrives
        await asyncio.sleep(0.3)
        loop.cancel()
        assert not r.clicks(), "an answer from before the question approved the click"
        assert approval.pending is not None
    asyncio.run(go())


def test_answer_whose_speech_began_before_the_question_is_not_an_answer(delete_button):
    """The same with Jerry's real signals: listen.py logs speech_start when the user begins and
    speech_end when they stop; the final text (its Intent made now) comes after the question."""
    async def go():
        r = Run()
        heard: LatestSlot[Intent] = LatestSlot()
        commands: LatestSlot[Intent] = LatestSlot()
        r.state.metrics.log("speech_start", utterance_id=1)  # the user begins "yes, delete it" ...
        await asyncio.sleep(0.05)
        await ask_to_delete(r)                               # ... Jerry asks meanwhile ...
        r.state.metrics.log("speech_end", source="vad", text="Yes, delete it.")
        loop = asyncio.create_task(talk.run(heard, commands, r.state))
        heard.put(Intent("Yes, delete it.", new_version(), True, now()))
        await asyncio.sleep(0.3)
        assert not r.clicks(), "an answer begun before the question approved the click"
        await asyncio.sleep(talk.Given.SAME_S)  # a person says it again (sooner = speech-to-text repeating itself)
        r.state.metrics.log("speech_start", utterance_id=2)  # now the user answers the question
        r.state.metrics.log("speech_end", source="vad", text="Yes, delete it.")
        heard.put(Intent("Yes, delete it.", new_version(), True, now()))
        await asyncio.sleep(0.3)
        loop.cancel()
        assert len(r.clicks()) == 1, "the real answer, said after the question, must still work"
    asyncio.run(go())


def test_typed_answer_after_the_question_works(delete_button):
    """A typed 'yes, delete it' has no speech: its own time decides (old speech does not block it)."""
    async def go():
        r = Run()
        r.state.metrics.log("speech_start", utterance_id=1)
        r.state.metrics.log("speech_end", source="vad", text="delete the first email")
        await asyncio.sleep(0.05)
        await ask_to_delete(r)
        heard: LatestSlot[Intent] = LatestSlot()
        loop = asyncio.create_task(talk.run(heard, LatestSlot(), r.state))
        heard.put(Intent("yes, delete it", new_version(), True, now()))
        await asyncio.sleep(0.3)
        loop.cancel()
        assert len(r.clicks()) == 1
    asyncio.run(go())


def test_stop_right_after_yes_stops_the_action(delete_button):
    """Freefall test_stop_before_send idea: "yes, delete it" and at once "stop" (or Esc):
    the approved click must not happen."""
    async def go():
        r = Run()
        await ask_to_delete(r)
        approval.hear("yes, delete it")
        r.state.cancel_all("user said stop")  # the stop comes before the click is done
        await asyncio.sleep(0.3)
        assert not r.clicks(), "the click ran after the user said stop"
    asyncio.run(go())


def test_stop_while_waiting_cancels_the_question(delete_button):
    async def go():
        r = Run()
        await ask_to_delete(r)
        r.state.cancel_all("hey jerry stop")
        await asyncio.sleep(0.1)
        assert approval.pending is None and r.named("approval_cancelled") and not r.clicks()
    asyncio.run(go())
