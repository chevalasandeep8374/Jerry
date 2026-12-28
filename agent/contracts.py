"""Shared types for every part of the agent. FROZEN — see CONTRACT.md.

Clock rule: every timestamp in this project (Frame.ts, Intent.ts, Command.created_ts,
and the "t" field in log lines) comes from time.perf_counter(), so they can be
subtracted from each other to get latencies. Use contracts.now().
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Generic, Optional, TypeVar

T = TypeVar("T")

COMMAND_KINDS = {"click", "double_click", "type", "key", "scroll", "done"}

# Event names logged with Metrics.log() (see CONTRACT.md). Latencies are differences of "t".
EVENTS = (
    "speech_end", "frame_captured", "model_request_sent", "model_first_token",
    "command_parsed", "command_executed", "command_dropped_stale", "intent_changed",
    "cancelled",
    "audio_end",    # the last VOICED audio chunk was captured (what the user feels as "I stopped")
    "model_usage",  # once per model turn: input_tokens, output_tokens, cached_tokens (ints)
)
MODEL_USAGE_FIELDS = ("input_tokens", "output_tokens", "cached_tokens")


def now() -> float:
    """The one clock used everywhere (seconds, monotonic)."""
    return time.perf_counter()


@dataclass
class Frame:
    id: int               # increases by 1 for every frame SENT forward (== LatestSlot.seq)
    ts: float             # capture time, now()
    jpeg: bytes           # downscaled JPEG bytes
    width: int            # JPEG width in pixels
    height: int           # JPEG height in pixels
    screen_w: int         # real screen width in pixels
    screen_h: int         # real screen height in pixels
    changed_ratio: float  # 0..1, how much changed vs the previous sent frame


@dataclass
class Intent:
    text: str     # what the user said (may be a partial transcript)
    version: int  # increases when the user's intent changes (new/changed request)
    final: bool   # True when the user finished speaking
    ts: float     # now()


_version_lock = threading.Lock()
_last_version = 0


def new_version(at_least: int = 0) -> int:
    """The next intent version, never used before. listen, the planner (agent/core/task.py)
    and typed instructions all take theirs from here, so versions only go up: execute and
    infer treat a smaller version as old (and listen starts again on every "Hey Jerry")."""
    global _last_version
    with _version_lock:
        _last_version = max(_last_version + 1, at_least)
        return _last_version


@dataclass
class Command:
    """One UI action. Coordinates are NORMALIZED 0-1000 on x and y.

    kind / args:
      click, double_click: {"x": int, "y": int}
      type:                {"text": str}
      key:                 {"keys": ["ctrl", "l"]}  (one key = press, several = hotkey)
      scroll:              {"x": int, "y": int, "amount": int}  (+ up, - down)
      done:                {}  (task finished)
    """
    kind: str
    args: dict
    frame_id: int         # id of the Frame the model looked at
    intent_version: int   # Intent.version this command was made for
    created_ts: float     # now() when the command was parsed


class LatestSlot(Generic[T]):
    """Size-1 async holder: always holds only the NEWEST value.

    put() replaces the old value (old values are dropped, never queued).
    Every put() increases `seq` by 1. get_newer(than_id) waits until
    seq > than_id and returns the newest value.

    Usage:
        seen = 0
        while True:
            value = await slot.get_newer(seen)
            seen = slot.seq
    For frames, Frame.id equals slot.seq, so get_newer(frame.id) also works.
    """

    def __init__(self) -> None:
        self._value: Optional[T] = None
        self.seq: int = 0
        self._event = asyncio.Event()

    def put(self, value: T) -> None:
        """Replace the value and wake every waiter. Not async, no await needed.

        Call it from the event loop thread. From another thread (e.g. a mic
        callback) use: loop.call_soon_threadsafe(slot.put, value)
        """
        self._value = value
        self.seq += 1
        self._event.set()             # wake everyone waiting right now
        self._event = asyncio.Event()  # fresh event for the next put

    def get(self) -> Optional[T]:
        """The newest value right now (None if nothing was put yet)."""
        return self._value

    async def get_newer(self, than_id: int) -> T:
        """Wait until something newer than `than_id` was put, then return it."""
        while self.seq <= than_id:
            await self._event.wait()
        return self._value  # type: ignore[return-value]


# ---------- what is written to disk: no secrets in the log files ----------

_CARD = re.compile(r"(?<![\d-])(?:\d[ -]?){12,18}\d(?![\d-])")


def _luhn(digits: str) -> bool:
    total = 0
    for i, d in enumerate(reversed(digits)):
        n = int(d) * (2 if i % 2 else 1)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


def _mask_cards(value):
    """Every card number in a logged string becomes "[card number]" (also in what the user said)."""
    if isinstance(value, str):
        return _CARD.sub(lambda m: "[card number]" if _luhn(re.sub(r"[ -]", "", m[0])) else m[0], value)
    if isinstance(value, dict):
        return {k: _mask_cards(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_mask_cards(v) for v in value]
    return value


def _for_disk(event: str, fields: dict) -> dict:
    """The fields as they go into the file. Text the model wants to TYPE is written only once the
    guard let it be typed (command_executed): before that (command_parsed, command_blocked ...) it
    may be a password typed into a password field, so only its length is kept."""
    args = fields.get("args")
    if event != "command_executed" and isinstance(args, dict) and isinstance(args.get("text"), str) \
            and fields.get("kind", "type") == "type":
        fields = {**fields, "args": {**args, "text": f"[{len(args['text'])} characters]"}}
    return _mask_cards(fields)


class Metrics:
    """Appends one JSON object per line to bench/logs/<run>.jsonl.

    Each line: {"t": perf_counter, "event": name, ...fields}. Thread-safe.
    """

    def __init__(self, run: Optional[str] = None, log_dir: str = "bench/logs") -> None:
        self.run = run or time.strftime("run_%Y%m%d_%H%M%S")
        os.makedirs(log_dir, exist_ok=True)
        self.path = os.path.join(log_dir, f"{self.run}.jsonl")
        self._file = open(self.path, "a", encoding="utf-8")
        self._lock = threading.Lock()
        self._subscribers: list = []

    def subscribe(self, fn) -> None:
        """Call fn(t, event, fields) for every event, e.g. to feed a user interface.

        fn runs in the thread that logs, often the agent's event loop: it must only
        store the event and return. It must never wait.
        """
        self._subscribers.append(fn)

    def log(self, event: str, **fields) -> None:
        self.log_at(now(), event, **fields)

    def log_at(self, t: float, event: str, **fields) -> None:
        """Log an event that happened earlier, at perf_counter time t (e.g. audio_end)."""
        line = {"t": t, "event": event, **_for_disk(event, fields)}
        text = json.dumps(line, default=str)
        with self._lock:
            self._file.write(text + "\n")
            self._file.flush()
        for fn in self._subscribers:
            fn(t, event, fields)

    def close(self) -> None:
        with self._lock:
            self._file.close()


@dataclass
class SharedState:
    latest_frame: LatestSlot[Frame] = field(default_factory=LatestSlot)
    intent: LatestSlot[Intent] = field(default_factory=LatestSlot)
    actions: "asyncio.Queue[Command]" = field(default_factory=asyncio.Queue)
    state_changed: asyncio.Event = field(default_factory=asyncio.Event)
    generation: int = 0  # increase it to cancel all in-flight work
    metrics: Metrics = field(default_factory=Metrics)

    def cancel_all(self, reason: str = "") -> None:
        """Bump the generation and empty the action queue."""
        self.generation += 1
        while not self.actions.empty():
            self.actions.get_nowait()
        self.metrics.log("cancelled", generation=self.generation, reason=reason)
