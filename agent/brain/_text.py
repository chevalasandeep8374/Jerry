"""Shared lightweight text helpers for transcript completeness, wake words, and safety."""
from __future__ import annotations

import re

# Trailing nouns/fillers that clarify a target without changing command meaning.
BENIGN_SUFFIX_WORDS = {
    "button", "btn", "field", "box", "input", "checkbox", "link", "tab",
    "icon", "item", "option", "menu", "page", "screen", "please", "now", "it",
}

# Polite/trailing qualifiers that don't make a complete instruction incomplete,
# though stripping them exposes incomplete endings like "Click the green, please".
_TRAILING_POLITE_WORDS = {"please", "now", "instead"}

# Words at the end of a phrase that strongly indicate the user isn't done speaking.
INCOMPLETE_ENDINGS = {
    "a", "an", "the", "to", "on", "in", "at", "for", "of", "with", "and",
    "or", "by", "from", "into", "onto", "that", "this", "my", "your",
    "his", "her", "its", "our", "their", "some", "any", "all", "both",
    "more", "no", "wait", "actually", "uh", "um",
    # Trailing adjectives/colors/modifiers before a UI noun:
    "green", "red", "blue", "orange", "yellow", "gray", "grey", "black",
    "white", "purple", "pink", "dark", "light",
    # Un-targetable trailing action verbs:
    "click", "double", "type", "press", "move", "drag", "check", "tick",
    "uncheck", "fill", "write",
}

# Single-word instructions complete on their own.
STANDALONE_COMMANDS = {
    "scroll", "stop", "done", "cancel", "enter", "escape", "back", "refresh",
}

# Modifiers that are incomplete after "the/a/my" ("Click the next"), unless used as nav/scroll direction.
_DET_MODIFIERS = {
    "big", "small", "large", "tiny", "little", "first", "second", "third",
    "last", "next", "new", "old", "other", "another", "same", "upper", "lower",
}
_NAV_DIRECTIONS = {"top", "bottom", "left", "right"}
_DETERMINERS = {"a", "an", "the", "my", "this", "that", "one", "another"}
_UNATTACHED_SECOND_VERBS = {"open", "close", "delete", "enter", "select", "save", "submit"}
_VERB_CONNECTORS = {"and", "then", "or", "double"}

# Default wake phrases checked by listen.py when ACTIVATION=wake.
DEFAULT_WAKE_PHRASES = (
    "hey agent",
    "ok agent",
    "okay agent",
    "agent",
)

_TYPE_INTENT_RE = re.compile(
    r"\b(?:type|typing|write|writing|dictate|dictating|fill\s+(?:in|out)|enter\s+text|spell\s+out)\b",
    re.IGNORECASE,
)


def extract_wake_command(
    text: str,
    wake_phrases: tuple[str, ...] = DEFAULT_WAKE_PHRASES,
) -> str | None:
    """Return command body if text starts with a wake word, '' if wake-only, else None."""
    cleaned = text.strip()
    if not cleaned:
        return None
    phrases = sorted((p.strip() for p in wake_phrases if p.strip()), key=len, reverse=True)
    # Match optional comma/space inside multi-word wake phrases like "OK, agent".
    alternatives = []
    for phrase in phrases:
        parts = [re.escape(w) for w in phrase.split()]
        alternatives.append(r"[\s,]+".join(parts))
    if not alternatives:
        return None
    pattern = rf"^(?:{'|'.join(alternatives)})\b(?:[\s,:\.\-!;]+(.*))?$"
    m = re.match(pattern, cleaned, re.IGNORECASE | re.DOTALL)
    if m is None:
        return None
    body = (m.group(1) or "").strip()
    return body


def allows_type_text(instruction: str) -> bool:
    """True only when the instruction explicitly asks to type/write/dictate text."""
    return bool(_TYPE_INTENT_RE.search(instruction or ""))


def normalize_words(text: str) -> list[str]:
    """Return lowercased alphanumeric word tokens without punctuation."""
    return re.sub(r"[^\w\s]", "", text.lower()).split()


def normalize_text(text: str) -> str:
    """Return space-joined normalized words."""
    return " ".join(normalize_words(text))


def looks_complete_instruction(text: str) -> bool:
    """Return True if an utterance looks structurally complete (not cut off mid-sentence)."""
    w = normalize_words(text)
    if not w:
        return False
    while len(w) > 1 and w[-1] in _TRAILING_POLITE_WORDS:
        w = w[:-1]
    if len(w) == 1:
        return w[0] in STANDALONE_COMMANDS
    if w[-1] in INCOMPLETE_ENDINGS:
        return False
    if w[-2] in _DETERMINERS and w[-1] in _DET_MODIFIERS:
        return False
    if w[-2] in _DETERMINERS and w[-1] in _NAV_DIRECTIONS and w[0] not in {"scroll", "go"}:
        return False
    if w[-2] in _VERB_CONNECTORS and w[-1] in _UNATTACHED_SECOND_VERBS:
        return False
    return len(" ".join(w)) >= 5


def differs_in_meaning(early_text: str, final_text: str) -> bool:
    """True when final_text changed or added meaningful words vs early_text."""
    ew = normalize_words(early_text)
    fw = normalize_words(final_text)
    if not fw:
        return False
    if ew == fw:
        return False
    if len(fw) > len(ew) and fw[: len(ew)] == ew:
        added = fw[len(ew) :]
        if len(added) <= 2 and all(w in BENIGN_SUFFIX_WORDS for w in added):
            return False
    return True
