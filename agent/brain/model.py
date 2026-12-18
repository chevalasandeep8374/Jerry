"""Gemini model client: persistent Live streaming session + baseline generate_content.

Exposes the two methods required by CONTRACT.md:
  - decide_once(frame, intent_text) -> list[Command]   (non-streaming baseline)
  - stream(frame, intent) -> AsyncIterator[Command]     (persistent Live WebSocket)
"""
from __future__ import annotations

import asyncio
import contextlib
import os
from typing import Any, AsyncIterator, Optional, Union

from dotenv import load_dotenv
from google import genai
from google.genai import types

from agent.contracts import Command, Frame, Intent, Metrics, now

DEFAULT_LIVE_MODEL = "gemini-3.1-flash-live-preview"
DEFAULT_BASELINE_MODEL = "gemini-3.1-flash-lite"

# Short, fixed system instruction so prefix/prompt caching hits on every turn.
SYSTEM_INSTRUCTION = (
    "You control a desktop UI from screenshots and user instructions. "
    "Coordinates are normalized 0-1000 on both x (0=left, 1000=right) and "
    "y (0=top, 1000=bottom). "
    "Reply ONLY with function tool calls — never output text or speech. "
    "After emitting the final visible action for the instruction, also call done() "
    "(only omit done() if you need to see an updated screenshot first, e.g. after scrolling)."
)


def _pick_model(explicit: Optional[str], env_key: str, default: str) -> str:
    if explicit and not explicit.startswith("put-current-"):
        return explicit
    val = os.getenv(env_key, "").strip()
    if val and not val.startswith("put-current-"):
        return val
    return default


def _clamp_coord(value: Any) -> int:
    try:
        n = int(round(float(value)))
    except (TypeError, ValueError):
        n = 500
    return min(max(n, 0), 1000)


def _parse_keys(raw: Any) -> list[str]:
    """Normalize key(s) into the list[str] format expected by contracts.Command."""
    if isinstance(raw, (list, tuple)):
        keys = [str(k).strip().lower() for k in raw if str(k).strip()]
        return keys or ["enter"]
    text = str(raw or "").strip()
    if not text:
        return ["enter"]
    if text == "+":
        return ["+"]
    if "+" in text:
        parts = [p.strip().lower() for p in text.split("+") if p.strip()]
        return parts or ["+"]
    return [text.lower()]


def _build_tools() -> list[types.Tool]:
    """Declare the 6 UI action tools specified for the agent."""
    decls = [
        types.FunctionDeclaration(
            name="click",
            description="Left-click at normalized screen coordinates (0-1000 on x and y).",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "x": types.Schema(type=types.Type.INTEGER, description="Horizontal coordinate 0-1000."),
                    "y": types.Schema(type=types.Type.INTEGER, description="Vertical coordinate 0-1000."),
                },
                required=["x", "y"],
            ),
        ),
        types.FunctionDeclaration(
            name="double_click",
            description="Double-click at normalized screen coordinates (0-1000 on x and y).",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "x": types.Schema(type=types.Type.INTEGER, description="Horizontal coordinate 0-1000."),
                    "y": types.Schema(type=types.Type.INTEGER, description="Vertical coordinate 0-1000."),
                },
                required=["x", "y"],
            ),
        ),
        types.FunctionDeclaration(
            name="type_text",
            description="Type literal text into the focused input field.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "text": types.Schema(type=types.Type.STRING, description="Text to type."),
                },
                required=["text"],
            ),
        ),
        types.FunctionDeclaration(
            name="press_key",
            description="Press a single key (e.g. 'enter', 'tab', 'escape') or hotkey (e.g. 'ctrl+l').",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "key": types.Schema(type=types.Type.STRING, description="Key name or '+'-joined hotkey."),
                },
                required=["key"],
            ),
        ),
        types.FunctionDeclaration(
            name="scroll",
            description="Scroll vertically (+dy scrolls up, -dy scrolls down).",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "dy": types.Schema(type=types.Type.INTEGER, description="Scroll delta (+ up, - down)."),
                },
                required=["dy"],
            ),
        ),
        types.FunctionDeclaration(
            name="done",
            description="Call when the user's requested task is finished.",
            parameters=types.Schema(type=types.Type.OBJECT, properties={}),
        ),
    ]
    return [types.Tool(function_declarations=decls)]


def _function_call_to_command(
    fc: types.FunctionCall,
    frame_id: int,
    intent_version: int,
) -> Optional[Command]:
    """Convert one Gemini FunctionCall into a normalized contracts.Command."""
    name = (fc.name or "").strip()
    args = dict(fc.args or {})
    ts = now()

    if name in ("click", "double_click"):
        return Command(
            kind=name,
            args={"x": _clamp_coord(args.get("x", 500)), "y": _clamp_coord(args.get("y", 500))},
            frame_id=frame_id,
            intent_version=intent_version,
            created_ts=ts,
        )
    if name in ("type_text", "type"):
        return Command(
            kind="type",
            args={"text": str(args.get("text", ""))},
            frame_id=frame_id,
            intent_version=intent_version,
            created_ts=ts,
        )
    if name in ("press_key", "key"):
        raw_key = args.get("key") if "key" in args else args.get("keys")
        return Command(
            kind="key",
            args={"keys": _parse_keys(raw_key)},
            frame_id=frame_id,
            intent_version=intent_version,
            created_ts=ts,
        )
    if name == "scroll":
        raw_dy = args.get("dy", args.get("amount", 0))
        try:
            amount = int(round(float(raw_dy)))
        except (TypeError, ValueError):
            amount = 0
        return Command(
            kind="scroll",
            args={
                "x": _clamp_coord(args.get("x", 500)),
                "y": _clamp_coord(args.get("y", 500)),
                "amount": amount,
            },
            frame_id=frame_id,
            intent_version=intent_version,
            created_ts=ts,
        )
    if name == "done":
        return Command(
            kind="done",
            args={},
            frame_id=frame_id,
            intent_version=intent_version,
            created_ts=ts,
        )
    return None


class ModelClient:
    """Gemini client supporting persistent Live streaming and baseline single-shot."""

    def __init__(
        self,
        metrics: Optional[Metrics] = None,
        live_model: Optional[str] = None,
        baseline_model: Optional[str] = None,
        api_key: Optional[str] = None,
    ) -> None:
        load_dotenv()
        self.metrics = metrics
        self.live_model = _pick_model(live_model, "LIVE_MODEL", DEFAULT_LIVE_MODEL)
        self.baseline_model = _pick_model(baseline_model, "BASELINE_MODEL", DEFAULT_BASELINE_MODEL)

        key = (api_key or os.getenv("GEMINI_API_KEY", "")).strip()
        if not key or key == "your_key_here":
            raise RuntimeError("GEMINI_API_KEY is missing or placeholder in environment/.env")

        self._client = genai.Client(api_key=key, http_options={"api_version": "v1beta"})
        self._tools = _build_tools()

        # Persistent Live session state (protected by _session_lock across turns)
        self._session_lock = asyncio.Lock()
        self._session_cm: Any = None
        self._session: Any = None
        self._should_reconnect = False
        self._live_use_thinking = True
        self._live_modalities = ["AUDIO"]
        self._baseline_use_thinking = True

    def _log(self, event: str, **fields) -> None:
        if self.metrics is not None:
            with contextlib.suppress(ValueError):
                self.metrics.log(event, **fields)

    def _build_live_config(self) -> types.LiveConnectConfig:
        kwargs: dict[str, Any] = {
            "response_modalities": self._live_modalities,
            "tools": self._tools,
            "system_instruction": SYSTEM_INSTRUCTION,
            "media_resolution": types.MediaResolution.MEDIA_RESOLUTION_LOW,
            "temperature": 0.0,
        }
        if self._live_use_thinking:
            kwargs["thinking_config"] = types.ThinkingConfig(
                thinking_level=types.ThinkingLevel.MINIMAL
            )
        return types.LiveConnectConfig(**kwargs)

    async def _close_live_session(self) -> None:
        cm, self._session_cm, self._session = self._session_cm, None, None
        self._should_reconnect = False
        if cm is not None:
            with contextlib.suppress(Exception):
                await cm.__aexit__(None, None, None)

    async def _ensure_connected(self) -> None:
        """Open (or reuse) the persistent Gemini Live WebSocket session. Caller holds _session_lock."""
        if self._session is not None and not self._should_reconnect:
            return
        await self._close_live_session()

        # Try fastest config first; adapt automatically if a model rejects thinking/modality.
        for attempt in range(4):
            config = self._build_live_config()
            cm = self._client.aio.live.connect(model=self.live_model, config=config)
            try:
                session = await cm.__aenter__()
                self._session_cm = cm
                self._session = session
                self._should_reconnect = False
                self._log("live_connected", model=self.live_model, modalities=self._live_modalities)
                return
            except Exception as exc:
                with contextlib.suppress(Exception):
                    await cm.__aexit__(type(exc), exc, exc.__traceback__)
                msg = str(exc)
                if self._live_use_thinking and ("Thinking" in msg or "thinking" in msg or "1007" in msg):
                    self._live_use_thinking = False
                    continue
                if self._live_modalities == ["AUDIO"] and ("modalities" in msg or "1007" in msg):
                    self._live_modalities = ["TEXT"]
                    continue
                if attempt == 3:
                    raise
                await asyncio.sleep(0.2)

    async def connect(self) -> None:
        """Open (or reuse) the persistent Gemini Live WebSocket session safely."""
        async with self._session_lock:
            await self._ensure_connected()

    async def reset_session(self) -> None:
        """Drop the current Live session so the next turn opens a clean one."""
        async with self._session_lock:
            await self._close_live_session()

    async def close(self) -> None:
        """Close the persistent Live session cleanly."""
        await self.reset_session()

    async def stream(
        self,
        frame: Frame,
        intent: Union[Intent, str],
    ) -> AsyncIterator[Command]:
        """Send frame + intent over the persistent Live session and yield Commands live."""
        intent_text = intent.text if isinstance(intent, Intent) else str(intent)
        intent_version = intent.version if isinstance(intent, Intent) else 0

        async with self._session_lock:
            for attempt in range(2):
                await self._ensure_connected()
                session = self._session
                first_token_logged = False
                turn_finished = False
                yielded_any = False

                try:
                    self._log(
                        "model_request_sent",
                        mode="live_stream",
                        model=self.live_model,
                        frame_id=frame.id,
                        intent_version=intent_version,
                        intent_text=intent_text,
                    )
                    await session.send_client_content(
                        turns=types.Content(
                            role="user",
                            parts=[
                                types.Part.from_bytes(data=frame.jpeg, mime_type="image/jpeg"),
                                types.Part.from_text(text=f"Instruction: {intent_text}"),
                            ],
                        ),
                        turn_complete=True,
                    )

                    async for msg in session.receive():
                        if msg.go_away is not None:
                            self._should_reconnect = True

                        if msg.tool_call and msg.tool_call.function_calls:
                            if not first_token_logged:
                                self._log(
                                    "model_first_token",
                                    mode="live_stream",
                                    model=self.live_model,
                                    frame_id=frame.id,
                                    intent_version=intent_version,
                                )
                                first_token_logged = True

                            responses: list[types.FunctionResponse] = []
                            for fc in msg.tool_call.function_calls:
                                cmd = _function_call_to_command(fc, frame.id, intent_version)
                                if cmd is not None:
                                    self._log(
                                        "command_parsed",
                                        mode="live_stream",
                                        kind=cmd.kind,
                                        args=cmd.args,
                                        frame_id=frame.id,
                                        intent_version=intent_version,
                                    )
                                    yielded_any = True
                                    yield cmd
                                responses.append(
                                    types.FunctionResponse(
                                        id=fc.id,
                                        name=fc.name,
                                        response={"status": "dispatched"},
                                    )
                                )
                            # Acknowledge tool calls immediately so the server can emit the next step.
                            await session.send_tool_response(function_responses=responses)

                        sc = msg.server_content
                        if sc is not None:
                            if sc.model_turn and not first_token_logged:
                                self._log(
                                    "model_first_token",
                                    mode="live_stream",
                                    model=self.live_model,
                                    frame_id=frame.id,
                                    intent_version=intent_version,
                                )
                                first_token_logged = True
                            if sc.turn_complete or sc.interrupted:
                                turn_finished = True

                    turn_finished = True
                    return

                except asyncio.CancelledError:
                    # Mid-turn cancel leaves server output unconsumed; reconnect next turn.
                    if not turn_finished:
                        self._should_reconnect = True
                    raise
                except Exception as exc:
                    self._log(
                        "live_stream_error",
                        model=self.live_model,
                        attempt=attempt,
                        error=str(exc)[:200],
                    )
                    await self._close_live_session()
                    if yielded_any or attempt == 1:
                        raise
                finally:
                    # If caller exited the async generator early (e.g. break), reset dirty session.
                    if not turn_finished:
                        self._should_reconnect = True

    async def decide_once(
        self,
        frame: Frame,
        intent_text: str,
        intent_version: int = 0,
    ) -> list[Command]:
        """Non-streaming single-shot call used ONLY by the sequential baseline."""
        self._log(
            "model_request_sent",
            mode="baseline_once",
            model=self.baseline_model,
            frame_id=frame.id,
            intent_version=intent_version,
            intent_text=intent_text,
        )

        contents = [
            types.Part.from_bytes(data=frame.jpeg, mime_type="image/jpeg"),
            types.Part.from_text(text=f"Instruction: {intent_text}"),
        ]

        response = None
        for _ in range(3):
            kwargs: dict[str, Any] = {
                "system_instruction": SYSTEM_INSTRUCTION,
                "tools": self._tools,
                "tool_config": types.ToolConfig(
                    function_calling_config=types.FunctionCallingConfig(
                        mode=types.FunctionCallingConfigMode.ANY
                    )
                ),
                "media_resolution": types.MediaResolution.MEDIA_RESOLUTION_LOW,
                "temperature": 0.0,
            }
            if self._baseline_use_thinking:
                kwargs["thinking_config"] = types.ThinkingConfig(
                    thinking_level=types.ThinkingLevel.MINIMAL
                )
            try:
                response = await self._client.aio.models.generate_content(
                    model=self.baseline_model,
                    contents=contents,
                    config=types.GenerateContentConfig(**kwargs),
                )
                break
            except Exception as exc:
                msg = str(exc)
                if self.baseline_model != DEFAULT_BASELINE_MODEL and (
                    "bidiGenerateContent" in msg or "404" in msg or "NOT_FOUND" in msg
                ):
                    self._log(
                        "baseline_model_fallback",
                        from_model=self.baseline_model,
                        to_model=DEFAULT_BASELINE_MODEL,
                    )
                    self.baseline_model = DEFAULT_BASELINE_MODEL
                    continue
                if self._baseline_use_thinking and ("Thinking" in msg or "thinking" in msg):
                    self._baseline_use_thinking = False
                    continue
                raise

        self._log(
            "model_first_token",
            mode="baseline_once",
            model=self.baseline_model,
            frame_id=frame.id,
            intent_version=intent_version,
        )

        commands: list[Command] = []
        for fc in (response.function_calls or []) if response is not None else []:
            cmd = _function_call_to_command(fc, frame.id, intent_version)
            if cmd is not None:
                self._log(
                    "command_parsed",
                    mode="baseline_once",
                    kind=cmd.kind,
                    args=cmd.args,
                    frame_id=frame.id,
                    intent_version=intent_version,
                )
                commands.append(cmd)
        return commands


async def _selftest() -> None:
    """Standalone smoke test for ModelClient (stream + decide_once)."""
    import io
    import tempfile
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (640, 360), (245, 245, 245))
    draw = ImageDraw.Draw(img)
    draw.rectangle([120, 40, 520, 76], fill=(255, 255, 255), outline=(100, 100, 100), width=2)
    draw.text((135, 52), "Search...", fill=(120, 120, 120))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=60)

    metrics = Metrics(run="model_selftest", log_dir=tempfile.gettempdir())
    client = ModelClient(metrics=metrics)
    try:
        await client.connect()
        frame = Frame(
            id=1,
            ts=now(),
            jpeg=buf.getvalue(),
            width=640,
            height=360,
            screen_w=1920,
            screen_h=1080,
            changed_ratio=1.0,
        )
        intent = Intent(text="Click the search bar and type cats", version=1, final=True, ts=now())

        t0 = now()
        streamed = [cmd async for cmd in client.stream(frame, intent)]
        print(f"stream() turn 1 ({(now()-t0)*1000:.0f}ms):", streamed)

        frame2 = Frame(
            id=2,
            ts=now(),
            jpeg=buf.getvalue(),
            width=640,
            height=360,
            screen_w=1920,
            screen_h=1080,
            changed_ratio=0.2,
        )
        intent2 = Intent(text="Press enter", version=2, final=True, ts=now())
        t1 = now()
        streamed2 = [cmd async for cmd in client.stream(frame2, intent2)]
        print(f"stream() turn 2 reused ({(now()-t1)*1000:.0f}ms):", streamed2)

        t2 = now()
        batch = await client.decide_once(frame, "Click the search bar", intent_version=1)
        print(f"decide_once() ({(now()-t2)*1000:.0f}ms):", batch)
    finally:
        await client.close()
        metrics.close()


if __name__ == "__main__":
    asyncio.run(_selftest())
