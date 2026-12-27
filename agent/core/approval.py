"""Approval: Jerry asks before anything with consequences, and only a clear "yes" counts.

    Jerry: "Should I send it?"   (the card shows To, Subject, the whole Body, Attachments)
    user:  "Yes, send it."       -> approved: Jerry checks the draft is still the same, then sends
    user:  "Okay" / "Yes" / talk -> NOT approval: Jerry keeps waiting
    user:  "No" / "don't"        -> not sent, the draft stays open
    60 s without an answer       -> not sent, the draft stays open

- An approval is for that exact draft (or that exact click): a fingerprint of its text. If
  the draft on the screen is not exactly the one approved, Jerry does not send and asks again.
- The approval is a one-time token for one exact action, valid a few seconds. The executor
  (guard.py) refuses the action without it.
- Approve button: only a person can press it. The card is left out of screen captures (the
  model never sees it) and the executor refuses every click on it.
- Only the user's voice or typed words answer. Text on the screen or in a file never does.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
import threading
from dataclasses import dataclass, field

from agent.contracts import Command, Intent, SharedState, new_version, now
from agent.core import desktop, execute, mail, voice

WAIT_S = float(os.getenv("APPROVAL_WAIT_S", "60"))
TOKEN_S = 10.0  # an approval must be used this soon
STOP_REASONS = ("user said stop", "hey jerry stop", "esc pressed")
_YES = r"(?:yes|yeah|yep|yup)"
_NO = re.compile(r"(?:no|nope|don'?t|do not|cancel|stop|never ?mind|not now|wait)\b", re.IGNORECASE)
_HEY = re.compile(r"^(?:(?:hey|ok|okay) )?jerry\b[\s,.:;!-]*", re.IGNORECASE)


@dataclass
class Request:
    kind: str                  # email, click, key, close
    fingerprint: str           # this exact draft or action
    verb: str                  # "send": the answer must be "yes, send it"
    question: str
    details: dict = field(default_factory=dict)
    action: object = None      # what to do when approved: an async function
    made: float = field(default_factory=now)

    @property
    def phrase(self) -> str:
        return f"yes, {self.verb}" + ("" if " " in self.verb else " it")  # "yes, shut down"


pending: Request | None = None
_tokens: dict[str, float] = {}   # fingerprint -> until when it may be used
_lock = threading.Lock()
_state: SharedState | None = None
_loop: asyncio.AbstractEventLoop | None = None
_timer: asyncio.TimerHandle | None = None
_speech: list[float | None] = [None, None]  # start and end of the user's latest sentence (listen.py)


def log(event: str, **fields) -> None:
    if _state is not None:
        _state.metrics.log(event, **fields)


# ---------- tokens: the executor asks "may I?" ----------

def allow(fingerprint: str) -> None:
    with _lock:
        _tokens[fingerprint] = now() + TOKEN_S


def take(fingerprint: str) -> bool:
    """Used by guard (executor thread): True once, if this exact action was approved just now."""
    with _lock:
        until = _tokens.pop(fingerprint, 0.0)
    return until > now()


# ---------- asking ----------

def ask(request: Request) -> None:
    """Show the card, ask aloud, wait for the answer (WAIT_S at most). Agent loop only."""
    global pending, _timer
    if pending is not None:
        log("approval_replaced", kind=pending.kind, question=pending.question)
    with _lock:
        _tokens.clear()  # an older approval is for something else
    pending = request
    if _timer is not None:
        _timer.cancel()
    _timer = _loop.call_later(WAIT_S, _expire, request) if _loop else None
    log("approval_needed", kind=request.kind, question=request.question, phrase=request.phrase,
        details=request.details, fingerprint=request.fingerprint[:16], wait_s=WAIT_S)
    voice.say(request.question)


def _end(event: str, said: str, **fields) -> Request | None:
    global pending, _timer
    request, pending = pending, None
    if _timer is not None:
        _timer.cancel()
        _timer = None
    if request is not None:
        log(event, kind=request.kind, question=request.question, **fields)
        if said:
            voice.say(said)
    return request


def _not_done(request: Request) -> str:
    return "I did not send it. The draft stays open." if request.kind == "email" else f"I did not {request.verb} it."


def _expire(request: Request) -> None:
    if pending is request:
        _end("approval_expired", f"No answer. {_not_done(request)}", waited_s=WAIT_S)


def clear(reason: str) -> None:
    """Stop, a new task: nothing waits any more, no approval is left."""
    with _lock:
        _tokens.clear()
    if pending is not None:
        _end("approval_cancelled", "", reason=reason)


def _said_before(request: Request, said_at: float | None) -> bool:
    """Was this sentence begun before Jerry asked? Then it answers something else ("yes, delete it"
    said out of habit, or about the last thing), even if its text arrives after the question."""
    if said_at is not None and said_at < request.made:
        return True
    start, end = _speech
    return start is not None and start < request.made and (end is None or end >= request.made)


def hear(text: str, said_at: float | None = None) -> bool:
    """A sentence the user said (or typed) while Jerry waits. True if it was taken as the answer
    (then it is not a command). Only "yes, <verb> it" approves, and only if it was said after
    the question (said_at: when the sentence was made; its start is known from listen.py)."""
    if pending is None:
        return False
    said = _HEY.sub("", text.strip()).strip(" .!?")
    if _said_before(pending, said_at):
        log("approval_ignored", text=said, wanted=pending.phrase, why="said before the question")
        return True
    if re.fullmatch(rf"{_YES}[\s,.!]+(?:please )?(?:go ahead and )?{pending.verb}(?: it| this| that| the email| the message)?"
                    rf"(?: now| please)?", said, re.IGNORECASE):
        _grant("voice", said)
        return True
    if _NO.match(said):
        request = _end("approval_denied", "", answer=said, how="voice")
        voice.say(f"Okay. {_not_done(request)}")
        return True
    log("approval_ignored", text=said, wanted=pending.phrase)  # "okay", "yes", background talk
    return True  # while Jerry waits, nothing else is a command


def button(approve: bool) -> None:
    """The card's Approve / Don't button (the agent's loop calls this for the UI thread)."""
    if pending is None:
        return
    if execute.performing.is_set():  # a click of the agent is going on right now: not a person
        log("approval_refused", reason="the agent was clicking")
        return
    if approve:
        _grant("button", "Approve")
    else:
        request = _end("approval_denied", "", answer="button", how="button")
        voice.say(f"Okay. {_not_done(request)}")


def _grant(how: str, answer: str) -> None:
    request = _end("approval_given", "", how=how, answer=answer)
    if request is not None and request.action is not None:
        asyncio.ensure_future(request.action())


# ---------- after "yes": do exactly the approved action ----------

def for_command(cmd: Command, need, state: SharedState) -> Request:
    """The executor refused a click / key / close: ask, then do exactly that command."""
    async def again() -> None:
        allow(need.fingerprint)
        version = new_version()
        state.intent.put(Intent("", version, True, now()))  # the model has nothing more to do
        redo = Command(cmd.kind, cmd.args, cmd.frame_id, version, now())
        await execute.handle(redo, state)  # guard checks the same fingerprint again
    return Request(need.kind, need.fingerprint, need.verb, need.question, need.details, again)


def fingerprint(to: str, subject: str, body: str) -> str:
    """The same draft <=> the same fingerprint. Spaces and a Gmail signature ("-- ") do not count."""
    body = re.split(r"\n-- ?\n", body.replace("\r", ""), maxsplit=1)[0]
    text = "\n".join(" ".join(part.split()).lower() if i == 0 else " ".join(part.split())
                     for i, part in enumerate((to, subject, body)))
    return hashlib.sha256(text.encode()).hexdigest()


def for_email(draft: mail.Draft) -> Request:
    fp = fingerprint(draft.to, draft.subject, draft.body)
    details = {"to": f"{draft.to_name} <{draft.to}>", "subject": draft.subject, "body": draft.body,
               "attachments": "none" + (f" (the text of {draft.file} is in the body)" if draft.file else ""),
               "cut": draft.cut}

    async def send() -> None:
        await send_email(draft, fp)
    return Request("email", fp, "send", "Should I send it?", details, send)


def gmail_window() -> desktop.Window | None:
    windows = [w for w in desktop.list_windows() if w.is_browser and "gmail" in w.title.lower()]
    windows.sort(key=lambda w: "compose" not in w.title.lower())
    return windows[0] if windows else None


def read_draft(win: desktop.Window) -> dict | None:
    """To, Subject and Body as they are on the screen now (UI Automation). None if not readable."""
    try:
        from agent.core import guard
        uia = guard._uia()
        found = uia.ElementFromHandle(win.hwnd).FindAll(4, uia.CreateTrueCondition())
        subject = body = None
        addresses = set()
        own = set(re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", win.title))  # the account: in the title
        for i in range(found.Length):
            e = found.GetElement(i)
            name = e.CurrentName or ""
            value = ""
            try:
                value = e.GetCurrentPattern(10002).QueryInterface(_value_pattern()).CurrentValue or ""
            except Exception:  # noqa: BLE001 - no value
                pass
            if name == "Subject" and subject is None:
                subject = value
            elif name == "Message Body" and body is None:
                body = value or _text_of(e)
            addresses |= set(re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", name + " " + value)) - own
        if subject is None or body is None or not addresses:
            return None
        return {"to": sorted(addresses), "subject": subject, "body": body}
    except Exception:  # noqa: BLE001 - not readable: never send unchecked
        return None


def _value_pattern():
    from comtypes.gen.UIAutomationClient import IUIAutomationValuePattern
    return IUIAutomationValuePattern


def _text_of(element) -> str:
    from comtypes.gen.UIAutomationClient import IUIAutomationTextPattern
    try:
        return element.GetCurrentPattern(10014).QueryInterface(IUIAutomationTextPattern).DocumentRange.GetText(-1)
    except Exception:  # noqa: BLE001
        return ""


async def send_email(draft: mail.Draft, fp: str) -> None:
    """Approved: check the draft on the screen is exactly the approved one, then Ctrl+Enter."""
    state = _state
    win = await asyncio.to_thread(gmail_window)
    seen = await asyncio.to_thread(read_draft, win) if win else None
    if seen is None and execute.dry_run():
        seen = {"to": [draft.to], "subject": draft.subject, "body": draft.body}  # nothing to check on the screen
        log("email_check", result="not checked (dry run)")
    if seen is None:
        log("email_not_sent", reason="could not read the draft" if win else "no Gmail window")
        voice.say("I can't check the draft on the screen, so I did not send it. Please press Send yourself.")
        return
    if len(seen["to"]) != 1 or fingerprint(seen["to"][0], seen["subject"], seen["body"]) != fp:
        log("email_not_sent", reason="the draft changed", to=seen["to"], subject=seen["subject"])
        voice.say("The draft changed, so I did not send it.")
        changed = mail.Draft(draft.to_name if seen["to"] == [draft.to] else ", ".join(seen["to"]),
                             ", ".join(seen["to"]), seen["subject"], seen["body"], draft.file)
        ask(for_email(changed))  # ask again, for what is on the screen now
        return
    version = new_version()
    state.intent.put(Intent("", version, True, now()))
    if win is not None:
        await execute.handle(Command("switch", {"title": win.title, "hwnd": win.hwnd}, 0, version, now()), state)
    from agent.core import guard
    here = await asyncio.to_thread(guard.focused)
    if not execute.dry_run() and (win is None or here.hwnd != win.hwnd):
        log("email_not_sent", reason="the Gmail window is not in front")
        voice.say("I could not bring the draft to the front, so I did not send it.")
        return
    allow(f"key|ctrl+enter|{here.exe}")  # exactly one Ctrl+Enter, in this window, now
    sent = await execute.handle(Command("key", {"keys": ["ctrl", "enter"]}, 0, version, now()), state)
    log("email_sent" if sent else "email_not_sent", to=draft.to, subject=draft.subject,
        reason="" if sent else "the executor refused", dry_run=execute.dry_run())
    voice.say("Sent." if sent and not execute.dry_run() else "Dry run: I would send it now." if sent else
              "I could not send it.")


# ---------- events ----------

def _on_event(t: float, event: str, fields: dict) -> None:
    """Metrics subscriber (any thread)."""
    if event == "speech_start":
        _speech[:] = [t, None]
    elif event == "speech_end" and fields.get("source") != "text":
        _speech[1] = t
    if event == "cancelled" and fields.get("reason") in STOP_REASONS:
        _loop.call_soon_threadsafe(clear, "stopped")
    elif event == "command_executed" and fields.get("kind") == "open" and (fields.get("args") or {}).get("email"):
        draft = mail.last
        if draft is not None and draft.to == fields["args"]["email"]:
            _loop.call_soon_threadsafe(ask, for_email(draft))  # the draft is open: ask before sending


def start(state: SharedState) -> None:
    """Agent loop: approvals for this run."""
    global _state, _loop, pending
    _state, _loop, pending = state, asyncio.get_running_loop(), None
    _tokens.clear()
    _speech[:] = [None, None]
    state.metrics.subscribe(_on_event)


async def run(state: SharedState) -> None:
    """One of main.py's steps: approvals work while the agent runs."""
    start(state)
    try:
        await asyncio.Event().wait()
    finally:
        clear("agent stopped")
