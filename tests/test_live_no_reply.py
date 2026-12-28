"""The Live model takes a request and never answers: Jerry sends it again on a fresh session.

Found while checking the scroll fix (2026-12-28): in 6 of 10 real-click runs, and in 3 of 10
no-click runs with either scroll description, the first request got no reply and no error.
Jerry waited about 22 s until the task timed out and did nothing.
"""
import asyncio
from types import SimpleNamespace

import pytest

from agent.brain import model
from agent.contracts import Frame, Intent, now

WAIT = 0.3  # the test's LIVE_FIRST_REPLY_S, so it runs fast


class Log:
    def __init__(self):
        self.events = []

    def log(self, event, **fields):
        self.events.append((event, fields))

    def names(self):
        return [e for e, _ in self.events]


class Session:
    """A fake Live session: answers a scroll after `delay` seconds, or never (delay=None)."""

    def __init__(self, delay):
        self.delay = delay
        self.sent = []

    async def send_client_content(self, turns, turn_complete):
        self.sent.append("+".join("picture" if p.inline_data else "text" for p in turns.parts))

    async def send_tool_response(self, function_responses):
        pass

    async def receive(self):
        if self.delay is None:
            await asyncio.Event().wait()  # silent: no reply, no error
        await asyncio.sleep(self.delay)
        fc = SimpleNamespace(name="scroll", args={"dy": -700}, id="1")
        yield SimpleNamespace(go_away=None, usage_metadata=None, server_content=None,
                              tool_call=SimpleNamespace(function_calls=[fc]))
        yield SimpleNamespace(go_away=None, usage_metadata=None, tool_call=None,
                              server_content=SimpleNamespace(model_turn=None, turn_complete=True,
                                                             interrupted=False))


class CM:
    async def __aexit__(self, *a):
        pass


def frame():
    return Frame(id=1, ts=now(), jpeg=b"\xff\xd8 not a real picture", width=100, height=100, screen_w=1920, screen_h=1080,
                 changed_ratio=1.0)


async def ask(delays):
    """One request on a client whose sessions answer after these delays, in order."""
    log = Log()
    client = model.ModelClient(api_key="offline-test", metrics=log)
    sessions = [Session(d) for d in delays]
    opened = iter(sessions)

    async def open_session():
        return CM(), next(opened)

    async def no_standby():  # every new session comes from open_session, in order
        return None

    client._open_session = open_session
    client._warm_standby = no_standby
    t0 = now()
    got, error = [], None

    async def collect():
        async for cmd in client.stream(frame(), Intent("scroll down", 1, True, now())):
            got.append(cmd)

    try:
        await asyncio.wait_for(collect(), timeout=5)  # without the re-send a silent session waits forever
    except Exception as exc:  # noqa: BLE001 - the test looks at what came out
        error = exc
    took = now() - t0
    client._closing = True
    await asyncio.sleep(0.05)  # let the background closes finish
    return got, error, took, log, sessions


@pytest.fixture(autouse=True)
def short_wait(monkeypatch):
    monkeypatch.setattr(model, "LIVE_FIRST_REPLY_S", WAIT, raising=False)


def test_silent_session_is_asked_again_on_a_fresh_one():
    got, error, took, log, sessions = asyncio.run(ask([None, 0.05]))
    assert error is None
    assert [c.kind for c in got] == ["scroll"]
    assert "live_no_reply" in log.names()
    assert log.names().count("model_request_sent") == 2
    assert sessions[1].sent == ["picture+text"]  # the fresh session gets the screenshot too
    assert WAIT <= took < WAIT + 0.5


def test_a_slow_answer_within_the_wait_is_not_sent_again():
    got, error, took, log, sessions = asyncio.run(ask([WAIT * 0.6, 0.05]))
    assert error is None and [c.kind for c in got] == ["scroll"]
    assert "live_no_reply" not in log.names()
    assert log.names().count("model_request_sent") == 1
    assert sessions[1].sent == []


def test_two_silent_sessions_give_up_instead_of_waiting():
    got, error, took, log, sessions = asyncio.run(ask([None, None]))
    assert got == []
    assert type(error).__name__ == "NoReply"
    assert log.names().count("live_no_reply") == 2
    assert took < 2 * WAIT + 0.5  # not the old 22 s


def test_zero_turns_the_re_send_off(monkeypatch):
    monkeypatch.setattr(model, "LIVE_FIRST_REPLY_S", 0, raising=False)
    got, error, took, log, sessions = asyncio.run(ask([WAIT * 2, 0.05]))
    assert error is None and [c.kind for c in got] == ["scroll"]
    assert "live_no_reply" not in log.names()
