"""TEMPORARY stand-ins, used only while agent/brain/ does not exist yet.

Once agent/brain/mock_model.py and agent/brain/infer.py exist, main.py and the
baseline use those instead and this file can be deleted.

The fake model clicks the middle of the screen and then says "done". Its
delays are roughly what a fast vision model does:
  decide_once: 0.8 s for the whole answer
  stream:      first command after 0.3 s
"""
from __future__ import annotations

import asyncio
from typing import AsyncIterator

from agent.contracts import Command, Frame, Intent, SharedState, now


class TempMockClient:
    full_answer_s = 0.8
    first_command_s = 0.3

    def _commands(self, frame: Frame, version: int) -> list[Command]:
        return [
            Command("click", {"x": 500, "y": 500}, frame.id, version, now()),
            Command("done", {}, frame.id, version, now()),
        ]

    async def decide_once(self, frame: Frame, intent_text: str) -> list[Command]:
        await asyncio.sleep(self.full_answer_s)
        return self._commands(frame, 0)

    async def stream(self, frame: Frame, intent: Intent) -> AsyncIterator[Command]:
        await asyncio.sleep(self.first_command_s)
        for cmd in self._commands(frame, intent.version):
            cmd.created_ts = now()
            yield cmd
            await asyncio.sleep(0.05)


async def temp_infer_run(state: SharedState, client) -> None:
    """Tiny infer loop: for every new intent, stream commands for the newest frame."""
    seen = 0
    while True:
        intent = await state.intent.get_newer(seen)
        seen = state.intent.seq
        frame = await state.latest_frame.get_newer(0)  # waits for the first frame only
        state.metrics.log("model_request_sent", frame_id=frame.id, intent_version=intent.version)
        first = True
        async for cmd in client.stream(frame, intent):
            if first:
                state.metrics.log("model_first_token", intent_version=intent.version)
                first = False
            state.metrics.log("command_parsed", kind=cmd.kind, args=cmd.args)
            await state.actions.put(cmd)
