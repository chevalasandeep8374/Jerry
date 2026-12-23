"""From agent events to what the overlay shows.

Feed  : the channel between the agent's thread and the UI thread. The agent only appends
        to a deque with a maximum length: that never waits, and when it is full the oldest
        update is dropped (the same latest-only idea as the frame slot).
Status: turns events into a state, a transcript and the last actions. No window code, so it
        can be tested on its own (python -m jerry.test_overlay).
"""
from __future__ import annotations

import re
from collections import deque

from agent.contracts import now

SHOWN_EVENTS = {
    "agent_started", "agent_stopped", "stt_connected", "stt_error", "audio_end", "speech_end",
    "transcript", "speech_ignored", "intent_changed", "model_request_sent", "command_executed",
    "command_retargeted", "command_dropped_stale", "command_blocked", "listening", "not_listening",
    "jerry_state", "plan_made", "plan_extended", "plan_changed", "step_started", "step_failed",
    "task_question", "task_explained", "task_finished", "memory_cleared",
    "approval_needed", "approval_given", "approval_denied", "approval_expired", "approval_cancelled",
    "approval_ignored", "approval_refused", "email_sent", "email_not_sent",
}


class Feed:
    def __init__(self, size: int = 100) -> None:
        self.events: deque = deque(maxlen=size)
        self.mic_level = 0.0  # 0..1, only the newest value matters

    def on_event(self, t: float, event: str, fields: dict) -> None:
        """Metrics subscriber. Runs inside the agent's loop: append and return."""
        if event in SHOWN_EVENTS:
            self.events.append((t, event, fields))

    def drain(self) -> list:
        """Everything new since the last call. Runs in the UI thread."""
        items = []
        while self.events:
            items.append(self.events.popleft())
        return items


REASONS = {  # why a command was not done -> words for the user
    "outside_work_area": "taskbar is off limits", "overlay": "that is under the overlay",
    "ui_changed": "screen changed", "old_intent": "you changed your mind", "too_old": "too late",
    "type_not_requested": "you did not ask to type", "incomplete_instruction": "sentence not finished",
    "desktop_failed": "Windows refused",
    "needs_approval": "needs your approval", "secret": "type that yourself",
    "approval_card": "that is Jerry's approval card",
}


def describe(kind: str, args: dict, instruction: str) -> str:
    """"click" + "Click the green Save button." -> "click green Save"."""
    if kind in ("click", "double_click"):
        m = re.match(r"\W*(?:double[ -]?)?(?:click|press|tap|select|choose)(?: on)? (.+)", instruction, re.I)
        what = re.sub(r"\b(the|button|link|icon|on)\b|[.?!]", "", m[1], flags=re.I) if m else ""
        what = " ".join(what.split())
        return f"{kind.replace('_', ' ')} {what or '({x}, {y})'.format(**args)}"
    if kind == "type":
        return f"type \"{args.get('text', '')}\""
    if kind == "key":
        return "press " + "+".join(args.get("keys", []))
    if kind == "scroll":
        return "scroll " + ("up" if args.get("amount", 0) > 0 else "down")
    if kind == "close":
        return f"close {args.get('what')} \"{args.get('title')}\""
    if kind == "volume":
        return " ".join(f"{k} {v}" for k, v in args.items()).join(("volume ", ""))
    if kind == "open" and args.get("email"):
        return f"Gmail draft to {args['to']} <{args['email']}>: \"{args.get('subject', '')}\""
    if kind == "say":
        return f"said: {args.get('text', '')[:120]}"
    return f"{kind} {args.get('name') or args.get('title') or args.get('action') or ''}".strip()


class Status:
    """What the overlay shows right now."""

    FALL_BACK_S = {"Acting": 1.2, "Blocked": 1.5, "Planning": 8.0}  # then back to Listening (or Idle)
    # agent/core/assistant.py's states (ACTIVATION=jerry) -> the word the overlay shows
    JERRY_STATES = {"idle": "Idle", "listening": "Listening", "planning": "Planning", "acting": "Acting",
                    "waiting_approval": "Approval"}

    def __init__(self) -> None:
        self.state, self.since = "Idle", 0.0
        self.paused = False
        self.text, self.final, self.text_t = "", True, 0.0
        self.note = "starting..."          # shown when there is no transcript
        self.actions: deque = deque(maxlen=3)  # (text, ok?)
        self.flash_t = -10.0               # last time something was dropped, moved or blocked
        self.instruction = ""
        self.asked_t: float | None = None  # when the user stopped speaking (or typed)
        self.audio_end: float | None = None
        self.rest = "Listening"            # where old states fall back to: "Idle" while Jerry sleeps
        self.approval: dict | None = None  # the approval card: question, details, until when

    def set(self, state: str) -> None:
        self.state, self.since = state, now()

    def set_paused(self, paused: bool) -> None:
        self.paused = paused
        self.text = ""
        self.set("Paused" if paused else "Listening")

    def add_action(self, text: str, ok: bool) -> None:
        self.actions.append((text, ok))
        if not ok:
            self.flash_t = now()

    def apply(self, t: float, event: str, f: dict) -> None:
        if event == "agent_started":
            self.note = "connecting..."
        elif event == "agent_stopped":
            why = {"esc": "stopped", "crash": "stopped: error, see the log"}.get(f.get("reason"), "stopped")
            self.text, self.note = "", f"{why} - press play to start"
            self.set("Idle")
        elif event == "jerry_state" and not self.paused:
            shown = self.JERRY_STATES.get(f.get("state"), "Listening")
            self.rest = "Idle" if shown == "Idle" else "Listening"
            if shown == "Idle":
                self.text, self.note = "", 'say "Hey Jerry"'
            elif shown == "Listening" and f.get("reason") in ("hey jerry", "play button"):
                self.text, self.note = "", "listening..."
            self.set(shown)
        elif event == "stt_connected" and not self.paused:
            self.note = "say a command"
            self.set("Listening")
        elif event == "stt_error":
            self.text, self.note = "", "no connection to speech recognition, retrying..."
            self.set("Idle")
        elif self.paused:
            return  # late events of work that was just cancelled
        elif event == "audio_end":
            self.audio_end = t
        elif event == "transcript":
            self.text, self.final, self.text_t = f.get("text", ""), bool(f.get("final")), now()
            if self.final:
                self.instruction = self.text
        elif event == "speech_end":
            self.instruction = f.get("text") or self.instruction
            self.asked_t = t if f.get("source") == "text" else (self.audio_end or t)
            self.set("Planning")
        elif event == "speech_ignored":
            self.asked_t = None
            if self.state == "Planning":
                self.set("Listening")
        elif event in ("intent_changed", "model_request_sent"):
            if f.get("text"):
                self.instruction = f["text"]
            if self.state != "Acting":
                self.set("Planning")
        elif event == "command_executed":
            if f.get("kind") == "done":
                if self.state == "Planning":
                    self.set("Listening")
                return
            text = describe(f["kind"], f.get("args") or {}, self.instruction)
            if self.asked_t is not None:  # only the first action answers "how fast?"
                text += f" · {(t - self.asked_t) * 1000:,.0f} ms"
                self.asked_t = None
            problem = f["kind"] == "say" and f.get("args", {}).get("problem")
            self.add_action(text + (" (dry run)" if f.get("dry_run") and f["kind"] != "say" else ""), not problem)
            self.set("Acting")
        elif event == "command_retargeted":
            self.add_action(f"button moved {f.get('distance_px')} px, followed it", False)
        elif event in ("command_dropped_stale", "command_blocked") and f.get("kind") != "done":
            why = REASONS.get(f.get("reason"), f.get("reason"))
            self.add_action(f"{f.get('kind')} stopped: {why}", False)
            self.set("Blocked")
        elif event in ("plan_made", "plan_extended", "plan_changed"):
            self.note = f"plan: {len(f.get('steps', []))} steps" + (" (changed)" if event == "plan_changed" else "")
        elif event == "step_started":
            self.note = f"step {f.get('step')}/{f.get('of')}: {f.get('goal', '')}"
        elif event == "step_failed":
            self.add_action(f"step {f.get('step')} did not work: {f.get('why', '')}", False)
        elif event == "task_question":
            self.text, self.final, self.text_t = f.get("text", ""), True, now()
            self.note = f.get("text", "")
        elif event == "task_explained":
            self.add_action(f.get("text", ""), False)
            self.note = f.get("text", "")
        elif event == "task_finished" and f.get("ok"):
            self.note = f"done: {f.get('steps')} steps in {f.get('seconds')} s"
        elif event == "approval_needed":
            self.approval = dict(f, until=now() + float(f.get("wait_s", 60)))
            self.note = f"{f.get('question', '')} Say \"{f.get('phrase', '')}\""
            self.set("Approval")
        elif event in ("approval_given", "approval_denied", "approval_expired", "approval_cancelled"):
            self.approval = None
            self.note = {"approval_given": "approved", "approval_denied": "not approved",
                         "approval_expired": "no answer: not done", "approval_cancelled": "approval cancelled"}[event]
            self.set(self.rest)
        elif event == "approval_ignored" and self.approval:
            self.note = f"waiting for \"{self.approval.get('phrase', '')}\""
        elif event == "email_sent":
            self.add_action(f"email sent to {f.get('to')}" + (" (dry run)" if f.get("dry_run") else ""), True)
        elif event == "email_not_sent":
            self.add_action(f"email NOT sent: {f.get('reason')}", False)
        elif event == "memory_cleared" and f.get("reason") != "start":
            self.note = "forgot the task" if f.get("reason") == "user said forget" else "memory cleared (idle)"
        elif event == "not_listening":
            self.note = "say 'Start listening'"
            self.set("Paused")
        elif event == "listening":
            self.note = "say a command"
            self.set("Listening")

    def tick(self) -> None:
        """Old states fall back to Listening (or Idle) by themselves."""
        limit = self.FALL_BACK_S.get(self.state)
        if limit and now() - self.since > limit:
            self.set(self.rest)
