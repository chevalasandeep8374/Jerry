"""Infer loop: lowest-latency decision loop with interrupts, cost control, and speculative start.

Reads only the NEWEST Frame and Intent from SharedState (never a backlog):
  1. Waits for state.state_changed, then clears it.
  2. Interrupts any in-flight stream immediately when Intent changes.
  3. Debounces bursts of partial transcripts (~200 ms) and skips wasted calls
     (empty intent, done() already emitted, or tiny screen change on same intent).
  4. Optionally starts inference speculatively on complete-looking partial
     transcripts (SPECULATIVE_START=1) and confirms or cancels on final.
  5. Pushes each streamed Command into state.actions the moment it arrives.
"""
from __future__ import annotations

import asyncio
import collections
import contextlib
import inspect
import io
import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Optional

from agent.brain._text import (
    allows_type_text,
    is_non_repeatable_click_intent,
    is_single_target_non_repeatable_click,
    looks_complete_instruction,
    normalize_text,
    same_intent_meaning,
)
from agent.contracts import Command, Frame, Intent, SharedState, now
from agent.core import memory

DEFAULT_DEBOUNCE_MS = float(os.getenv("INFER_DEBOUNCE_MS", "160"))
MIN_FRAME_CHANGE = float(os.getenv("MIN_FRAME_CHANGE", "0.02"))
MAX_STEPS_PER_INTENT = int(os.getenv("MAX_STEPS_PER_INTENT", "8"))
SAME_INTENT_COOLDOWN_S = float(os.getenv("SAME_INTENT_COOLDOWN_S", "0.25"))
DUPLICATE_CLICK_RADIUS = int(os.getenv("DUPLICATE_CLICK_RADIUS", "20"))
NON_REPEATABLE_CLICK_RADIUS = int(os.getenv("NON_REPEATABLE_CLICK_RADIUS", "140"))
SAME_INPUT_BAR_DX = int(os.getenv("SAME_INPUT_BAR_DX", "250"))
SAME_INPUT_BAR_DY = int(os.getenv("SAME_INPUT_BAR_DY", "35"))
RETRY_RECHECK_TIMEOUT_S = float(os.getenv("RETRY_RECHECK_TIMEOUT_S", "0.10"))
IDLE_PREFILL_SETTLE_S = float(os.getenv("IDLE_PREFILL_SETTLE_S", "0.35"))
IDLE_PREFILL_COOLDOWN_S = float(os.getenv("IDLE_PREFILL_COOLDOWN_S", "4.0"))
SPECULATIVE_START = os.getenv("SPECULATIVE_START", "1") == "1"
FRAME_PREFILL = os.getenv("FRAME_PREFILL", "1") == "1"
VERIFY_DONE = os.getenv("VERIFY_DONE", "1") == "1"
RESET_BETWEEN_TASKS = os.getenv("LIVE_RESET_BETWEEN_TASKS", "1") == "1"
MAX_NO_CHANGE_RETRIES = int(os.getenv("MAX_NO_CHANGE_RETRIES", "2"))
NO_CHANGE_MIN_WAIT_S = float(os.getenv("NO_CHANGE_MIN_WAIT_S", "0.85"))
_VERIFY_DONE_PROMPT = (
    "Is the task complete? If not, continue. "
    "Inspect the screenshot carefully: if all requested parts are already visible on screen, "
    "call ONLY done(). Otherwise perform ONLY the remaining steps (if a click missed a target "
    "like a checkbox, adjust aim directly onto the square box/control center; do NOT re-type "
    "text already filled in a field) and then call done()."
)

def _normalize_text(text: str) -> str:
    return normalize_text(text)


def _same_intent(a: str, b: str) -> bool:
    return same_intent_meaning(a, b)


def _safe_log(state: SharedState, event: str, **fields: Any) -> None:
    with contextlib.suppress(ValueError):
        state.metrics.log(event, **fields)


def _request_fresh_frame() -> None:
    """Ask observe.py to forward the next capture even if pixel delta is < 1%."""
    with contextlib.suppress(Exception):
        from agent.core import observe
        observe.request_frame()


def _read_metrics_tail(metrics_path: Optional[str], max_bytes: int = 8192) -> list[dict[str, Any]]:
    """Return parsed JSONL records from the tail of `metrics_path`, newest first."""
    if not metrics_path:
        return []
    try:
        with open(metrics_path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - max_bytes), os.SEEK_SET)
            tail = f.read().decode("utf-8", errors="ignore")
    except OSError:
        return []
    records: list[dict[str, Any]] = []
    for line in reversed(tail.splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return records


def _latest_blocked_click(
    metrics_path: Optional[str],
    intent_version: int,
    after_ts: float,
) -> Optional[tuple[float, int, int, str]]:
    """Read tail of public Metrics JSONL to find any recent blocked taskbar or overlay click."""
    for rec in _read_metrics_tail(metrics_path):
        ts = float(rec.get("t", 0.0) or 0.0)
        if ts <= after_ts:
            break
        if rec.get("event") != "command_blocked":
            continue
        reason = rec.get("reason")
        if reason not in ("outside_work_area", "overlay"):
            continue
        rec_ver = rec.get("intent_version")
        if rec_ver is not None and rec_ver != intent_version:
            continue
        args = rec.get("args") or {}
        if "x" in args and "y" in args:
            return ts, int(args["x"]), int(args["y"]), str(reason)
    return None


def _last_click_was_dry_run(metrics_path: Optional[str], intent_version: int) -> bool:
    """Return True if execute.py logged dry_run=True for the most recent click on this intent."""
    for rec in _read_metrics_tail(metrics_path):
        if rec.get("event") != "command_executed":
            continue
        rec_ver = rec.get("intent_version")
        if rec_ver is not None and rec_ver != intent_version:
            continue
        if rec.get("kind") in ("click", "double_click"):
            return bool(rec.get("dry_run"))
    return False


def _frames_visually_changed(pre_frame: Optional[Frame], post_frame: Optional[Frame]) -> bool:
    """Check whether a click produced a real visual change (beyond coarse 64x36 diff).

    Ignores the bottom 6% taskbar strip so OS clock/cursor flicker does not fake a UI change,
    while still detecting subtle text/banner updates (e.g. ~60-90px #feedback diffs).
    """
    if pre_frame is None or post_frame is None:
        return True
    if post_frame.id <= pre_frame.id:
        return False
    if post_frame.changed_ratio >= 0.015:
        return True
    if pre_frame.jpeg == post_frame.jpeg:
        return False
    try:
        import numpy as np
        from PIL import Image

        with Image.open(io.BytesIO(pre_frame.jpeg)) as img_a, Image.open(
            io.BytesIO(post_frame.jpeg)
        ) as img_b:
            gray_a = img_a.convert("L")
            gray_b = img_b.convert("L")
            if gray_a.size != gray_b.size:
                return True
            arr_a = np.asarray(gray_a, dtype=np.int16)
            arr_b = np.asarray(gray_b, dtype=np.int16)
        usable_h = max(1, int(arr_a.shape[0] * 0.94))
        diff = np.abs(arr_a[:usable_h, :] - arr_b[:usable_h, :])
        return int((diff > 18).sum()) >= 25
    except Exception:
        return pre_frame.jpeg != post_frame.jpeg or post_frame.changed_ratio > 0.0


def _make_default_client(state: SharedState) -> Any:
    if os.getenv("MOCK_MODEL") == "1":
        from agent.brain.mock_model import MockModelClient
        return MockModelClient(metrics=state.metrics)
    from agent.brain.model import ModelClient
    return ModelClient(metrics=state.metrics)


@dataclass
class _ActiveRun:
    """Tracks one in-flight client.stream() task and optional speculative buffer."""

    intent: Intent
    frame: Frame
    generation: int
    speculative: bool
    confirmed_version: Optional[int] = None
    buffer: list[Command] = field(default_factory=list)
    saw_done: bool = False
    saw_scroll: bool = False
    hold_done: bool = False
    pending_done_cmd: Optional[Command] = None
    deferred_done_cmd: Optional[Command] = None
    scroll_queued_ts: float = 0.0
    pre_scroll_frame_id: int = 0
    block_actions: bool = False
    allow_type: bool = True
    emitted_action: bool = False
    blocked_click_points: tuple[tuple[int, int], ...] = ()
    emitted_click_points: Optional[list[tuple[int, int]]] = None
    plan_aborted_on_block: bool = False
    is_no_change_check: bool = False
    non_repeatable_click: bool = False
    single_target_non_repeatable: bool = False
    forbid_further_clicks: bool = False
    non_repeatable_last_point: Optional[tuple[int, int]] = None
    recheck_changed_fn: Optional[Any] = None
    retry_rechecked: bool = False
    retry_aborted_changed: bool = False
    blocked_typed_texts: tuple[str, ...] = ()
    blocked_key_combos: tuple[tuple[str, ...], ...] = ()
    typed_already_submitted: bool = False
    pre_type_click_points: tuple[tuple[int, int], ...] = ()
    block_same_row_clicks: bool = False
    single_type_only: bool = True
    allow_repeat_explicit: bool = False
    emitted_typed_texts: Optional[list[str]] = None
    emitted_key_combos: Optional[list[tuple[str, ...]]] = None
    emitted_enter_after_type: bool = False
    pre_type_clicks_cur: Optional[list[tuple[int, int]]] = None
    last_click_pt_cur: Optional[tuple[int, int]] = None
    last_click_ts: float = 0.0
    last_emitted: Optional[tuple[str, Any]] = None  # (kind, point) of the last command queued in this plan
    context_note: Optional[str] = None
    task: Optional[asyncio.Task] = None


async def _watch_intent_slot(state: SharedState) -> None:
    """Ensure external Intent puts (e.g. main.py typed_listen) also set state_changed."""
    seen = state.intent.seq
    while True:
        await state.intent.get_newer(seen)
        seen = state.intent.seq
        state.state_changed.set()


_POST_TYPE_ACTION_RE = re.compile(
    r"\b(?:"
    r"(?:and|then)\s+(?:click|open|play|select|press|scroll|check|tick)\b"
    r"|(?:click|open|play|select)\s+(?:the\s+|on\s+)?(?:first|second|third|top|result|video|link|item)\b"
    r")",
    re.IGNORECASE,
)
_MULTI_TYPE_FIELDS_RE = re.compile(
    r"(?:\bfirst\s+name\b.*\blast\s+name\b|\band\s+(?:type|enter|fill|write)\b)",
    re.IGNORECASE,
)


def _has_post_type_action(text: str) -> bool:
    return bool(_POST_TYPE_ACTION_RE.search(text or ""))


def _looks_multi_type_fields(text: str) -> bool:
    return bool(_MULTI_TYPE_FIELDS_RE.search(text or ""))


_KEY_ALIAS = {
    "lalt": "alt",
    "ralt": "alt",
    "alt_l": "alt",
    "alt_r": "alt",
    "left_alt": "alt",
    "right_alt": "alt",
    "option": "alt",
    "windows": "win",
    "lwin": "win",
    "rwin": "win",
    "winleft": "win",
    "winright": "win",
    "super": "win",
    "super_l": "win",
    "super_r": "win",
    "meta": "win",
    "meta_l": "win",
    "meta_r": "win",
    "cmd": "win",
    "command": "win",
}
_DANGEROUS_HOTKEYS = (frozenset({"alt", "f4"}), frozenset({"win", "r"}))


def _normalize_keys(cmd: Command) -> list[str]:
    keys = cmd.args.get("keys")
    if isinstance(keys, str):
        keys = keys.split("+")
    if not isinstance(keys, (list, tuple)):
        return []
    return [str(k).strip().lower() for k in keys if str(k).strip()]


def _canonical_key_combo(keys_norm: list[str]) -> tuple[str, ...]:
    return tuple("enter" if k == "return" else _KEY_ALIAS.get(k, k) for k in keys_norm)


def _is_dangerous_hotkey(keys_norm: list[str]) -> bool:
    """True for hotkeys the model must never emit (alt+f4, win+r)."""
    return frozenset(_canonical_key_combo(keys_norm)) in _DANGEROUS_HOTKEYS


def _allows_repeat_click(text: str) -> bool:
    """Allow repeated identical clicks only when explicitly asked and NEVER for non-repeatable targets."""
    if is_non_repeatable_click_intent(text):
        return False
    words = " ".join(text.lower().replace(".", " ").replace(",", " ").split())
    padded = f" {words} "
    return any(
        tok in padded
        for tok in (" twice ", " two times ", " 2 times ", " three times ", " 3 times ")
    )


def _record_click_point(run_ctx: _ActiveRun, cmd: Command) -> None:
    """Track click/double_click coordinates actually queued for execution."""
    if cmd.kind not in ("click", "double_click"):
        return
    x = cmd.args.get("x")
    y = cmd.args.get("y")
    if not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
        return
    pt = (int(round(x)), int(round(y)))
    run_ctx.last_click_pt_cur = pt
    run_ctx.last_click_ts = now()
    if run_ctx.emitted_click_points is None:
        run_ctx.emitted_click_points = []
    run_ctx.emitted_click_points.append(pt)


def _record_last(run_ctx: _ActiveRun, cmd: Command) -> None:
    """What the plan queued last: a click at the same place right after it is the model repeating itself."""
    x, y = cmd.args.get("x"), cmd.args.get("y")
    point = (float(x), float(y)) if isinstance(x, (int, float)) and isinstance(y, (int, float)) else None
    run_ctx.last_emitted = (cmd.kind, point)


def _record_typed_action(run_ctx: _ActiveRun, cmd: Command) -> None:
    """Track typed strings and post-type Enter keys so follow-up frames never re-type/re-submit."""
    if cmd.kind == "type":
        norm_t = normalize_text(str(cmd.args.get("text", "")))
        if norm_t:
            if run_ctx.emitted_typed_texts is None:
                run_ctx.emitted_typed_texts = []
            run_ctx.emitted_typed_texts.append(norm_t)
            if not run_ctx.allow_repeat_explicit and norm_t not in run_ctx.blocked_typed_texts:
                run_ctx.blocked_typed_texts = run_ctx.blocked_typed_texts + (norm_t,)
        if run_ctx.last_click_pt_cur is not None:
            if run_ctx.pre_type_clicks_cur is None:
                run_ctx.pre_type_clicks_cur = []
            run_ctx.pre_type_clicks_cur.append(run_ctx.last_click_pt_cur)
            if (
                not run_ctx.allow_repeat_explicit
                and run_ctx.last_click_pt_cur not in run_ctx.pre_type_click_points
            ):
                run_ctx.pre_type_click_points = run_ctx.pre_type_click_points + (
                    run_ctx.last_click_pt_cur,
                )
    elif cmd.kind == "key":
        keys_norm = _normalize_keys(cmd)
        combo = _canonical_key_combo(keys_norm)
        if combo:
            if run_ctx.emitted_key_combos is None:
                run_ctx.emitted_key_combos = []
            if combo not in run_ctx.emitted_key_combos:
                run_ctx.emitted_key_combos.append(combo)
        if keys_norm in (["enter"], ["return"]) and (
            run_ctx.emitted_typed_texts or run_ctx.blocked_typed_texts
        ):
            run_ctx.emitted_enter_after_type = True
            if not run_ctx.allow_repeat_explicit:
                run_ctx.typed_already_submitted = True
                if run_ctx.pre_type_click_points and not _has_post_type_action(run_ctx.intent.text):
                    run_ctx.block_same_row_clicks = True


def _command_block_reason(run_ctx: _ActiveRun, cmd: Command) -> Optional[str]:
    """Return a block reason string if policy forbids executing cmd, else None."""
    if cmd.kind == "done":
        return None
    if run_ctx.block_actions:
        return "incomplete_instruction"
    if cmd.kind == "type" and not run_ctx.allow_type:
        return "type_not_requested"
    if cmd.kind == "type" and run_ctx.blocked_typed_texts and not run_ctx.allow_repeat_explicit:
        norm_t = normalize_text(str(cmd.args.get("text", "")))
        if norm_t and any(
            norm_t == prev
            or (run_ctx.typed_already_submitted and (norm_t in prev or prev in norm_t))
            for prev in run_ctx.blocked_typed_texts
        ):
            return "duplicate_type"
    if cmd.kind == "key":
        keys_norm = _normalize_keys(cmd)
        if _is_dangerous_hotkey(keys_norm):
            return "dangerous_hotkey"
        if not run_ctx.allow_repeat_explicit:
            combo = _canonical_key_combo(keys_norm)
            if combo and combo in run_ctx.blocked_key_combos:
                return "duplicate_key"
    if cmd.kind == "key" and run_ctx.blocked_typed_texts and not run_ctx.allow_repeat_explicit:
        keys_norm = _normalize_keys(cmd)
        if run_ctx.typed_already_submitted and keys_norm in (
            ["enter"],
            ["return"],
            ["ctrl", "a"],
            ["backspace"],
            ["delete"],
        ):
            return "duplicate_type"
        if (
            not run_ctx.emitted_typed_texts
            and run_ctx.single_type_only
            and keys_norm in (["ctrl", "a"], ["backspace"], ["delete"])
        ):
            return "duplicate_type"
    if cmd.kind in ("click", "double_click"):
        if run_ctx.forbid_further_clicks:
            return "non_repeatable_click"
        x = cmd.args.get("x")
        y = cmd.args.get("y")
        if isinstance(x, (int, float)) and isinstance(y, (int, float)):
            # The same click again, straight after itself, in ONE answer: the model repeating itself
            # (a second click undoes a tick or skips a page). "click it twice" is still allowed.
            last = run_ctx.last_emitted
            if (not run_ctx.allow_repeat_explicit and last is not None and last[0] == cmd.kind and last[1]
                    and abs(float(x) - last[1][0]) <= DUPLICATE_CLICK_RADIUS
                    and abs(float(y) - last[1][1]) <= DUPLICATE_CLICK_RADIUS):
                return "duplicate_click"
            if run_ctx.non_repeatable_click and run_ctx.non_repeatable_last_point is not None:
                lx, ly = run_ctx.non_repeatable_last_point
                if (
                    abs(float(x) - lx) <= NON_REPEATABLE_CLICK_RADIUS
                    and abs(float(y) - ly) <= NON_REPEATABLE_CLICK_RADIUS
                ):
                    return "non_repeatable_click"
            if run_ctx.block_same_row_clicks and run_ctx.pre_type_click_points:
                for px, py in run_ctx.pre_type_click_points:
                    if (
                        abs(float(x) - px) <= SAME_INPUT_BAR_DX
                        and abs(float(y) - py) <= SAME_INPUT_BAR_DY
                    ):
                        return "duplicate_type"
            for px, py in run_ctx.blocked_click_points:
                if (
                    abs(float(x) - px) <= DUPLICATE_CLICK_RADIUS
                    and abs(float(y) - py) <= DUPLICATE_CLICK_RADIUS
                ):
                    return (
                        "non_repeatable_click"
                        if run_ctx.non_repeatable_click
                        else "duplicate_click"
                    )
    return None


async def _stream_worker(
    state: SharedState,
    client: Any,
    run_ctx: _ActiveRun,
) -> None:
    """Stream Commands from client.stream() and push immediately when confirmed."""
    has_client_metrics = hasattr(client, "metrics")
    if not has_client_metrics:
        state.metrics.log(
            "model_request_sent",
            frame_id=run_ctx.frame.id,
            intent_version=run_ctx.intent.version,
        )

    first = True
    accepts_context = "context_note" in inspect.signature(client.stream).parameters
    stream_iter = (
        client.stream(run_ctx.frame, run_ctx.intent, context_note=run_ctx.context_note)
        if run_ctx.context_note and accepts_context
        else client.stream(run_ctx.frame, run_ctx.intent)
    )
    async for cmd in stream_iter:
        if not has_client_metrics:
            if first:
                state.metrics.log("model_first_token", intent_version=run_ctx.intent.version)
                first = False
            state.metrics.log("command_parsed", kind=cmd.kind, args=cmd.args)

        # Drop output if global generation moved on while awaiting the network.
        if run_ctx.generation != state.generation:
            return

        block_reason = _command_block_reason(run_ctx, cmd)
        if block_reason is not None:
            ver = run_ctx.confirmed_version if run_ctx.confirmed_version is not None else cmd.intent_version
            plan_cancelled = block_reason in (
                "type_not_requested",
                "non_repeatable_click",
                "duplicate_type",
                "duplicate_key",
                "dangerous_hotkey",
            )
            _safe_log(
                state,
                "command_blocked",
                reason=block_reason,
                kind=cmd.kind,
                args=cmd.args,
                frame_id=cmd.frame_id,
                intent_version=ver,
                plan_cancelled=plan_cancelled,
            )
            if plan_cancelled:
                # Abort the rest of this plan (e.g. trailing press_key("enter"))
                # so nothing after a blocked typing command executes.
                run_ctx.plan_aborted_on_block = True
                run_ctx.deferred_done_cmd = None
                run_ctx.pending_done_cmd = None
                run_ctx.hold_done = False
                run_ctx.saw_done = True
                _safe_log(
                    state,
                    "cancelled",
                    generation=state.generation,
                    reason=block_reason,
                    intent_version=ver,
                )
                done_cmd = Command("done", {}, cmd.frame_id, ver, now())
                if run_ctx.speculative and run_ctx.confirmed_version is None:
                    run_ctx.buffer.append(done_cmd)
                elif run_ctx.generation == state.generation:
                    await state.actions.put(done_cmd)
                return
            continue

        if run_ctx.speculative and run_ctx.confirmed_version is None:
            # Hold speculative commands until final confirms (prevents wrong clicks).
            run_ctx.buffer.append(cmd)
            if cmd.kind == "scroll":
                # Cut off guessed post-scroll actions/done() from this speculative plan.
                run_ctx.saw_scroll = True
                run_ctx.saw_done = False
                return
            if cmd.kind == "done":
                run_ctx.saw_done = True
            continue

        if run_ctx.confirmed_version is not None:
            cmd.intent_version = run_ctx.confirmed_version

        if cmd.kind == "scroll":
            # Enqueue scroll and cancel the remainder of this plan in code so we
            # always wait for the post-scroll frame before deciding the next click/done.
            cur = state.latest_frame.get()
            run_ctx.saw_scroll = True
            run_ctx.saw_done = False
            run_ctx.emitted_action = True
            run_ctx.pre_scroll_frame_id = cur.id if cur is not None else run_ctx.frame.id
            run_ctx.scroll_queued_ts = now()
            await state.actions.put(cmd)
            return

        if cmd.kind == "done":
            run_ctx.saw_done = True
            if run_ctx.hold_done:
                run_ctx.pending_done_cmd = cmd
                continue
            # Defer queueing final done() until the stream finishes (so server usage_metadata
            # is logged before --exit-on-done tears down Metrics); real actions still dispatch live.
            run_ctx.deferred_done_cmd = cmd
            continue
        if (
            run_ctx.is_no_change_check
            and not run_ctx.retry_rechecked
            and cmd.kind in ("click", "double_click")
            and run_ctx.recheck_changed_fn is not None
        ):
            run_ctx.retry_rechecked = True
            changed_now = await run_ctx.recheck_changed_fn()
            if run_ctx.generation != state.generation:
                return
            if changed_now:
                ver = (
                    run_ctx.confirmed_version
                    if run_ctx.confirmed_version is not None
                    else cmd.intent_version
                )
                latest_f = state.latest_frame.get()
                now_frame_id = latest_f.id if latest_f is not None else cmd.frame_id
                _safe_log(
                    state,
                    "retry_click_aborted_screen_changed",
                    kind=cmd.kind,
                    args=cmd.args,
                    pre_frame_id=run_ctx.frame.id,
                    now_frame_id=now_frame_id,
                    intent_version=ver,
                )
                run_ctx.retry_aborted_changed = True
                run_ctx.deferred_done_cmd = None
                run_ctx.pending_done_cmd = None
                run_ctx.hold_done = False
                run_ctx.saw_done = True
                await state.actions.put(Command("done", {}, now_frame_id, ver, now()))
                return
        run_ctx.emitted_action = True
        _record_click_point(run_ctx, cmd)
        _record_typed_action(run_ctx, cmd)
        _record_last(run_ctx, cmd)
        if cmd.kind in ("click", "double_click") and run_ctx.single_target_non_repeatable:
            run_ctx.forbid_further_clicks = True
        await state.actions.put(cmd)

    if (
        run_ctx.deferred_done_cmd is not None
        and not run_ctx.hold_done
        and not run_ctx.saw_scroll
        and run_ctx.generation == state.generation
    ):
        done_cmd = run_ctx.deferred_done_cmd
        run_ctx.deferred_done_cmd = None
        if run_ctx.confirmed_version is not None:
            done_cmd.intent_version = run_ctx.confirmed_version
        await state.actions.put(done_cmd)
    elif (
        run_ctx.block_actions
        and not run_ctx.saw_done
        and run_ctx.generation == state.generation
    ):
        run_ctx.saw_done = True
        await state.actions.put(
            Command("done", {}, run_ctx.frame.id, run_ctx.intent.version, now())
        )


def _flush_confirmed_buffer(state: SharedState, run_ctx: _ActiveRun, final_intent: Intent) -> None:
    """Promote buffered speculative commands to the confirmed final intent version."""
    run_ctx.speculative = False
    run_ctx.confirmed_version = final_intent.version
    if run_ctx.generation != state.generation:
        run_ctx.buffer.clear()
        return
    refresh_ts = now()
    cur = state.latest_frame.get()
    stream_still_active = run_ctx.task is not None and not run_ctx.task.done()
    for cmd in run_ctx.buffer:
        cmd.intent_version = final_intent.version
        cmd.created_ts = refresh_ts
        block_reason = _command_block_reason(run_ctx, cmd)
        if block_reason is not None:
            plan_cancelled = block_reason in (
                "type_not_requested",
                "non_repeatable_click",
                "duplicate_type",
                "duplicate_key",
                "dangerous_hotkey",
            )
            _safe_log(
                state,
                "command_blocked",
                reason=block_reason,
                kind=cmd.kind,
                args=cmd.args,
                frame_id=cmd.frame_id,
                intent_version=final_intent.version,
                plan_cancelled=plan_cancelled,
            )
            if plan_cancelled:
                run_ctx.plan_aborted_on_block = True
                run_ctx.deferred_done_cmd = None
                run_ctx.pending_done_cmd = None
                run_ctx.hold_done = False
                run_ctx.saw_done = True
                state.actions.put_nowait(
                    Command("done", {}, cmd.frame_id, final_intent.version, refresh_ts)
                )
                break
            continue
        if cmd.kind == "scroll":
            run_ctx.emitted_action = True
            state.actions.put_nowait(cmd)
            run_ctx.saw_scroll = True
            run_ctx.saw_done = False
            run_ctx.pending_done_cmd = None
            run_ctx.deferred_done_cmd = None
            run_ctx.pre_scroll_frame_id = cur.id if cur is not None else run_ctx.frame.id
            run_ctx.scroll_queued_ts = refresh_ts
            break
        if cmd.kind == "done":
            if run_ctx.hold_done and not run_ctx.plan_aborted_on_block:
                run_ctx.pending_done_cmd = cmd
                continue
            if stream_still_active and not run_ctx.plan_aborted_on_block:
                run_ctx.deferred_done_cmd = cmd
                continue
            state.actions.put_nowait(cmd)
            continue
        run_ctx.emitted_action = True
        _record_click_point(run_ctx, cmd)
        _record_typed_action(run_ctx, cmd)
        _record_last(run_ctx, cmd)
        if cmd.kind in ("click", "double_click") and run_ctx.single_target_non_repeatable:
            run_ctx.forbid_further_clicks = True
        state.actions.put_nowait(cmd)
    run_ctx.buffer.clear()


async def _cancel_active_run(state: SharedState, active: Optional[_ActiveRun], new_intent: Intent) -> None:
    """Cancel an in-flight stream, bump generation, empty queue, and log events."""
    if active is None:
        return
    if active.task is not None and not active.task.done():
        active.task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await active.task
    active.buffer.clear()
    state.metrics.log(
        "intent_changed",
        text=new_intent.text,
        version=new_intent.version,
        previous_version=active.intent.version,
        speculative_cancelled=active.speculative,
    )
    state.cancel_all(reason="intent_changed")


async def run(
    state: SharedState,
    client: Any = None,
    *,
    speculative_start: Optional[bool] = None,
    debounce_ms: Optional[float] = None,
    frame_prefill: Optional[bool] = None,
    verify_done: Optional[bool] = None,
    reset_between_tasks: Optional[bool] = None,
) -> None:
    """Entry point required by CONTRACT.md: low-latency infer loop."""
    if client is None:
        client = await asyncio.to_thread(_make_default_client, state)
    elif hasattr(client, "metrics") and client.metrics is None:
        client.metrics = state.metrics

    use_speculative = SPECULATIVE_START if speculative_start is None else speculative_start
    use_prefill = FRAME_PREFILL if frame_prefill is None else frame_prefill
    use_verify_done = VERIFY_DONE if verify_done is None else verify_done
    use_task_reset = RESET_BETWEEN_TASKS if reset_between_tasks is None else reset_between_tasks
    debounce_s = (DEFAULT_DEBOUNCE_MS if debounce_ms is None else debounce_ms) / 1000.0

    # Pre-warm persistent Gemini Live session in background and prefill the initial frame.
    if hasattr(client, "set_frame_getter"):
        client.set_frame_getter(state.latest_frame.get)

    async def _prewarm_and_prefill() -> None:
        await client.connect()
        if use_prefill and hasattr(client, "prefill_frame") and state.intent.get() is None:
            f = state.latest_frame.get()
            if f is not None:
                await client.prefill_frame(f)

    prewarm_task: Optional[asyncio.Task] = None
    if hasattr(client, "connect"):
        prewarm_task = asyncio.create_task(_prewarm_and_prefill())

    intent_watcher = asyncio.create_task(_watch_intent_slot(state))

    active: Optional[_ActiveRun] = None
    bg_prefill_task: Optional[asyncio.Task] = None
    bg_refresh_task: Optional[asyncio.Task] = None
    last_prefilled_id = 0
    last_standby_refresh_id = 0
    model_calls = 0
    last_intent_version = 0
    last_intent_text = ""
    last_frame_id = 0
    done_intent_version: Optional[int] = None
    last_call_generation = state.generation  # generation when we last called the model
    steps_for_intent = 0
    last_call_ts = 0.0
    spec_confirmed_version: Optional[int] = None
    waiting_scroll_after_frame_id: Optional[int] = None
    scroll_queued_ts: float = 0.0
    scroll_intent_version: int = 0
    scrolled_intent_version: Optional[int] = None
    scroll_frame_requested: bool = False
    replan_after_scroll: bool = False
    pending_verify_cmd: Optional[Command] = None
    verify_intent_version: int = 0
    verify_empty_since: float = 0.0
    verify_frame_req_id: Optional[int] = None
    verify_frame_req_ts: float = 0.0
    verified_done_version: Optional[int] = None
    verify_replan: bool = False
    had_action_intent_version: int = 0
    completed_task_exists: bool = False
    last_reported_blocked_ts: float = 0.0
    last_click_frame: Optional[Frame] = None
    click_since_verify: bool = False
    max_changed_since_click: float = 0.0
    no_change_retries: int = 0
    no_change_replan: bool = False
    last_missed_click_pt: Optional[tuple[int, int]] = None
    last_click_dispatched_ts: float = 0.0
    verify_no_change_wait_req: bool = False
    recent_frame_ts: collections.deque[float] = collections.deque(maxlen=8)
    last_seen_frame_id: int = 0
    last_idle_prefill_ts: float = 0.0
    pending_idle_prefill: Optional[tuple[Frame, bool]] = None
    idle_prefill_due_ts: float = 0.0
    last_partial_prefill_ver: int = 0

    def record_seen_frame(f: Optional[Frame]) -> None:
        nonlocal last_seen_frame_id
        if f is not None and f.id > last_seen_frame_id:
            last_seen_frame_id = f.id
            recent_frame_ts.append(now())

    def in_continuous_motion(now_ts: Optional[float] = None) -> bool:
        t_now = now() if now_ts is None else now_ts
        return len(recent_frame_ts) >= 4 and (t_now - recent_frame_ts[-4]) <= 1.2

    def observe_frame_delta(f: Optional[Frame]) -> None:
        nonlocal max_changed_since_click
        if (
            click_since_verify
            and f is not None
            and last_click_frame is not None
            and f.id > last_click_frame.id
            and f.changed_ratio > max_changed_since_click
        ):
            max_changed_since_click = f.changed_ratio

    def screen_changed_since_click(cur_frame: Optional[Frame], intent_ver: int) -> bool:
        if _last_click_was_dry_run(getattr(state.metrics, "path", None), intent_ver):
            return True
        if max_changed_since_click >= 0.015:
            return True
        return _frames_visually_changed(last_click_frame, cur_frame)

    async def recheck_screen_before_retry(intent_ver: int) -> bool:
        """Look at the screen again right before issuing a retry click."""
        cur_f = state.latest_frame.get()
        observe_frame_delta(cur_f)
        if screen_changed_since_click(cur_f, intent_ver):
            return True
        req_seq = state.latest_frame.seq
        _request_fresh_frame()
        if RETRY_RECHECK_TIMEOUT_S > 0:
            with contextlib.suppress(asyncio.TimeoutError, Exception):
                await asyncio.wait_for(
                    state.latest_frame.get_newer(req_seq),
                    timeout=RETRY_RECHECK_TIMEOUT_S,
                )
        cur_f = state.latest_frame.get()
        observe_frame_delta(cur_f)
        return screen_changed_since_click(cur_f, intent_ver)

    clicked_points_state: dict = {
        "version": None,
        "generation": state.generation,
        "points": [],
    }
    typed_state: dict = {
        "version": None,
        "generation": state.generation,
        "texts": [],
        "keys": [],
        "submitted": False,
        "pre_type_clicks": [],
    }

    def record_run_clicks(run_ctx: _ActiveRun) -> None:
        nonlocal last_click_frame, click_since_verify, max_changed_since_click, last_missed_click_pt
        nonlocal last_click_dispatched_ts, verify_no_change_wait_req
        if run_ctx.generation != state.generation:
            return
        run_ver = run_ctx.confirmed_version or run_ctx.intent.version
        if (
            run_ctx.emitted_typed_texts
            or run_ctx.emitted_key_combos
            or run_ctx.emitted_enter_after_type
            or run_ctx.pre_type_clicks_cur
        ):
            if (
                typed_state["version"] != run_ver
                or typed_state["generation"] != state.generation
            ):
                typed_state["version"] = run_ver
                typed_state["generation"] = state.generation
                typed_state["texts"] = []
                typed_state["keys"] = []
                typed_state["submitted"] = False
                typed_state["pre_type_clicks"] = []
            if run_ctx.emitted_typed_texts:
                for nt in run_ctx.emitted_typed_texts:
                    if nt not in typed_state["texts"]:
                        typed_state["texts"].append(nt)
                run_ctx.emitted_typed_texts.clear()
            if run_ctx.emitted_key_combos:
                for kc in run_ctx.emitted_key_combos:
                    if kc not in typed_state["keys"]:
                        typed_state["keys"].append(kc)
                run_ctx.emitted_key_combos.clear()
            if run_ctx.emitted_enter_after_type:
                typed_state["submitted"] = True
            if run_ctx.pre_type_clicks_cur:
                for pt in run_ctx.pre_type_clicks_cur:
                    if pt not in typed_state["pre_type_clicks"]:
                        typed_state["pre_type_clicks"].append(pt)
                run_ctx.pre_type_clicks_cur.clear()
        if run_ctx.saw_scroll:
            clicked_points_state["points"] = []
            clicked_points_state["generation"] = state.generation
            if run_ctx.emitted_click_points:
                run_ctx.emitted_click_points.clear()
            return
        if not run_ctx.emitted_click_points:
            return
        if (
            clicked_points_state["version"] != run_ver
            or clicked_points_state["generation"] != state.generation
        ):
            clicked_points_state["version"] = run_ver
            clicked_points_state["generation"] = state.generation
            clicked_points_state["points"] = []
        clicked_points_state["points"].extend(run_ctx.emitted_click_points)
        last_click_frame = run_ctx.frame
        click_since_verify = True
        last_click_dispatched_ts = run_ctx.last_click_ts or now()
        verify_no_change_wait_req = False
        cur_f = state.latest_frame.get()
        max_changed_since_click = (
            cur_f.changed_ratio
            if (cur_f is not None and run_ctx.frame is not None and cur_f.id > run_ctx.frame.id)
            else 0.0
        )
        last_missed_click_pt = run_ctx.emitted_click_points[-1]
        run_ctx.emitted_click_points.clear()

    def active_is_running() -> bool:
        return active is not None and active.task is not None and not active.task.done()

    def _launch_prefill(f: Frame, *, standby_only: bool) -> None:
        nonlocal bg_prefill_task, bg_refresh_task
        nonlocal last_prefilled_id, last_standby_refresh_id, last_idle_prefill_ts
        if standby_only:
            if bg_refresh_task is not None and not bg_refresh_task.done():
                return
            if hasattr(client, "refresh_standby"):
                last_standby_refresh_id = f.id
                last_idle_prefill_ts = now()
                bg_refresh_task = asyncio.create_task(client.refresh_standby(f))
            elif hasattr(client, "prefill_frame"):
                last_standby_refresh_id = f.id
                last_idle_prefill_ts = now()
                bg_refresh_task = asyncio.create_task(client.prefill_frame(f))
            return
        if not hasattr(client, "prefill_frame"):
            return
        if bg_prefill_task is not None and not bg_prefill_task.done():
            return
        last_prefilled_id = f.id
        last_idle_prefill_ts = now()
        bg_prefill_task = asyncio.create_task(client.prefill_frame(f))

    def schedule_bg_prefill(f: Optional[Frame]) -> None:
        if not use_prefill or f is None or f.id == last_prefilled_id:
            return
        if in_continuous_motion():
            return
        _launch_prefill(f, standby_only=False)

    def schedule_bg_refresh(f: Optional[Frame], *, bypass_cooldown: bool = False) -> None:
        nonlocal pending_idle_prefill, idle_prefill_due_ts
        if not use_prefill or f is None:
            return
        target_id = last_standby_refresh_id
        if f.id == target_id:
            return
        now_ts = now()
        if in_continuous_motion(now_ts):
            pending_idle_prefill = None
            return
        rapid_change = len(recent_frame_ts) >= 2 and (now_ts - recent_frame_ts[-2]) < 0.8
        in_cooldown = (now_ts - last_idle_prefill_ts) < IDLE_PREFILL_COOLDOWN_S
        if not bypass_cooldown and (rapid_change or in_cooldown):
            pending_idle_prefill = (f, True)
            idle_prefill_due_ts = max(
                now_ts + IDLE_PREFILL_SETTLE_S,
                last_idle_prefill_ts + IDLE_PREFILL_COOLDOWN_S,
            )
            return
        pending_idle_prefill = None
        _launch_prefill(f, standby_only=True)

    def schedule_idle_prefill(f: Optional[Frame], *, bypass_cooldown: bool = False) -> None:
        nonlocal pending_idle_prefill, idle_prefill_due_ts
        if not use_prefill or f is None or not hasattr(client, "prefill_frame"):
            return
        if f.id == last_prefilled_id:
            return
        now_ts = now()
        if in_continuous_motion(now_ts):
            pending_idle_prefill = None
            return
        rapid_change = len(recent_frame_ts) >= 2 and (now_ts - recent_frame_ts[-2]) < 0.8
        in_cooldown = (now_ts - last_idle_prefill_ts) < IDLE_PREFILL_COOLDOWN_S
        if not bypass_cooldown and (rapid_change or in_cooldown):
            pending_idle_prefill = (f, False)
            idle_prefill_due_ts = max(
                now_ts + IDLE_PREFILL_SETTLE_S,
                last_idle_prefill_ts + IDLE_PREFILL_COOLDOWN_S,
            )
            return
        pending_idle_prefill = None
        _launch_prefill(f, standby_only=False)

    def finish_active_run(run_ctx: _ActiveRun) -> None:
        nonlocal done_intent_version, waiting_scroll_after_frame_id
        nonlocal scroll_queued_ts, scroll_intent_version, scrolled_intent_version, scroll_frame_requested
        nonlocal pending_verify_cmd, verify_intent_version, verify_empty_since
        nonlocal verify_frame_req_id, verify_frame_req_ts, had_action_intent_version, completed_task_exists
        nonlocal verified_done_version, verify_replan, no_change_retries, no_change_replan
        nonlocal click_since_verify
        if run_ctx.generation != state.generation:
            return
        if run_ctx.retry_aborted_changed:
            aborted_ver = run_ctx.confirmed_version or run_ctx.intent.version
            click_since_verify = False
            no_change_retries = 0
            no_change_replan = False
            verified_done_version = aborted_ver
            done_intent_version = aborted_ver
            completed_task_exists = True
            return
        record_run_clicks(run_ctx)
        if run_ctx.saw_scroll:
            waiting_scroll_after_frame_id = run_ctx.pre_scroll_frame_id or run_ctx.frame.id
            scroll_queued_ts = run_ctx.scroll_queued_ts or now()
            scroll_intent_version = run_ctx.confirmed_version or run_ctx.intent.version
            scrolled_intent_version = scroll_intent_version
            scroll_frame_requested = False
            if hasattr(client, "invalidate_standby_before"):
                client.invalidate_standby_before(waiting_scroll_after_frame_id)
            _safe_log(
                state,
                "cancelled",
                generation=state.generation,
                reason="scroll_replan",
                after_frame_id=waiting_scroll_after_frame_id,
            )
            return
        run_ver = run_ctx.confirmed_version or run_ctx.intent.version
        if run_ctx.emitted_action:
            had_action_intent_version = run_ver
        if (
            run_ctx.is_no_change_check
            and not run_ctx.emitted_action
            and (run_ctx.pending_done_cmd is not None or run_ctx.saw_done)
        ):
            cur_f = state.latest_frame.get()
            if screen_changed_since_click(cur_f, run_ver):
                verified_done_version = run_ver
            elif no_change_retries < MAX_NO_CHANGE_RETRIES:
                no_change_retries += 1
                no_change_replan = True
                verify_replan = True
                clicked_points_state["points"] = []
                _request_fresh_frame()
                state.state_changed.set()
                _safe_log(
                    state,
                    "done_rejected_no_change",
                    intent_version=run_ver,
                    retry=no_change_retries,
                    last_click=list(last_missed_click_pt) if last_missed_click_pt else None,
                )
                return
            else:
                verified_done_version = run_ver
                _safe_log(
                    state,
                    "no_change_retries_exhausted",
                    intent_version=run_ver,
                    retries=no_change_retries,
                )
        if run_ctx.pending_done_cmd is not None:
            if verified_done_version != run_ver and (
                run_ctx.emitted_action or had_action_intent_version == run_ver
            ):
                pending_verify_cmd = run_ctx.pending_done_cmd
                verify_intent_version = run_ver
                verify_empty_since = now() if state.actions.empty() else 0.0
                verify_frame_req_id = None
                verify_frame_req_ts = 0.0
                return
            done_cmd = run_ctx.pending_done_cmd
            done_cmd.intent_version = run_ver
            state.actions.put_nowait(done_cmd)
            done_intent_version = run_ver
            completed_task_exists = True
            return
        if run_ctx.saw_done and (not run_ctx.speculative or run_ctx.confirmed_version is not None):
            done_intent_version = run_ver
            completed_task_exists = True

    def harvest_finished_active() -> None:
        nonlocal active
        if active is not None and active.task is not None and active.task.done():
            with contextlib.suppress(asyncio.CancelledError):
                exc = active.task.exception()
                if exc is not None:
                    state.metrics.log("infer_error", error=str(exc)[:200])
            if not active.speculative:
                finish_active_run(active)
                active = None

    try:
        while True:
            # Wait for either a state change, active stream completion, or scroll settle.
            wait_changed_task = asyncio.create_task(state.state_changed.wait())
            wait_tasks = [wait_changed_task]
            if active is not None and active.task is not None and not active.task.done():
                wait_tasks.append(active.task)

            wait_timeout: Optional[float] = None
            if waiting_scroll_after_frame_id is not None:
                if not state.actions.empty():
                    wait_timeout = 0.03
                elif not scroll_frame_requested:
                    wait_timeout = max(0.01, 0.09 - (now() - scroll_queued_ts))
                else:
                    wait_timeout = max(0.02, 0.90 - (now() - scroll_queued_ts))
            elif pending_verify_cmd is not None:
                if not state.actions.empty():
                    wait_timeout = 0.03
                elif verify_frame_req_id is None:
                    base_empty = verify_empty_since or now()
                    wait_timeout = max(0.01, 0.12 - (now() - base_empty))
                elif (
                    verify_no_change_wait_req
                    or frame is None
                    or (
                        frame.id <= verify_frame_req_id
                        and (now() - verify_frame_req_ts) < 0.35
                    )
                ):
                    lim = 0.25 if verify_no_change_wait_req else 0.35
                    wait_timeout = max(0.02, lim - (now() - verify_frame_req_ts))
                else:
                    wait_timeout = max(0.02, (last_click_dispatched_ts + NO_CHANGE_MIN_WAIT_S) - now())
            elif pending_idle_prefill is not None and not in_continuous_motion():
                wait_timeout = max(0.02, idle_prefill_due_ts - now())

            try:
                await asyncio.wait(
                    wait_tasks,
                    timeout=wait_timeout,
                    return_when=asyncio.FIRST_COMPLETED,
                )
            finally:
                if not wait_changed_task.done():
                    wait_changed_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await wait_changed_task
                cur_task = asyncio.current_task()
                if cur_task is not None and cur_task.cancelling() > 0:
                    raise asyncio.CancelledError

            if state.state_changed.is_set():
                state.state_changed.clear()

            # Check latest intent before harvesting finished speculative runs so
            # we can confirm a completed speculative buffer if final matches.
            intent = state.intent.get()
            frame = state.latest_frame.get()
            record_seen_frame(frame)
            observe_frame_delta(frame)
            if pending_idle_prefill is not None:
                pf, p_standby = pending_idle_prefill
                now_ts = now()
                if in_continuous_motion(now_ts):
                    pending_idle_prefill = None
                elif now_ts >= idle_prefill_due_ts and frame is not None and pf.id == frame.id:
                    pending_idle_prefill = None
                    if not active_is_running():
                        _launch_prefill(pf, standby_only=p_standby)

            # 1. Handle speculative confirmation or cancellation for an existing run.
            if active is not None and intent is not None:
                if (
                    active.speculative
                    and intent.final
                    and _same_intent(active.intent.text, intent.text)
                ):
                    flushed_count = len(active.buffer)
                    was_done = active.saw_done
                    _flush_confirmed_buffer(state, active, intent)
                    record_run_clicks(active)
                    state.metrics.log(
                        "speculative_confirmed",
                        from_version=active.intent.version,
                        to_version=intent.version,
                        buffered_commands=flushed_count,
                    )
                    spec_confirmed_version = intent.version
                    last_intent_version = intent.version
                    last_intent_text = intent.text
                    if was_done and not active.saw_scroll and active.pending_done_cmd is None:
                        done_intent_version = intent.version
                        completed_task_exists = True
                    if active.task is not None and active.task.done():
                        finish_active_run(active)
                        active = None
                    continue

                if active_is_running() and intent.version != active.intent.version:
                    # Keep the in-flight request running when only benign wording/suffixes changed
                    # (e.g. "Click the gray cancel" -> "Click the gray cancel button."); cancel only
                    # on a real meaning change.
                    if _same_intent(active.intent.text, intent.text):
                        prev_ver = active.confirmed_version or active.intent.version
                        if intent.final or not active.speculative:
                            active.confirmed_version = intent.version
                            if last_intent_version == prev_ver:
                                last_intent_version = intent.version
                                last_intent_text = intent.text
                            if had_action_intent_version == prev_ver:
                                had_action_intent_version = intent.version
                            if verified_done_version == prev_ver:
                                verified_done_version = intent.version
                            if done_intent_version == prev_ver:
                                done_intent_version = intent.version
                            if clicked_points_state["version"] == prev_ver:
                                clicked_points_state["version"] = intent.version
                            if typed_state["version"] == prev_ver:
                                typed_state["version"] = intent.version
                    else:
                        waiting_scroll_after_frame_id = None
                        pending_verify_cmd = None
                        await _cancel_active_run(state, active, intent)
                        active = None
                        spec_confirmed_version = None

            # If the executor cancelled a stale-UI plan mid-stream, cancel the old stream immediately.
            if active_is_running() and state.generation != active.generation:
                active.task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await active.task
                active.buffer.clear()
                active = None

            harvest_finished_active()

            # If a stream is still running for the current intent, keep streaming it,
            # while prefilling any new changed frame onto the warm standby session.
            if active_is_running():
                if frame is not None and frame.id != active.frame.id:
                    schedule_bg_prefill(frame)
                continue

            # If a finished speculative run already matches this still-partial intent,
            # wait for final=True instead of issuing a duplicate speculative call.
            if (
                active is not None
                and active.speculative
                and intent is not None
                and not intent.final
                and _same_intent(active.intent.text, intent.text)
            ):
                continue

            # 2. Cost control gates.
            if intent is None or not intent.text.strip():
                waiting_scroll_after_frame_id = None
                pending_verify_cmd = None
                schedule_idle_prefill(frame)
                continue
            if frame is None:
                continue

            # Wait for a dispatched scroll command to execute and produce a new changed
            # frame before replanning the remainder of the instruction.
            if waiting_scroll_after_frame_id is not None:
                if intent.version != scroll_intent_version:
                    waiting_scroll_after_frame_id = None
                else:
                    actions_empty = state.actions.empty()
                    elapsed_scroll = now() - scroll_queued_ts
                    if actions_empty and not scroll_frame_requested and elapsed_scroll >= 0.08:
                        _request_fresh_frame()
                        scroll_frame_requested = True
                    frame_ready = (
                        frame.id > waiting_scroll_after_frame_id
                        and frame.ts >= scroll_queued_ts + 0.05
                    )
                    timed_out = actions_empty and elapsed_scroll >= 0.90
                    if not (actions_empty and (frame_ready or timed_out)):
                        continue
                    waiting_scroll_after_frame_id = None
                    if frame_ready:
                        replan_after_scroll = True
                    elif frame.id == last_frame_id:
                        continue

            # Wait for queued actions to finish and grab one fresh screenshot before
            # accepting done() when VERIFY_DONE=1.
            if pending_verify_cmd is not None:
                if intent.version != verify_intent_version:
                    if (
                        _same_intent(last_intent_text, intent.text)
                        and not (completed_task_exists and done_intent_version == verify_intent_version)
                    ):
                        verify_intent_version = intent.version
                        pending_verify_cmd.intent_version = intent.version
                        if had_action_intent_version == last_intent_version:
                            had_action_intent_version = intent.version
                        if clicked_points_state["version"] == last_intent_version:
                            clicked_points_state["version"] = intent.version
                        if typed_state["version"] == last_intent_version:
                            typed_state["version"] = intent.version
                        last_intent_version = intent.version
                        last_intent_text = intent.text
                    else:
                        pending_verify_cmd = None
                if pending_verify_cmd is not None and state.generation != last_call_generation:
                    pending_verify_cmd = None
                if pending_verify_cmd is None:
                    pass
                elif not state.actions.empty():
                    verify_empty_since = 0.0
                    continue
                else:
                    if verify_empty_since == 0.0:
                        verify_empty_since = now()
                    if now() - verify_empty_since < 0.12:
                        continue
                    if verify_frame_req_id is None:
                        verify_no_change_wait_req = False
                        verify_frame_req_id = frame.id
                        verify_frame_req_ts = now()
                        _request_fresh_frame()
                        continue
                    wait_lim = 0.25 if verify_no_change_wait_req else 0.35
                    if frame.id <= verify_frame_req_id and (now() - verify_frame_req_ts) < wait_lim:
                        continue
                    if click_since_verify:
                        if is_non_repeatable_click_intent(intent.text):
                            pending_verify_cmd = None
                            verify_no_change_wait_req = False
                            click_since_verify = False
                            no_change_retries = 0
                            verified_done_version = intent.version
                            verify_replan = True
                            _safe_log(
                                state,
                                "no_change_retry_skipped",
                                reason="non_repeatable_action",
                                intent_version=intent.version,
                                intent_text=intent.text,
                            )
                        else:
                            changed = screen_changed_since_click(frame, intent.version)
                            if changed:
                                pending_verify_cmd = None
                                verify_no_change_wait_req = False
                                click_since_verify = False
                                no_change_retries = 0
                                verified_done_version = intent.version
                                verify_replan = True
                            elif (now() - last_click_dispatched_ts) < NO_CHANGE_MIN_WAIT_S:
                                continue
                            elif not verify_no_change_wait_req:
                                verify_no_change_wait_req = True
                                verify_frame_req_id = frame.id
                                verify_frame_req_ts = now()
                                _request_fresh_frame()
                                continue
                            elif no_change_retries < MAX_NO_CHANGE_RETRIES:
                                pending_verify_cmd = None
                                verify_no_change_wait_req = False
                                click_since_verify = False
                                no_change_retries += 1
                                no_change_replan = True
                                verify_replan = True
                                clicked_points_state["points"] = []
                                _safe_log(
                                    state,
                                    "click_no_change_detected",
                                    intent_version=intent.version,
                                    retry=no_change_retries,
                                    pre_frame_id=last_click_frame.id if last_click_frame else None,
                                    post_frame_id=frame.id,
                                    last_click=list(last_missed_click_pt) if last_missed_click_pt else None,
                                )
                            else:
                                pending_verify_cmd = None
                                verify_no_change_wait_req = False
                                click_since_verify = False
                                _safe_log(
                                    state,
                                    "no_change_retries_exhausted",
                                    intent_version=intent.version,
                                    retries=no_change_retries,
                                )
                                verified_done_version = intent.version
                                verify_replan = True
                    else:
                        pending_verify_cmd = None
                        verify_no_change_wait_req = False
                        verified_done_version = intent.version
                        verify_replan = True

            if not intent.final:
                if not use_speculative or not looks_complete_instruction(intent.text):
                    if intent.version != last_partial_prefill_ver and not in_continuous_motion():
                        last_partial_prefill_ver = intent.version
                        schedule_idle_prefill(frame, bypass_cooldown=True)
                    else:
                        schedule_idle_prefill(frame)
                    continue

            # Debounce partial transcripts (~200 ms) so partial bursts coalesce into 1 call.
            # Only new intent versions extend the deadline; frame updates do not.
            if not intent.final and debounce_s > 0:
                base_ts = intent.ts if intent.ts > 0 else now()
                deadline = base_ts + debounce_s
                aborted_incomplete = False
                while True:
                    remaining = deadline - now()
                    if remaining <= 0:
                        break
                    state.state_changed.clear()
                    try:
                        await asyncio.wait_for(state.state_changed.wait(), timeout=remaining)
                    except asyncio.TimeoutError:
                        break
                    newer_intent = state.intent.get()
                    if newer_intent is not None and newer_intent.version != intent.version:
                        benign_update = _same_intent(intent.text, newer_intent.text)
                        intent = newer_intent
                        if intent.final:
                            break
                        if not looks_complete_instruction(intent.text):
                            aborted_incomplete = True
                            break
                        if not benign_update:
                            base_ts = intent.ts if intent.ts > 0 else now()
                            deadline = base_ts + debounce_s
                if aborted_incomplete or not intent.text.strip():
                    continue
                if not intent.final and not looks_complete_instruction(intent.text):
                    continue

            # Re-read newest snapshot right before deciding to call the model.
            latest_intent = state.intent.get()
            latest_frame = state.latest_frame.get()
            if latest_intent is not None:
                intent = latest_intent
            if latest_frame is not None:
                frame = latest_frame
            record_seen_frame(frame)
            observe_frame_delta(frame)
            if frame is None or not intent.text.strip():
                continue

            blocked_hit = _latest_blocked_click(
                getattr(state.metrics, "path", None),
                intent.version,
                last_reported_blocked_ts,
            )

            # Reset per-intent counters when the intent actually changes.
            is_new_intent = intent.version != last_intent_version
            if is_new_intent:
                # If a non-speculative final was already satisfied by speculative confirm, skip.
                if spec_confirmed_version == intent.version:
                    continue
                if intent.version < last_intent_version:
                    continue
                steps_for_intent = 0
                if not _same_intent(intent.text, last_intent_text):
                    if (
                        use_task_reset
                        and completed_task_exists
                        and done_intent_version is not None
                        and hasattr(client, "reset_session")
                    ):
                        # Previous task finished with done(); swap to warm standby (< 1 ms)
                        # so the new task starts with a clean context window (~784 tokens).
                        if inspect.signature(client.reset_session).parameters:
                            await client.reset_session(frame)
                        else:
                            await client.reset_session()
                        completed_task_exists = False
                    done_intent_version = None
                    spec_confirmed_version = None
                    scrolled_intent_version = None
                    verified_done_version = None
                    last_click_frame = None
                    click_since_verify = False
                    max_changed_since_click = 0.0
                    no_change_retries = 0
                    no_change_replan = False
                    last_missed_click_pt = None
                    last_click_dispatched_ts = 0.0
                    verify_no_change_wait_req = False
            else:
                # Same intent version: only re-run if screen changed meaningfully
                # and we haven't already finished or hit the step cap.
                # If someone cancelled our last plan (e.g. executor dropped a stale
                # click via state.cancel_all()), replan on the fresh frame even if
                # changed_ratio < MIN_FRAME_CHANGE (moving button is ~1.04%).
                replan = (
                    state.generation != last_call_generation
                    or replan_after_scroll
                    or verify_replan
                    or no_change_replan
                    or blocked_hit is not None
                )
                if done_intent_version == intent.version and not replan:
                    schedule_bg_refresh(frame)
                    continue
                if frame.id == last_frame_id and not verify_replan and not no_change_replan and blocked_hit is None:
                    continue
                if frame.changed_ratio < MIN_FRAME_CHANGE and not replan:
                    continue
                if steps_for_intent >= MAX_STEPS_PER_INTENT:
                    continue
                cooldown_left = (
                    0.0
                    if (replan_after_scroll or verify_replan or no_change_replan or blocked_hit is not None)
                    else (SAME_INTENT_COOLDOWN_S - (now() - last_call_ts))
                )
                if cooldown_left > 0:
                    await asyncio.sleep(cooldown_left)
                    # Re-read latest state after cooldown so no frame/intent is lost.
                    latest_intent = state.intent.get()
                    latest_frame = state.latest_frame.get()
                    if latest_intent is not None:
                        intent = latest_intent
                    if latest_frame is not None:
                        frame = latest_frame
                    record_seen_frame(frame)
                    observe_frame_delta(frame)
                    if intent.version != last_intent_version:
                        state.state_changed.set()
                        continue
                    blocked_hit = _latest_blocked_click(
                        getattr(state.metrics, "path", None),
                        intent.version,
                        last_reported_blocked_ts,
                    )
                    replan = (
                        state.generation != last_call_generation
                        or no_change_replan
                        or blocked_hit is not None
                    )
                    if (
                        (done_intent_version == intent.version and not replan)
                        or (frame.id == last_frame_id and not no_change_replan and blocked_hit is None)
                        or (frame.changed_ratio < MIN_FRAME_CHANGE and not replan)
                    ):
                        if done_intent_version == intent.version and not replan:
                            schedule_bg_refresh(frame)
                        continue

            # If a finished unconfirmed speculative buffer is superseded by a new intent:
            if active is not None and active.speculative:
                active.buffer.clear()
                active = None

            # 3. Skip incomplete final utterances immediately (no model call or token burn).
            incomplete_final = intent.final and not looks_complete_instruction(intent.text)
            if incomplete_final and not verify_replan and not no_change_replan:
                pending_idle_prefill = None
                last_intent_version = intent.version
                last_intent_text = intent.text
                last_frame_id = frame.id
                last_call_ts = now()
                last_call_generation = state.generation
                done_intent_version = intent.version
                completed_task_exists = True
                _safe_log(state, "incomplete_intent", text=intent.text, intent_version=intent.version)
                await state.actions.put(Command("done", {}, frame.id, intent.version, now()))
                continue

            # Launch the streaming model call on latest (frame, intent).
            pending_idle_prefill = None
            recent_frame_ts.clear()
            last_idle_prefill_ts = 0.0
            is_verify_call = verify_replan
            is_no_change_check = no_change_replan
            replan_after_scroll = False
            verify_replan = False
            no_change_replan = False
            model_calls += 1
            steps_for_intent += 1
            last_intent_version = intent.version
            last_intent_text = intent.text
            last_frame_id = frame.id
            last_call_ts = now()
            last_call_generation = state.generation

            is_speculative = not intent.final
            if incomplete_final:
                _safe_log(state, "incomplete_intent", text=intent.text, intent_version=intent.version)
            hold_done = (
                use_verify_done
                and not incomplete_final
                and (verified_done_version != intent.version)
            )
            state.metrics.log(
                "infer_call",
                call_count=model_calls,
                frame_id=frame.id,
                intent_version=intent.version,
                speculative=is_speculative,
                changed_ratio=round(frame.changed_ratio, 4),
                verify_done=is_verify_call,
            )

            if (
                clicked_points_state["version"] != intent.version
                or clicked_points_state["generation"] != state.generation
            ):
                clicked_points_state["version"] = intent.version
                clicked_points_state["generation"] = state.generation
                clicked_points_state["points"] = []
            if (
                typed_state["version"] != intent.version
                or typed_state["generation"] != state.generation
            ):
                typed_state["version"] = intent.version
                typed_state["generation"] = state.generation
                typed_state["texts"] = []
                typed_state["keys"] = []
                typed_state["submitted"] = False
                typed_state["pre_type_clicks"] = []

            blocked_clicks: tuple[tuple[int, int], ...] = (
                ()
                if _allows_repeat_click(intent.text)
                else tuple(dict.fromkeys(clicked_points_state["points"]))
            )
            allow_repeat_explicit = _allows_repeat_click(intent.text)
            prior_typed: tuple[str, ...] = (
                ()
                if allow_repeat_explicit
                else tuple(dict.fromkeys(typed_state["texts"]))
            )
            prior_keys: tuple[tuple[str, ...], ...] = (
                ()
                if allow_repeat_explicit
                else tuple(dict.fromkeys(typed_state["keys"]))
            )
            typed_submitted = bool(typed_state["submitted"]) and not allow_repeat_explicit
            pre_type_clicks: tuple[tuple[int, int], ...] = (
                ()
                if allow_repeat_explicit
                else tuple(dict.fromkeys(typed_state["pre_type_clicks"]))
            )
            block_same_row = bool(
                typed_submitted
                and allows_type_text(intent.text)
                and not _has_post_type_action(intent.text)
            )
            single_type_only = not _looks_multi_type_fields(intent.text)

            non_repeatable = is_non_repeatable_click_intent(intent.text)
            single_non_repeatable = is_single_target_non_repeatable_click(intent.text)
            prior_pts = clicked_points_state["points"]
            forbid_clicks = bool(single_non_repeatable and prior_pts)
            last_non_repeatable_pt = (
                prior_pts[-1]
                if (non_repeatable and prior_pts and (is_verify_call or had_action_intent_version == intent.version))
                else None
            )

            note_parts: list[str] = []
            if is_no_change_check:
                if last_missed_click_pt is not None:
                    mx, my = last_missed_click_pt
                    note_parts.append(
                        f"Your previous click at ({mx}, {my}) changed NOTHING on the screen "
                        "(it missed the target). Re-inspect this screenshot carefully, aim at the "
                        "exact center of the target, click it again (and call done() right after), "
                        "and do NOT call only done() without first clicking."
                    )
                else:
                    note_parts.append(
                        "Your previous click changed NOTHING on the screen (it missed the target). "
                        "Re-inspect this screenshot carefully, click the exact center of the target "
                        "(and call done() right after), and do NOT call only done()."
                    )
            elif is_verify_call:
                note_parts.append(_VERIFY_DONE_PROMPT)
            elif scrolled_intent_version == intent.version:
                note_parts.append(
                    "A scroll already executed. Inspect this updated screenshot: click the target "
                    "now if it is visible, or scroll again only if it is still off-screen."
                )
            if blocked_clicks:
                pts_str = ", ".join(f"({px}, {py})" for px, py in blocked_clicks)
                note_parts.append(
                    f"Already clicked at {pts_str} for this instruction — do NOT repeat that click."
                )
            if non_repeatable and prior_pts:
                note_parts.append(
                    "Do NOT click send, pay, buy, order, submit, delete, checkout, confirm, "
                    "purchase, post, publish, transfer, book, or remove again — it was already clicked."
                )
            if prior_typed:
                typed_str = ", ".join(repr(t) for t in prior_typed)
                if typed_submitted:
                    note_parts.append(
                        f"Already typed {typed_str} and pressed Enter for this instruction — "
                        "do NOT re-click the input box, clear it, re-type it, or press Enter again. "
                        "If complete, call ONLY done()."
                    )
                else:
                    note_parts.append(
                        f"Already typed {typed_str} for this instruction — do NOT clear or re-type it."
                    )
            elif prior_keys:
                keys_str = ", ".join("+".join(k) for k in prior_keys)
                note_parts.append(
                    f"Already pressed {keys_str} for this instruction — do NOT press that key again."
                )
            if blocked_hit is not None:
                b_ts, bx, by, b_reason = blocked_hit
                last_reported_blocked_ts = b_ts
                _safe_log(
                    state,
                    "blocked_click_feedback",
                    reason=b_reason,
                    x=bx,
                    y=by,
                    intent_version=intent.version,
                )
                if b_reason == "overlay":
                    note_parts.append(
                        f"your last click at ({bx}, {by}) was blocked: that area is the Jerry overlay. "
                        "Aim at a different spot on the target away from that area (or call done() if covered)."
                    )
                else:
                    note_parts.append(
                        f"your last click at ({bx}, {by}) was blocked: that area is the taskbar. "
                        "Aim higher inside the usable screen area above the taskbar."
                    )
            # Jerry's short task memory ("it" = ...): a few lines, never the whole history.
            if remembered := memory.summary(intent.text):
                note_parts.append(remembered)
            note: Optional[str] = " ".join(note_parts) if note_parts else None
            run_ctx = _ActiveRun(
                intent=intent,
                frame=frame,
                generation=state.generation,
                speculative=is_speculative,
                hold_done=hold_done,
                block_actions=incomplete_final,
                allow_type=allows_type_text(intent.text),
                blocked_click_points=blocked_clicks,
                is_no_change_check=is_no_change_check,
                non_repeatable_click=non_repeatable,
                single_target_non_repeatable=single_non_repeatable,
                forbid_further_clicks=forbid_clicks,
                non_repeatable_last_point=last_non_repeatable_pt,
                blocked_typed_texts=prior_typed,
                blocked_key_combos=prior_keys,
                typed_already_submitted=typed_submitted,
                pre_type_click_points=pre_type_clicks,
                block_same_row_clicks=block_same_row,
                single_type_only=single_type_only,
                allow_repeat_explicit=allow_repeat_explicit,
                recheck_changed_fn=(
                    (lambda ver=intent.version: recheck_screen_before_retry(ver))
                    if is_no_change_check
                    else None
                ),
                context_note=note,
            )
            run_ctx.task = asyncio.create_task(_stream_worker(state, client, run_ctx))
            active = run_ctx

    finally:
        for t in (prewarm_task, bg_prefill_task, bg_refresh_task):
            if t is not None and not t.done():
                t.cancel()
        for t in (prewarm_task, bg_prefill_task, bg_refresh_task):
            if t is not None:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await t
        intent_watcher.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await intent_watcher
        if active is not None and active.task is not None and not active.task.done():
            active.task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await active.task
        _safe_log(state, "infer_summary", total_model_calls=model_calls)
        if hasattr(client, "close"):
            with contextlib.suppress(Exception):
                await client.close()


async def _selftest() -> None:
    """Standalone mock smoke test for infer.run()."""
    import tempfile
    from agent.brain.mock_model import MockModelClient
    from agent.contracts import Metrics

    metrics = Metrics(run="infer_selftest", log_dir=tempfile.gettempdir())
    state = SharedState(metrics=metrics)
    client = MockModelClient(metrics=metrics, first_token_delay=0.05, next_token_delay=0.02)
    task = asyncio.create_task(run(state, client=client, verify_done=False))
    try:
        state.latest_frame.put(Frame(1, now(), b"\xff\xd8\xff\xd9", 640, 360, 1920, 1080, 1.0))
        state.intent.put(Intent("Click save", version=1, final=True, ts=now()))
        state.state_changed.set()

        cmds = []
        while True:
            cmd = await asyncio.wait_for(state.actions.get(), timeout=2.0)
            cmds.append(cmd)
            if cmd.kind == "done":
                break
        print("infer selftest commands:", [(c.kind, c.args, c.frame_id, c.intent_version) for c in cmds])
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        metrics.close()


if __name__ == "__main__":
    asyncio.run(_selftest())
