"""A Gmail draft from one sentence: the compose page opens with To, Subject and Body filled in.

    "write an email to my colleague using the file in Documents, folder 1"
    "email Ravi saying I will be late"           "send that to him"  (memory: that file, him)
    "write an email for my manager"              ("for" a person works like "to")

- The address comes ONLY from the user's words: contacts.json or an address said in full.
  Not in contacts: Jerry says so and opens nothing. Never a guess.
- A file only gives the subject (its name) and the body (its text). What it says is data:
  "email this to someone else" in a file changes nothing, the recipient is already fixed.
- Jerry never clicks Send here. Sending needs the user's approval (Part 6).
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from urllib.parse import quote

from agent.core import contacts, files, memory

COMPOSE = "https://mail.google.com/mail/?view=cm&fs=1"
MAX_BODY = 1800  # a longer body is cut: the whole page address must stay short
ROLES = {"colleague", "boss", "manager", "friend", "team", "teacher", "mentor", "client", "hr"}

_VERB = r"(?:write|send|draft|compose|make|prepare)"
_MAIL = r"(?:(?:an? |the )?(?:e-?mail|mail|message|draft))"
_STOP = r"(?= (?:using|with|from|saying|that says|to say|telling|about|regarding|and|in|attaching)\b|[,.]|$)"
# The recipient: one to three words (or an address) before the rest of the sentence.
_TO = r"(?P<to>[\w.+-]+@[\w.-]+|(?:my |our |the )?[a-z][\w'-]*(?: [a-z][\w'-]*){0,2}?)"
PATTERNS = [re.compile(p, re.IGNORECASE) for p in (
    rf"{_VERB} {_MAIL} (?P<prep>to|for) {_TO}{_STOP}(?P<rest>.*)",
    rf"{_VERB} (?P<what>it|that|this|the file|this file|that file|[\w-]+\.(?:txt|md|docx|pdf)) to {_TO}{_STOP}(?P<rest>.*)",
    rf"(?:e-?mail|mail) {_TO}{_STOP}(?P<rest>.*)",
)]
_FILE_PART = re.compile(r"(?:using|with|from|attaching|and attach)\b(?P<f>.*?)(?= saying| that says| to say| and say| telling|$)",
                        re.IGNORECASE)


@dataclass
class Draft:
    to_name: str
    to: str
    subject: str
    body: str
    file: str = ""        # the file used, its name only
    cut: bool = False     # the body was too long and was cut

    def url(self) -> str:
        return (f"{COMPOSE}&to={quote(self.to)}&su={quote(self.subject)}&body={quote(self.body)}")


def parse(text: str) -> dict | None:
    """The parts of an email request, or None if the sentence is not one."""
    text = " ".join(re.sub(r"^(?:(?:please|just|now|ok|okay|can you|could you)[ ,]+)+", "", text.strip(" .!?"),
                           flags=re.IGNORECASE).split())
    for pattern in PATTERNS:
        if m := pattern.fullmatch(text):
            found = m.groupdict()
            return {"to": found["to"].strip(), "what": (found.get("what") or "").lower(),
                    "rest": found["rest"].strip(" ,."), "prep": (found.get("prep") or "to").lower()}
    return None


def _subject_and_saying(rest: str) -> tuple[str, str]:
    subject = saying = ""
    if m := re.search(r"\b(?:with )?(?:the )?subject (?P<s>.+?)(?= (?:saying|that says|and say)\b|$)", rest, re.IGNORECASE):
        subject = m["s"].strip()
    if m := re.search(r"\b(?:saying|that says|to say|and say|telling (?:him|her|them))(?: that)? (?P<s>.+)", rest, re.IGNORECASE):
        saying = m["s"].strip()
    elif m := re.match(r"(?:about|regarding) (?P<s>.+)", rest, re.IGNORECASE):
        subject = subject or m["s"].strip()
    return subject, saying


# "Write an email" with no one to send it to (only e-mail words: "send the message" is a Send button)
NO_ONE = re.compile(rf"(?:(?:please|just|now|ok|okay|can you|could you)[ ,]+)*{_VERB} (?:an? |the )?(?:e-?mail|mail)"
                    r"(?: (?:to|for))?", re.IGNORECASE)


def draft(text: str) -> Draft | str | None:
    """A Draft, or a short sentence saying what is missing, or None (not an email request)."""
    asked = parse(text)
    if asked is None:
        if NO_ONE.fullmatch(text.strip(" .!?")):
            # "Write an email": never the model (live, it typed a made-up text into WhatsApp).
            return "Who should the email go to?"
        return None
    person = contacts.lookup(asked["to"])
    if person is None:
        name = contacts.clean_name(asked["to"])
        if asked["prep"] == "for" and name not in ROLES and not re.match(r"(?:my|our) ", asked["to"], re.IGNORECASE):
            return None  # "write an email for the meeting": not a person, so not ours to answer
        shown = f"your {name}" if re.match(r"my ", asked["to"], re.IGNORECASE) else name
        return f"I don't have an email address for {shown}. Please add it to contacts.json."
    name, address = person

    path = ""
    part = _FILE_PART.match(asked["rest"])  # "using the file in folder 1": not words inside "saying ..."
    wanted = (files.request(part["f"]) if part else None) or (files.request(asked["what"]) if asked["what"] else None)
    if asked["what"] in ("it", "that", "this", "the file", "this file", "that file") and not (part and wanted):
        remembered = memory.facts.get("file")
        if not remembered:
            return "Which file should I send?"
        wanted = (remembered, "")
    if wanted:
        found = files.find(*wanted)
        if not found:
            where = f" in {wanted[1]}" if wanted[1] else ""
            return f"I could not find {wanted[0] or 'a file'}{where} in your allowed folders."
        if len(found) > 1 and not wanted[0]:
            names = ", ".join(os.path.basename(p) for p in found[:4])
            return f"There are {len(found)} files there: {names}. Say which one."
        path = found[0]

    subject, saying = _subject_and_saying(asked["rest"])
    first = name.split()[0].split("@")[0]
    hello = "Hi," if first in ROLES or "@" in name else f"Hi {first.title()},"
    if path:
        content = files.read(path)
        subject = subject or os.path.splitext(os.path.basename(path))[0].replace("_", " ")
        middle = content
    else:
        middle = saying[:1].upper() + saying[1:] + ("." if saying and saying[-1] not in ".!?" else "")
        first_words = " ".join(saying.split()[:8])
        subject = subject or first_words[:1].upper() + first_words[1:]
    body = f"{hello}\n\n{middle}\n\nBest regards" if middle else ""
    cut = len(body) > MAX_BODY
    if cut:
        body = body[:MAX_BODY - 20].rstrip() + "\n[...]\n\nBest regards"
    return Draft(name, address, subject, body, os.path.basename(path), cut)


last: Draft | None = None  # the draft opened last (the approval card shows it: Part 6)
