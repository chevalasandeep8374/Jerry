"""Offline test: is the screen sent to the model BEFORE the command, also after a task?

Uses fake Gemini Live sessions (no network, no key). The real ModelClient decides when to
swap sessions and when to send the picture; the fake sessions only record what they got.

    task 1 -> done -> idle screen -> prefill_frame -> command 2 must be text only

Run:  python -m bench.test_prefill
"""
from __future__ import annotations

import asyncio
import sys
import time
from types import SimpleNamespace

from agent.brain import model
from agent.contracts import Frame, Intent

model.LIVE_IDLE_REFRESH_S = 0  # no idle keepalive loop in this test
model.PREFILL_REFRESH_S = 0.0


class FakeSession:
    count = 0

    def __init__(self) -> None:
        FakeSession.count += 1
        self.name = f"s{FakeSession.count}"
        self.sent: list[str] = []  # "picture" / "text" / "turn" per message

    async def send_client_content(self, turns, turn_complete):
        kinds = ["picture" if p.inline_data else "text" for p in turns.parts]
        self.sent.append("+".join(kinds) + ("|turn" if turn_complete else ""))

    async def send_tool_response(self, function_responses):
        pass

    async def receive(self):
        fc = SimpleNamespace(name="done", args={}, id="1")
        yield SimpleNamespace(go_away=None, usage_metadata=None, server_content=None,
                              tool_call=SimpleNamespace(function_calls=[fc]))
        yield SimpleNamespace(go_away=None, usage_metadata=None, tool_call=None,
                              server_content=SimpleNamespace(model_turn=None, turn_complete=True,
                                                             interrupted=False))


class FakeCM:
    async def __aexit__(self, *a):
        pass


def frame(i: int) -> Frame:
    return Frame(i, time.perf_counter(), b"jpeg", 10, 10, 10, 10, 0.5)


async def main() -> int:
    client = model.ModelClient(api_key="offline-test")
    model.LIVE_IDLE_REFRESH_S = 90.0  # the standby counts as fresh

    async def fake_open():
        await asyncio.sleep(0.01)
        return FakeCM(), FakeSession()

    client._open_session = fake_open
    ok = fail = 0

    def check(name: str, good: bool, detail: str = "") -> None:
        nonlocal ok, fail
        ok, fail = ok + good, fail + (not good)
        print(("PASS " if good else "FAIL ") + name + (f"  ({detail})" if detail else ""))

    async def task(f: Frame, text: str, version: int) -> FakeSession:
        session = None
        async for _ in client.stream(f, Intent(text, version, True, time.perf_counter())):
            session = client._session
        return session

    await client.connect()
    await asyncio.sleep(0.05)  # the standby opens in the background
    first = client._session
    await client.prefill_frame(frame(1))
    check("start: the screen is sent ahead", first.sent == ["picture"], str(first.sent))

    s = await task(frame(1), "click save", 1)
    check("command 1 is text only (picture already there)", s is first and s.sent[-1] == "text|turn", str(s.sent))

    await asyncio.sleep(0.05)
    await client.refresh_standby(frame(2))  # infer: task done, new quiet screen
    second = client._session
    check("after the task: a clean session with the new screen", second is not first and second.sent == ["picture"],
          f"{second.name} {second.sent}")

    await client.reset_session(frame(2))  # infer: new instruction
    check("reset at the next command keeps that session", client._session is second)
    s = await task(frame(2), "open report", 2)
    check("command 2 is text only", s is second and s.sent[-1] == "text|turn", str(s.sent))

    await asyncio.sleep(0.05)
    await client.prefill_frame(frame(3))
    third = client._session
    await asyncio.sleep(0.05)  # the next standby opens
    await client.prefill_frame(frame(4))  # the screen changed again before the command
    fourth = client._session
    check("a newer screen replaces the old picture (no two pictures)", fourth is not third and fourth.sent == ["picture"],
          f"{third.name} {third.sent} -> {fourth.name} {fourth.sent}")
    await client.prefill_frame(frame(3))
    check("an older screen is never sent", client._session is fourth and fourth.sent == ["picture"])

    s = await task(frame(5), "scroll down", 3)  # screen changed after the prefill
    check("screen changed after the prefill: clean session, picture with the command",
          s is not fourth and s.sent == ["picture+text|turn"], f"{s.name} {s.sent}")

    client._standby_session = None  # standby still connecting
    client._standby_task = asyncio.get_running_loop().create_future()
    before = client._session
    t = time.perf_counter()
    await client.prefill_frame(frame(6))
    check("no warm standby: does not wait for a connection", client._session is before and time.perf_counter() - t < 0.005)

    print(f"\n{ok}/{ok + fail} checks passed")
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
