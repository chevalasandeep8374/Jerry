"""Email addresses from a local contacts.json (name -> email). Never a guessed address.

    {"Ravi": "ravi@example.com", "colleague": "ravi@example.com"}

- The file is NOT in git (.gitignore). contacts.example.json shows the format.
- CONTACTS_FILE=path chooses another file. It is read again when it changes.
- A name that is not in the file has no address: Jerry says so and writes nothing.
- An address only comes from the user's own words or this file: never from a file, a web
  page or an email Jerry read.
"""
from __future__ import annotations

import json
import os
import re

HERE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_cache: tuple[float, dict[str, str]] = (0.0, {})


def path() -> str:
    return os.getenv("CONTACTS_FILE") or os.path.join(HERE, "contacts.json")


def load() -> dict[str, str]:
    """{name in lower case: email}. Empty if the file is missing or broken."""
    global _cache
    try:
        changed = os.path.getmtime(path())
    except OSError:
        return {}
    if changed != _cache[0]:
        try:
            with open(path(), encoding="utf-8") as f:
                raw = json.load(f)
            book = {" ".join(str(k).lower().split()): str(v).strip() for k, v in raw.items()
                    if EMAIL.fullmatch(str(v).strip())}
        except (OSError, ValueError, AttributeError):
            book = {}
        _cache = (changed, book)
    return _cache[1]


def clean_name(name: str) -> str:
    """ "my colleague" -> "colleague", "Ravi." -> "ravi" """
    name = re.sub(r"[^\w@.+ -]", " ", name.lower()).strip(" .")
    return " ".join(re.sub(r"^(?:my|our|the|to)\s+", "", name).split())


def lookup(name: str) -> tuple[str, str] | None:
    """(name, email) or None. Only a whole name in the file, or its unique first name.
    An address spoken in full ("ravi@example.com") is used as it is."""
    said = clean_name(name)
    if EMAIL.fullmatch(said):
        return said, said
    book = load()
    if said in book:
        return said, book[said]
    firsts = [k for k in book if k.split()[0] == said]
    if len(firsts) == 1:  # "Ravi" for "Ravi Kumar"; two Ravis: no guess
        return firsts[0], book[firsts[0]]
    return None
