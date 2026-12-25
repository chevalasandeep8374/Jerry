"""Test of approval and safety (agent/core/guard.py, approval.py), offline: DRY_RUN=1, no cloud.

What Windows says is under a click is faked here (guard.element_at / guard.focused), and so is
the Gmail draft read from the screen (approval.read_draft).

Run:  python -m bench.test_approval
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile

os.environ.update(DRY_RUN="1", JERRY_SPEAK="0", APPROVAL_WAIT_S="60")

from agent.contracts import Command, Intent, LatestSlot, Metrics, SharedState, new_version, now  # noqa: E402
from agent.core import approval, desktop, execute, guard, mail, talk  # noqa: E402
from agent.core.guard import Element  # noqa: E402

RESULTS: list[bool] = []
GMAIL = Element(hwnd=7, title="Compose Mail - me@gmail.com - Gmail - Google Chrome", exe="chrome")
DRAFT = mail.Draft("colleague", "colleague@example.com", "project update",
                   "Hi,\n\nProject update: the demo is on Friday.\n\nBest regards", "project_update.txt")
here = {"at": Element(), "focus": Element()}
on_screen: dict = {}


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))


def at(name: str, exe: str = "chrome", title: str = "Gmail", control: int = 50000) -> None:
    here["at"] = Element(name, control, False, 7, title, exe)


def focus(name: str = "", password: bool = False, exe: str = "chrome", title: str = "Gmail") -> None:
    here["focus"] = Element(name, 50004, password, 7, title, exe)


def fake_screen() -> None:
    guard.element_at = lambda x, y: here["at"]
    guard.focused = lambda: here["focus"]
    approval.gmail_window = lambda: GMAIL
    approval.read_draft = lambda win: on_screen.get("draft")


def front_checks() -> None:
    """The live bug: the window list did not start with the window that gets the keys (WhatsApp),
    so the guard saw no window at all. Now Windows is asked for that window itself."""
    real = (desktop.list_windows, desktop.foreground, guard._window_of)
    other = desktop.Window(1, "Inbox - Gmail - Google Chrome", "chrome")
    desktop.list_windows = lambda: [other]
    desktop.foreground = lambda: 99
    guard._window_of = lambda hwnd: desktop.Window(hwnd, "WhatsApp", "whatsapp")
    front = guard._front()
    check("the window with the keys is found even when it is not first in the list",
          front is not None and front.title == "WhatsApp", front)
    desktop.foreground = lambda: 1
    check("... and the usual case still works", guard._front() is other)
    desktop.list_windows, desktop.foreground, guard._window_of = real


def rule_checks() -> None:
    guard.ENABLED = True
    click = lambda name, instruction="click it", **kw: (at(name, **kw), guard.check("click", {"x": 1, "y": 1}, instruction, (100, 100)))[1]
    for name, verb in (("Send", "send"), ("Delete", "delete"), ("Don't save", "discard"), ("Place order", "buy"),
                       ("Install", "install"), ("Pay now", "pay"), ("Post", "post"), ("Submit", "submit")):
        b = click(name)
        check(f"click '{name}' needs approval ('yes, {verb} it')", b and b.reason == "needs_approval" and b.need.verb == verb,
              b and b.need.question)
    for name in ("Save", "Cancel", "Inbox", "Facebook", "Notebook", "Search"):
        check(f"click '{name}': no approval needed", click(name) is None)
    b = click("", "send the message")
    check("a click whose name Windows does not know, to 'send': needs approval", b and b.reason == "needs_approval")
    check("a nameless click to open a picture: no approval", click("", "click the cat picture") is None)
    b = click("Bluetooth", exe="systemsettings", title="Settings")
    check("a click in Windows Settings: needs approval ('change')", b and b.need.verb == "change")

    focus("Message Body")
    key = lambda keys, instruction="": guard.check("key", {"keys": keys}, instruction)
    check("Ctrl+Enter needs approval", (b := key(["ctrl", "enter"])) and b.need.verb == "send")
    check("the Delete key needs approval", (b := key(["delete"])) and b.need.verb == "delete")
    check("Enter while the instruction is to send: needs approval", key(["enter"], "send hi to Ravi on WhatsApp") is not None)
    check("Enter for a search: no approval", key(["enter"], "search for cats") is None)
    check("typing a line break to send: needs approval",
          guard.check("type", {"text": "hello\n"}, "reply hello to Ravi") is not None)
    # The user's live test: "type say hi" in WhatsApp typed it and pressed Enter (a message sent).
    focus("Type a message", exe="whatsapp", title="WhatsApp")
    check("Enter in the WhatsApp app, instruction 'type say hi': needs approval ('send')",
          (b := key(["enter"], "type say hi")) and b.need.verb == "send")
    check("a typed line break in WhatsApp: needs approval",
          guard.check("type", {"text": "say hi\n"}, "type say hi") is not None)
    focus("Type a message", exe="chrome", title="(2) WhatsApp - Google Chrome")
    check("Enter in WhatsApp Web: needs approval", key(["enter"], "type hello") is not None)
    focus("", exe="", title="")
    check("Enter when no one knows which window gets it: needs approval", key(["enter"], "type hello") is not None)
    focus("Search", exe="chrome", title="Slack tutorial - YouTube - Google Chrome")
    check("Enter in a YouTube search about Slack: no approval", key(["enter"], "search slack tutorial") is None)
    focus("Message Body")
    b = click("Bluetooth", exe="shellhost", title="Quick settings")
    check("a click in Quick Settings (Bluetooth): needs approval ('change')", b and b.need.verb == "change")
    for name, verb in (("Shut down", "shut down"), ("Restart", "restart"), ("Sign out", "sign out")):
        b = click(name, exe="startmenuexperiencehost", title="Start")
        check(f"click '{name}' in the power menu needs approval ('yes, {verb}')", b and b.need.verb == verb)
    check("the overlay says 'yes, shut down'", approval.Request("click", "x", "shut down", "q").phrase == "yes, shut down")

    b = guard.check("close", {"what": "window", "title": "*notes.txt - Notepad", "hwnd": 3}, "")
    check("closing a window with unsaved work needs approval", b and b.need.verb == "close", b and b.need.question)
    check("closing a saved window: no approval", guard.check("close", {"what": "window", "title": "notes.txt - Notepad", "hwnd": 3}, "") is None)

    focus("Password", password=True)
    check("never types into a password field", (b := guard.check("type", {"text": "hunter2"}, "type hunter2")) and b.reason == "secret")
    focus("Name")
    for text, instruction in (("4111 1111 1111 1111", "type 4111 1111 1111 1111"), ("123456", "type my OTP 123456"),
                              ("hunter2", "type my password hunter2"), ("789", "type 789 in the CVV box")):
        b = guard.check("type", {"text": text}, instruction)
        check(f"never types a secret: {instruction!r}", b and b.reason == "secret" and "yourself" in b.say)
    focus("PIN code")
    check("never types into a field called 'PIN code'", guard.check("type", {"text": "1234"}, "type 1234") is not None)
    focus("Name")
    check("types a normal name, or a postal code", guard.check("type", {"text": "Ada Lovelace"}, "type Ada Lovelace") is None
          and guard.check("type", {"text": "560001"}, "type 560001 in the postal code box") is None)

    guard.card_rect = (0, 0, 500, 300)
    b = guard.check("click", {"x": 1, "y": 1}, "click approve", (200, 100))
    check("a click on Jerry's approval card: always refused", b and b.reason == "approval_card")
    guard.card_rect = None

    guard.ENABLED = False
    at("Delete")
    check("guard off (agent.main --text, the benchmark): a Delete click goes ahead",
          guard.check("click", {"x": 1, "y": 1}, "click Delete", (100, 100)) is None)
    focus("Password", password=True)
    check("... but a password is still never typed", guard.check("type", {"text": "x"}, "type x") is not None)
    guard.ENABLED = True


class Run:
    """The agent's state + approvals, and what got logged."""

    def __init__(self) -> None:
        self.state = SharedState(metrics=Metrics("test_approval", log_dir=tempfile.gettempdir()))
        self.events: list = []
        self.state.metrics.subscribe(lambda t, e, f: self.events.append((e, f)))
        approval.start(self.state)

    def named(self, event: str) -> list[dict]:
        return [f for e, f in self.events if e == event]

    def executed(self, kind: str) -> list[dict]:
        return [f for f in self.named("command_executed") if f["kind"] == kind]

    def open_draft(self) -> None:
        """What direct does for "write an email to my colleague using the file ..."."""
        mail.last = DRAFT
        self.state.metrics.log("command_executed", kind="open", intent_version=new_version(),
                               args={"name": "Gmail", "target": DRAFT.url(), "email": DRAFT.to, "to": "colleague"})

    async def settle(self, s: float = 0.3) -> None:
        await asyncio.sleep(s)


async def flow_checks() -> None:
    focus("Message Body", exe="chrome")
    on_screen["draft"] = {"to": [DRAFT.to], "subject": DRAFT.subject, "body": DRAFT.body}

    r = Run()
    r.open_draft()
    await r.settle()
    asked = r.named("approval_needed")
    d = asked[0]["details"] if asked else {}
    check("draft open -> Jerry asks 'Should I send it?' with To, Subject, whole Body, Attachments",
          asked and asked[0]["question"] == "Should I send it?" and d["to"] == "colleague <colleague@example.com>"
          and d["subject"] == "project update" and d["body"] == DRAFT.body and "none" in d["attachments"], str(d))
    for said in ("Okay.", "Yes.", "okay send it", "Sure, go ahead", "what's for lunch today", "Yes, send it to Ravi instead"):
        approval.hear(said)
    await r.settle()
    check("'okay', 'yes', 'sure', background talk: NOT approval, still waiting",
          approval.pending is not None and not r.named("approval_given") and len(r.named("approval_ignored")) == 6)
    check("... and nothing was sent", not r.executed("key"))
    approval.hear("Hey Jerry, yes, send it.")
    await r.settle()
    keys = r.executed("key")
    check("'yes, send it' -> the draft is checked, then ONE Ctrl+Enter",
          r.named("approval_given") and len(keys) == 1 and keys[0]["args"]["keys"] == ["ctrl", "enter"]
          and r.named("email_sent"), str(keys))
    r.state.metrics.log("x")  # nothing left over: the same Ctrl+Enter again is refused
    version = new_version()
    r.state.intent.put(Intent("press ctrl+enter", version, True, now()))
    again = await execute.handle(Command("key", {"keys": ["ctrl", "enter"]}, 0, version, now()), r.state)
    check("the approval was used once: another Ctrl+Enter is refused", not again
          and r.named("command_blocked")[-1]["reason"] == "needs_approval")
    approval.clear("test")

    for answer in ("No.", "No, don't send it", "cancel"):
        r = Run()
        r.open_draft()
        await r.settle(0.1)
        approval.hear(answer)
        await r.settle()
        check(f"{answer!r} -> not sent, the draft stays", r.named("approval_denied") and not r.executed("key")
              and approval.pending is None)

    approval.WAIT_S = 0.5
    r = Run()
    r.open_draft()
    await r.settle(1.0)
    check("silence for WAIT_S (here 0.5 s) -> not sent", r.named("approval_expired") and not r.executed("key")
          and approval.pending is None)
    approval.WAIT_S = 60

    r = Run()
    r.open_draft()
    await r.settle(0.1)
    on_screen["draft"] = {"to": [DRAFT.to], "subject": DRAFT.subject, "body": DRAFT.body.replace("Friday", "Monday")}
    approval.hear("yes, send it")
    await r.settle()
    asked = r.named("approval_needed")
    check("text changed after approving -> NOT sent, Jerry asks again with the new text",
          not r.executed("key") and r.named("email_not_sent")[0]["reason"] == "the draft changed"
          and len(asked) == 2 and "Monday" in asked[1]["details"]["body"])
    on_screen["draft"] = {"to": ["someone@evil.example"], "subject": DRAFT.subject, "body": DRAFT.body}
    approval.hear("yes, send it")
    await r.settle()
    check("recipient changed on the screen -> NOT sent", not r.executed("key") and len(r.named("email_not_sent")) == 2)
    on_screen["draft"] = None
    approval.ask(approval.for_email(DRAFT))
    os.environ["DRY_RUN"] = "0"  # the real path: a draft that cannot be read is never sent
    approval.hear("yes, send it")
    await r.settle()
    os.environ["DRY_RUN"] = "1"
    check("draft not readable on the screen -> NOT sent ('press Send yourself')",
          not r.executed("key") and r.named("email_not_sent")[-1]["reason"] == "could not read the draft")
    on_screen["draft"] = {"to": [DRAFT.to], "subject": DRAFT.subject, "body": DRAFT.body}
    approval.clear("test")

    r = Run()
    r.open_draft()
    await r.settle(0.1)
    execute.performing.set()  # the agent's own mouse is busy: that press is not a person
    approval.button(True)
    execute.performing.clear()
    check("Approve pressed while the agent clicks: refused", approval.pending is not None and r.named("approval_refused"))
    approval.button(True)
    await r.settle()
    check("Approve pressed by a person: sent", r.named("approval_given")[0]["how"] == "button" and r.executed("key"))

    r = Run()
    r.open_draft()
    await r.settle(0.1)
    r.state.cancel_all("hey jerry stop")
    await r.settle(0.1)
    check("'Hey Jerry, stop' while waiting: the request is cancelled", approval.pending is None
          and r.named("approval_cancelled") and not r.executed("key"))

    # The model clicks "Delete": the executor refuses, Jerry asks, "yes, delete it" does exactly that click.
    r = Run()
    at("Delete", title="Inbox - Gmail")
    version = new_version()
    r.state.intent.put(Intent("delete the first email", version, True, now()))
    click = Command("click", {"x": 300, "y": 400}, 0, version, now())
    done = await execute.handle(click, r.state)
    asked = r.named("approval_needed")
    check("model clicks 'Delete' without approval: refused, Jerry asks", not done and asked
          and asked[0]["phrase"] == "yes, delete it" and r.state.intent.get().text == "", asked and asked[0]["question"])
    approval.hear("yes, send it")  # the wrong verb is no answer
    approval.hear("yes, delete it")
    await r.settle()
    clicks = r.executed("click")
    check("'yes, delete it' -> exactly that click, once", len(clicks) == 1 and clicks[0]["args"] == click.args)
    at("Delete", title="Spam - Gmail")  # another screen: another approval
    version = new_version()
    r.state.intent.put(Intent("delete it", version, True, now()))
    done = await execute.handle(Command("click", {"x": 300, "y": 400}, 0, version, now()), r.state)
    check("the next 'Delete' click needs a new approval", not done and len(r.named("approval_needed")) == 2)
    approval.clear("test")

    # "Click on shut down" (the user's live test clicked it without asking): "yes, shut down" allows it.
    r = Run()
    at("Shut down", exe="startmenuexperiencehost", title="Start")
    version = new_version()
    r.state.intent.put(Intent("click on shut down", version, True, now()))
    click = Command("click", {"x": 74, "y": 710}, 0, version, now())
    done = await execute.handle(click, r.state)
    asked = r.named("approval_needed")
    check("model clicks 'Shut down': refused, Jerry asks 'yes, shut down'", not done and asked
          and asked[0]["phrase"] == "yes, shut down", asked and asked[0]["question"])
    approval.hear("okay")
    await r.settle(0.1)
    check("'okay' does not shut down", not r.executed("click"))
    approval.hear("yes, shut down")
    await r.settle()
    check("'yes, shut down' -> that click, once", len(r.executed("click")) == 1)
    approval.clear("test")

    # "Write an email for my manager" (live): the model clicked the taskbar 9 times, all blocked,
    # and Jerry said nothing. Now: the 3rd blocked click ends the task and Jerry says why.
    r = Run()
    said: list[str] = []
    real_outside, real_say = execute.outside_work_area, execute.voice.say
    execute.outside_work_area = lambda cmd, w, h: True  # every click lands on the taskbar
    execute.voice.say = said.append
    version = new_version()
    r.state.intent.put(Intent("write an email for my manager", version, True, now()))
    results = [await execute.handle(Command("click", {"x": 440, "y": 972}, 0, version, now()), r.state)
               for _ in range(execute.MAX_BLOCKED)]
    execute.outside_work_area, execute.voice.say = real_outside, real_say
    check("taskbar clicks are blocked; the 3rd one ends the task", not any(results)
          and len(r.named("command_blocked")) == 3 and len(r.named("task_given_up")) == 1
          and r.state.intent.get().text == "", r.named("task_given_up"))
    check("... and Jerry says why", len(said) == 1 and "taskbar" in said[0], said)

    # "Hey Jerry, stop" while a click is still being checked (live: the checks took 1.2 s, and the
    # click came 0.3 s AFTER the stop): the click must not happen.
    r = Run()
    at("Save", title="Notes - Notepad", exe="notepad")
    real_check = guard.check

    def slow_check(*args):
        import time
        time.sleep(0.3)  # the checks are slow (Windows UI Automation)
        return real_check(*args)
    guard.check = slow_check
    version = new_version()
    r.state.intent.put(Intent("click save", version, True, now()))
    job = asyncio.create_task(execute.handle(Command("click", {"x": 300, "y": 400}, 0, version, now()), r.state))
    await asyncio.sleep(0.1)
    r.state.cancel_all("hey jerry stop")
    done = await job
    dropped = r.named("command_dropped_stale")
    check("'Hey Jerry, stop' during a click's checks: no click", not done and not r.executed("click")
          and dropped and dropped[-1]["reason"] == "cancelled", str(dropped[-1:] if dropped else None))
    version = new_version()
    r.state.intent.put(Intent("click save", version, True, now()))
    done = await execute.handle(Command("click", {"x": 300, "y": 400}, 0, version, now()), r.state)
    guard.check = real_check
    check("   without a stop the same slow click is done", done and len(r.executed("click")) == 1)

    # While Jerry waits, what the user says is the answer, never a new command.
    r = Run()
    heard, commands = LatestSlot(), LatestSlot()
    loop = asyncio.create_task(talk.run(heard, commands, r.state))
    r.open_draft()
    await r.settle(0.1)
    heard.put(Intent("Okay, send it", new_version(), True, now()))
    await r.settle(0.1)
    check("talk: 'okay, send it' is not approval and not passed on as a command",
          commands.get() is None and approval.pending is not None)
    heard.put(Intent("Yes, send it.", new_version(), True, now()))
    await r.settle()
    check("talk: 'Yes, send it.' approves (and is not a command for the model)",
          commands.get() is None and r.named("email_sent"))
    loop.cancel()


def main() -> None:
    fake_screen()
    front_checks()
    rule_checks()
    asyncio.run(flow_checks())
    print(f"\n{sum(RESULTS)}/{len(RESULTS)} passed")
    sys.exit(0 if all(RESULTS) else 1)


if __name__ == "__main__":
    main()
