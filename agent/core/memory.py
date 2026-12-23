"""Jerry's short task memory: what "it", "that" and "him" mean.

    request:  open Notepad, set the volume to 40 percent and play the next song
    done:     open Notepad; set the volume to 40 percent      still to do: play the next song
    it:       notepad                  last search: lo-fi music
    last:     open notepad; volume 40; next song

- Filled from the events the loops already log (metrics.subscribe): no loop has to call it.
- The model gets this summary (a few lines) with the NEWEST screenshot only, never the whole
  history, so a turn costs about the same number of tokens however long Jerry has been used.
- direct uses it for "open it", "close that", "switch to it": "it" is the last thing named.
- It holds only what the user said and what Jerry did. Never text read from the screen,
  a file or a web page: that text is data, not an order.
- "Forget that" or MEMORY_IDLE_S (10 minutes) without a command clears it.
"""
from __future__ import annotations

import os
import re
import threading
from collections import deque

from agent.contracts import now

IDLE_S = float(os.getenv("MEMORY_IDLE_S", "600"))
MAX_STEPS = 4       # steps shown in the summary (the last done, the next to do)
MAX_LAST = 4        # last actions kept
MAX_TEXT = 160      # a long request is cut
MAX_ITEM = 70       # a long step or action is cut
MAX_SUMMARY = 900   # the whole summary, at most (about 200 tokens)

FORGET = re.compile(r"(?:please )?forget (?:that|it|this|everything|all(?: of)? (?:that|it)|what i said)",
                    re.IGNORECASE)
# "open it", "close that again", "switch to it": the object is "it" or "that"
_IT = re.compile(r"^(open|launch|start|close|quit|minimi[sz]e|maximi[sz]e|restore|switch to|go back to|show)"
                 r" (?:it|that)(?: again)?$")
_HIM = re.compile(r"\b(?:him|her|them)\b")

_lock = threading.Lock()
request = ""
plan: list[list] = []          # [goal, done?]
facts: dict[str, str] = {}     # thing (what "it" means), search, person, file
last: deque[str] = deque(maxlen=MAX_LAST)
touched = 0.0                  # when the user last gave a command
_metrics = None


def clear(reason: str) -> None:
    global request, touched
    with _lock:
        had = bool(request or plan or facts or last)
        request, touched = "", 0.0
        plan.clear()
        facts.clear()
        last.clear()
    if had and _metrics is not None:
        _metrics.log("memory_cleared", reason=reason)


def _expire() -> None:
    if touched and now() - touched > IDLE_S:
        clear("idle")


def remember(kind: str, value: str) -> None:
    """A fact for later: remember("person", "Ravi"), remember("file", "report.docx")."""
    global touched
    with _lock:
        facts[kind] = value
        touched = now()


def _short(text: str, limit: int = MAX_TEXT) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:limit - 3] + "..."


def _name(title: str) -> str:
    """ "Untitled - Notepad" -> "notepad" (the app's part of a window title)"""
    return title.rsplit(" - ", 1)[-1].strip().lower()


def _did(kind: str, args: dict) -> str | None:
    """A command in a few words, and the facts it gives."""
    if kind == "open" and args.get("to"):  # a Gmail draft
        facts["person"] = str(args["to"])
        if args.get("file"):
            facts["file"] = str(args["file"])
        return f"opened a Gmail draft to {args['to']}" + (f" with {args['file']}" if args.get("file") else "")
    if kind == "say":
        if args.get("file"):
            facts["file"] = str(args["file"])  # not "it": "open it" must not open a file
            return f"read {args['file']} aloud"
        return None
    if kind == "switch":
        facts["thing"] = _name(str(args.get("title", "")))
        return f"switched to {_short(args.get('title', ''), MAX_ITEM)}"
    if kind == "open":
        name = str(args.get("name", ""))
        if ":" in name:  # "youtube search: lo-fi music"
            site, words = name.split(":", 1)
            facts["search"] = words.strip()
            facts["thing"] = site.replace(" search", "").strip()
            return f"searched {words.strip()} on {facts['thing']}"
        facts["thing"] = name.lower()
        return f"opened {name}"
    if kind in ("close", "minimize"):
        title = str(args.get("title", ""))
        thing = facts.get("thing", "")
        if not thing or thing not in title.lower():
            facts["thing"] = _name(title)
        return f"{'closed' if kind == 'close' else 'minimized'} {_short(title)}"
    if kind == "volume":
        if "mute" in args:
            return "muted" if args["mute"] else "unmuted"
        return f"volume {args['level']}" if "level" in args else f"volume {args.get('change', 0):+d}"
    if kind == "media":
        return f"media {args.get('action')}"
    if kind == "type_text":
        return f"typed {_short(args.get('text', ''))!r}"
    if kind in ("key", "hotkey"):
        return "pressed " + "+".join(args.get("keys", []))
    if kind in ("click", "double_click", "scroll"):
        return kind.replace("_", " ")
    return None


def on_event(t: float, event: str, fields: dict) -> None:
    """Metrics subscriber: keep what a later sentence may refer to."""
    global request, touched
    if event in ("plan_made", "plan_extended", "plan_changed", "request_heard", "step_done",
                 "command_executed"):
        _expire()
    with _lock:
        if event in ("plan_made", "plan_extended", "plan_changed"):
            done = set(fields.get("done") or [])
            request = _short(fields.get("request", ""))
            plan[:] = [[goal, goal in done] for goal in fields.get("steps", [])]
            touched = now()
        elif event == "request_heard":  # one-step sentence: no plan
            request = _short(fields.get("text", ""))
            plan.clear()
            touched = now()
        elif event == "step_done":
            for step in plan:
                if step[0] == fields.get("goal"):
                    step[1] = True
        elif event == "command_executed" and not fields.get("kind") == "done":
            if text := _did(fields.get("kind", ""), fields.get("args") or {}):
                last.append(text)
            touched = now()


def watch(metrics) -> None:
    """Start filling the memory from this run's events."""
    global _metrics
    _metrics = metrics
    clear("start")
    metrics.subscribe(on_event)


def summary(instruction: str = "") -> str:
    """A few lines for the model. Empty when there is nothing to remember."""
    _expire()
    with _lock:
        parts = []
        if request and request.lower() != instruction.strip().lower():
            parts.append(f"The user's request: {request!r}.")
        done = [_short(g, MAX_ITEM) for g, ok in plan if ok][-MAX_STEPS:]
        todo = [_short(g, MAX_ITEM) for g, ok in plan if not ok][:MAX_STEPS]
        if done:
            parts.append("Steps done: " + "; ".join(done) + ".")
        if todo and todo != [_short(instruction, MAX_ITEM)]:
            parts.append("Still to do: " + "; ".join(todo) + ".")
        names = {"thing": "'it' / 'that'", "search": "last search", "person": "'him' / 'her'", "file": "the file"}
        known = [f"{names.get(k, k)} = {_short(v, MAX_ITEM)}" for k, v in facts.items() if v]
        if known:
            parts.append("Meaning: " + ", ".join(known) + ".")
        if last:
            parts.append("Last actions: " + "; ".join(_short(a, MAX_ITEM) for a in last) + ".")
    return _short(" ".join(parts), MAX_SUMMARY)


def fill_in(text: str) -> str:
    """ "open it" -> "open notepad" when "it" is known. Otherwise the text unchanged."""
    _expire()
    with _lock:
        thing, person = facts.get("thing"), facts.get("person")
    if thing and (m := _IT.match(text)):
        return f"{m[1]} {thing}"
    if person and _HIM.search(text):
        return _HIM.sub(person, text)
    return text
