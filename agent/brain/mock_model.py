"""Mock model client for offline and latency-budget testing without hitting Gemini API.

Matches the ModelClient contract (decide_once + stream) using deterministic
fake actions and configurable synthetic delays:
  - decide_once(): ~2.0 s delay, returns the full list[Command]
  - stream():      ~0.3 s to first Command, then ~0.1 s per subsequent Command
"""
from __future__ import annotations

import asyncio
from typing import AsyncIterator, Optional, Union

from agent.contracts import Command, Frame, Intent, Metrics, now


def _build_fake_actions(intent_text: str) -> list[tuple[str, dict]]:
    """Choose deterministic fake UI commands (0-1000 normalized coords) from text."""
    lowered = intent_text.strip().lower()
    if not lowered or lowered in ("done", "stop", "finish", "exit"):
        return [("done", {})]

    if "double" in lowered:
        return [
            ("double_click", {"x": 500, "y": 500}),
            ("done", {}),
        ]

    if "scroll" in lowered:
        amount = 5 if "up" in lowered else -5
        return [
            ("scroll", {"x": 500, "y": 500, "amount": amount}),
            ("done", {}),
        ]

    if "type" in lowered or "search" in lowered or "write" in lowered:
        typed = intent_text.strip()
        for prefix in ("type ", "search for ", "search ", "write "):
            if lowered.startswith(prefix):
                typed = intent_text.strip()[len(prefix):].strip()
                break
        return [
            ("click", {"x": 450, "y": 120}),
            ("type", {"text": typed or "hello"}),
            ("key", {"keys": ["enter"]}),
            ("done", {}),
        ]

    if "press" in lowered or "enter" in lowered or "escape" in lowered:
        key_name = "escape" if "escape" in lowered else "enter"
        return [
            ("key", {"keys": [key_name]}),
            ("done", {}),
        ]

    return [
        ("click", {"x": 500, "y": 500}),
        ("done", {}),
    ]


class MockModelClient:
    """Drop-in mock replacement for ModelClient (no API key or network needed)."""

    def __init__(
        self,
        metrics: Optional[Metrics] = None,
        decide_delay: float = 2.0,
        first_token_delay: float = 0.30,
        next_token_delay: float = 0.10,
    ) -> None:
        self.metrics = metrics
        self.decide_delay = decide_delay
        self.first_token_delay = first_token_delay
        self.next_token_delay = next_token_delay

    def _log(self, event: str, **fields) -> None:
        if self.metrics is not None:
            try:
                self.metrics.log(event, **fields)
            except ValueError:
                pass

    async def decide_once(
        self,
        frame: Frame,
        intent_text: str,
        intent_version: int = 0,
    ) -> list[Command]:
        """Non-streaming mock mimicking baseline ~2 s latency."""
        self._log(
            "model_request_sent",
            mode="mock_decide_once",
            frame_id=frame.id,
            intent_version=intent_version,
            intent_text=intent_text,
        )
        await asyncio.sleep(self.decide_delay)
        self._log(
            "model_first_token",
            mode="mock_decide_once",
            frame_id=frame.id,
            intent_version=intent_version,
        )

        commands: list[Command] = []
        for kind, args in _build_fake_actions(intent_text):
            cmd = Command(
                kind=kind,
                args=dict(args),
                frame_id=frame.id,
                intent_version=intent_version,
                created_ts=now(),
            )
            self._log(
                "command_parsed",
                mode="mock_decide_once",
                kind=cmd.kind,
                args=cmd.args,
                frame_id=frame.id,
                intent_version=intent_version,
            )
            commands.append(cmd)
        return commands

    async def stream(
        self,
        frame: Frame,
        intent: Union[Intent, str],
    ) -> AsyncIterator[Command]:
        """Streaming mock yielding the first Command after ~300 ms."""
        intent_text = intent.text if isinstance(intent, Intent) else str(intent)
        intent_version = intent.version if isinstance(intent, Intent) else 0

        self._log(
            "model_request_sent",
            mode="mock_stream",
            frame_id=frame.id,
            intent_version=intent_version,
            intent_text=intent_text,
        )

        actions = _build_fake_actions(intent_text)
        for index, (kind, args) in enumerate(actions):
            delay = self.first_token_delay if index == 0 else self.next_token_delay
            await asyncio.sleep(delay)

            if index == 0:
                self._log(
                    "model_first_token",
                    mode="mock_stream",
                    frame_id=frame.id,
                    intent_version=intent_version,
                )

            cmd = Command(
                kind=kind,
                args=dict(args),
                frame_id=frame.id,
                intent_version=intent_version,
                created_ts=now(),
            )
            self._log(
                "command_parsed",
                mode="mock_stream",
                kind=cmd.kind,
                args=cmd.args,
                frame_id=frame.id,
                intent_version=intent_version,
            )
            yield cmd


async def _selftest() -> None:
    """Standalone smoke test for MockModelClient."""
    import tempfile

    metrics = Metrics(run="mock_model_selftest", log_dir=tempfile.gettempdir())
    try:
        client = MockModelClient(metrics=metrics)
        frame = Frame(
            id=1,
            ts=now(),
            jpeg=b"\xff\xd8\xff\xd9",
            width=640,
            height=360,
            screen_w=1920,
            screen_h=1080,
            changed_ratio=1.0,
        )
        intent = Intent(text="search cats", version=1, final=True, ts=now())

        t0 = now()
        streamed: list[Command] = []
        first_dt: Optional[float] = None
        async for cmd in client.stream(frame, intent):
            if first_dt is None:
                first_dt = now() - t0
            streamed.append(cmd)
        print(f"stream(): {len(streamed)} cmds, first_cmd={first_dt*1000:.1f}ms -> {streamed}")

        t1 = now()
        batch = await client.decide_once(frame, intent.text, intent_version=intent.version)
        print(f"decide_once(): {len(batch)} cmds in {(now()-t1)*1000:.1f}ms -> {batch}")
    finally:
        metrics.close()


if __name__ == "__main__":
    asyncio.run(_selftest())
