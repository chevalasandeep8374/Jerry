"""Shared lightweight text helpers for transcript completeness, wake words, and safety."""
from __future__ import annotations

import re
import unicodedata

# Trailing nouns/fillers that clarify a target without changing command meaning.
BENIGN_SUFFIX_WORDS = {
    "button", "btn", "field", "box", "input", "checkbox", "link",
    "icon", "item", "option", "menu", "please", "now", "it",
}

# Polite/trailing qualifiers that don't make a complete instruction incomplete,
# though stripping them exposes incomplete endings like "Click the green, please".
_TRAILING_POLITE_WORDS = {"please", "now", "instead"}

# Words at the end of a phrase that strongly indicate the user isn't done speaking.
INCOMPLETE_ENDINGS = {
    "a", "an", "the", "to", "on", "in", "at", "for", "of", "with", "and",
    "or", "by", "from", "into", "onto", "my", "your",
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
    # Buttons and actions people say as one word ("Next", "Skip", "Accept", "Subscribe").
    "next", "previous", "skip", "accept", "subscribe", "continue", "ok", "okay", "play",
    "pause", "mute", "unmute", "reload", "save", "close", "minimize", "maximize", "undo",
    "redo", "copy", "paste", "like", "share", "retry", "home",
}

# Two-word endings that look cut off ("in", "all", "more") but are complete UI phrases.
_COMPLETE_ENDINGS = {
    ("sign", "in"), ("log", "in"), ("zoom", "in"), ("opt", "in"), ("check", "in"),
    ("select", "all"), ("accept", "all"), ("reject", "all"), ("see", "all"), ("show", "all"),
    ("view", "all"), ("show", "more"), ("see", "more"), ("read", "more"), ("load", "more"),
    ("turn", "on"), ("switch", "on"), ("it", "on"),
}
_PRONOUNS = {"it", "i", "you", "he", "she", "we", "they", "that", "which", "who"}
_AUX = {"was", "were", "am", "is", "are", "have", "had", "has"}
_CLAUSE_PREPOSITIONS = {"to", "on", "in", "at", "from", "with", "for", "of", "by", "into"}
# "Click on more", "Click all": a short button name right after the click verb.
_CLICK_VERBS = {"click", "tap", "press", "select", "on"}
_SHORT_BUTTON_NAMES = {"more", "all", "next", "new", "back", "in"}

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

# Optional polite/attention lead-ins that may precede a wake word.
_WAKE_LEAD_WORDS = {"hey", "ok", "okay", "हे", "ओके"}

# Explicit close STT transliterations / mishearings of "agent".
_CLOSE_WAKE_WORDS = {
    "agent", "agente", "agenta", "agents", "aigent", "ajent", "ejent",
    "egent", "adgent", "agant", "ajant", "agint", "agend", "agnt", "agen", "aygent",
    "एजेंट", "एजंट", "एजन्ट", "एजेन्ट", "एजट",
}

# Common English words that look superficially close in edit distance and must NOT wake.
_WAKE_FALSE_POSITIVES = {
    "isnt", "isn't", "arent", "aren't", "wont", "won't", "dont", "don't",
    "cant", "can't", "didnt", "didn't", "against", "urgent", "legend",
    "recent", "present", "parent", "student", "instant", "incident",
    "accent", "ancient", "agree", "agreed", "again", "around", "about",
    "event", "enter", "enjoy", "eight", "apart", "abort", "adapt",
    "adopt", "adult", "alert", "allot", "asset", "audit", "await",
    "giant", "grant", "meant", "saint", "scent", "spent", "went", "sent",
}

_TRAILING_WORD_PUNCT_RE = r"[\s,:\.\-!;।]*"

_TYPE_INTENT_RE = re.compile(
    r"(?:"
    r"\b(?:type|typing|write|writing|dictate|dictating|fill\s+(?:in|out)|enter\s+text|spell\s+out|search)\b"
    # "Log in with the username tester", "sign in as tester": the user name has to be typed
    r"|\b(?:log|sign)\s*(?:in|on)\s+(?:with|as|using)\b"
    r"|\bwith\s+(?:the|my)\s+(?:user\s*name|e-?mail(?:\s+address)?|name|login|message|subject)\b"
    r"|\b(?:open|go\s+to|goto|visit|navigate\s+to)\s+(?:the\s+|a\s+)?"
    r"(?:(?:https?://|www\.)\S+"
    r"|localhost\b\S*"
    r"|[a-z0-9-]+(?:\s+dot\s+|\.)(?:com|org|net|io|in|co|ai|dev|edu|gov|app|xyz|me|tv|uk)\b"
    r"|\S*\b(?:website|site|web\s+page|webpage|url)\b"
    r"|(?:google|youtube|gmail|github|wikipedia|reddit|chatgpt|amazon|linkedin|twitter|facebook|instagram|netflix|spotify|notion|figma|bing|yahoo)\b)"
    r")",
    re.IGNORECASE,
)

# High-consequence / side-effecting click targets that must NEVER be clicked twice by retries.
_NON_REPEATABLE_CLICK_RE = re.compile(
    r"\b(?:"
    r"send|sending|pay|paying|payment|buy|buying|order|ordering|"
    r"submit|submitting|delete|deleting|"
    r"checkout|confirm|confirming|purchase|purchasing|post|posting|"
    r"publish|publishing|transfer|transferring|book|booking|remove|removing"
    r")\b",
    re.IGNORECASE,
)

_MULTI_STEP_CLICK_RE = re.compile(
    r"\b(?:and|then|check|tick|uncheck|select|scroll|double|twice|two\s+times|2\s+times|three\s+times|3\s+times)\b",
    re.IGNORECASE,
)


def _strip_edge_punct(token: str) -> str:
    """Strip leading/trailing Unicode punctuation & symbols while keeping combining marks."""
    start = 0
    end = len(token)
    while start < end and unicodedata.category(token[start]).startswith(("P", "S")):
        start += 1
    while end > start and unicodedata.category(token[end - 1]).startswith(("P", "S")):
        end -= 1
    return token[start:end]


def _word_spans(text: str) -> list[tuple[str, int, int]]:
    """Return [(clean_lowercased_word, start_idx, end_idx), ...] preserving Unicode letters/marks."""
    out: list[tuple[str, int, int]] = []
    for m in re.finditer(r"\S+", text):
        cleaned = _strip_edge_punct(m.group(0))
        cleaned = "".join(
            ch for ch in cleaned if not unicodedata.category(ch).startswith(("P", "S"))
        ).lower()
        if cleaned:
            out.append((cleaned, m.start(), m.end()))
    return out


def normalize_words(text: str) -> list[str]:
    """Return lowercased Unicode-safe word tokens without punctuation."""
    return [w for w, _, _ in _word_spans(text)]


def normalize_text(text: str) -> str:
    """Return space-joined normalized words."""
    return " ".join(normalize_words(text))


def _edit_distance(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        curr = [i]
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            curr.append(min(curr[-1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = curr
    return prev[-1]


def _is_fuzzy_agent_token(raw_tok: str, clean_tok: str) -> bool:
    """True when token is 'agent' or a safe close transliteration/mishearing (not 'isn't')."""
    edge = _strip_edge_punct(raw_tok).lower()
    if not clean_tok:
        return False
    if edge in _WAKE_FALSE_POSITIVES or clean_tok in _WAKE_FALSE_POSITIVES:
        return False
    if edge in _CLOSE_WAKE_WORDS or clean_tok in _CLOSE_WAKE_WORDS:
        return True
    # Only allow 1-edit ASCII variations that look genuinely phonetically like "agent".
    if (
        clean_tok.isascii()
        and 4 <= len(clean_tok) <= 7
        and clean_tok[0] in ("a", "e")
        and ("g" in clean_tok or "j" in clean_tok)
        and _edit_distance(clean_tok, "agent") <= 1
    ):
        return True
    return False


def strip_leftover_prefix(text: str, previous_texts: list[str] | tuple[str, ...]) -> str:
    """Remove stale prior-utterance text prepended by cumulative server STT before wake checks."""
    cleaned = text.strip()
    if not cleaned or not previous_texts:
        return cleaned
    spans = _word_spans(cleaned)
    if not spans:
        return cleaned
    words = [w for w, _, _ in spans]

    # Try longest previous phrases first so full prior utterances strip before partial chunks.
    candidates = sorted(
        {p.strip() for p in previous_texts if p and p.strip()},
        key=lambda p: len(normalize_words(p)),
        reverse=True,
    )
    for prev in candidates:
        pw = normalize_words(prev)
        if not pw or len(words) <= len(pw):
            continue
        # Never strip a bare single wake word/starter off the front of a command.
        if len(pw) == 1 and (pw[0] in _WAKE_LEAD_WORDS or _is_fuzzy_agent_token(pw[0], pw[0])):
            continue
        if words[: len(pw)] == pw:
            cut = spans[len(pw) - 1][2]
            rest = cleaned[cut:].lstrip(" ,:.-!;।")
            if not rest:
                continue
            has_punct = prev.rstrip()[-1:] in ".?!।"
            has_wake = extract_wake_command(rest) is not None
            # Single-word fragments (e.g. "Open") only strip before a wake command, and
            # unpunctuated multi-word prefixes never match capitalized nouns (e.g. "Chrome").
            if has_wake or (len(pw) >= 2 and has_punct):
                return rest

    # Also catch partial tail leftover from the end of a previous utterance immediately
    # followed by a wake word (e.g. "save button. Agent, scroll down").
    for prev in candidates:
        pw = normalize_words(prev)
        if len(pw) < 2:
            continue
        max_k = min(len(pw), len(words) - 1)
        for k in range(max_k, 1, -1):
            if words[:k] == pw[-k:]:
                tail_str = cleaned[spans[k][1] :].strip()
                if extract_wake_command(tail_str) is not None:
                    return tail_str
    return cleaned


def extract_wake_command(
    text: str,
    wake_phrases: tuple[str, ...] = DEFAULT_WAKE_PHRASES,
) -> str | None:
    """Return command body if text starts with a wake word (or close match), '' if wake-only, else None."""
    cleaned = text.strip()
    if not cleaned:
        return None
    phrases = sorted((p.strip() for p in wake_phrases if p.strip()), key=len, reverse=True)
    # 1. Exact configured wake phrases first (supports custom WAKE_WORDS env overrides).
    alternatives = [r"[\s,]+".join(re.escape(w) for w in phrase.split()) for phrase in phrases]
    if alternatives:
        pattern = rf"^(?:{'|'.join(alternatives)})\b(?:{_TRAILING_WORD_PUNCT_RE}(.*))?$"
        m = re.match(pattern, cleaned, re.IGNORECASE | re.DOTALL)
        if m is not None:
            return (m.group(1) or "").strip()

    # 2. Safe fuzzy/multilingual wake matching when default "agent" wake mode is enabled.
    if any("agent" in p.lower() for p in phrases):
        spans = _word_spans(cleaned)
        if not spans:
            return None
        w0, s0, e0 = spans[0]
        raw0 = cleaned[s0:e0]
        idx_after_wake = None
        if _is_fuzzy_agent_token(raw0, w0):
            idx_after_wake = e0
        elif w0 in _WAKE_LEAD_WORDS and len(spans) >= 2:
            w1, s1, e1 = spans[1]
            raw1 = cleaned[s1:e1]
            if _is_fuzzy_agent_token(raw1, w1):
                idx_after_wake = e1
        if idx_after_wake is not None:
            rest = re.sub(rf"^{_TRAILING_WORD_PUNCT_RE}", "", cleaned[idx_after_wake:])
            return rest.strip()
    return None


def allows_type_text(instruction: str) -> bool:
    """True when the instruction asks to type, write, search, or open/go to a website."""
    return bool(_TYPE_INTENT_RE.search(instruction or ""))


def is_non_repeatable_click_intent(instruction: str) -> bool:
    """True when instruction triggers a side-effecting click that must never be repeated."""
    return bool(_NON_REPEATABLE_CLICK_RE.search(instruction or ""))


def is_single_target_non_repeatable_click(instruction: str) -> bool:
    """True for single-target side-effecting commands where at most one click is ever allowed."""
    if not is_non_repeatable_click_intent(instruction):
        return False
    if allows_type_text(instruction):
        return False
    return not bool(_MULTI_STEP_CLICK_RE.search(instruction or ""))


def _canonical_action_words(words: list[str]) -> list[str]:
    """Strip optional articles ('the') and up to 2 trailing benign UI nouns (keep >= 2 words when 2)."""
    core = [w for w in words if w != "the"] or list(words)
    stripped = 0
    while stripped < 2 and len(core) > 2 and core[-1] in BENIGN_SUFFIX_WORDS:
        core.pop()
        stripped += 1
    return core


def same_intent_meaning(a: str, b: str) -> bool:
    """True when two transcripts express the same command meaning (ignoring punctuation/benign nouns)."""
    aw = normalize_words(a)
    bw = normalize_words(b)
    if not aw or not bw:
        return aw == bw
    if aw == bw:
        return True
    # Keep exact wording for typing/search/website instructions where trailing words alter the payload.
    if allows_type_text(a) or allows_type_text(b):
        return False
    return _canonical_action_words(aw) == _canonical_action_words(bw)


def looks_complete_instruction(text: str) -> bool:
    """Return True if an utterance looks structurally complete (not cut off mid-sentence)."""
    w = normalize_words(text)
    if not w:
        return False
    # "Hey Jerry, open": the wake words say nothing about the command ("open" is unfinished).
    while len(w) > 1 and w[0] in ("hey", "jerry", "ok", "okay"):
        w = w[1:]
    while len(w) > 1 and w[-1] in _TRAILING_POLITE_WORDS:
        w = w[:-1]
    if len(w) == 1:
        return w[0] in STANDALONE_COMMANDS
    if (w[-2], w[-1]) in _COMPLETE_ENDINGS:
        return True
    if w[-2] in _CLICK_VERBS and w[-1] in _SHORT_BUTTON_NAMES:
        return True
    # "the page it links to", "the file I was working on": a pronoun, a verb, then the preposition.
    # The object came before ("the page"), so nothing is missing. "send it to" stays unfinished.
    if (len(w) >= 4 and w[-1] in _CLAUSE_PREPOSITIONS and w[-2] not in _PRONOUNS
            and (w[-3] in _PRONOUNS or (len(w) >= 5 and w[-4] in _PRONOUNS and w[-3] in _AUX))):
        return True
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


_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.?!।])\s+")
REPEAT_SENTENCE_WINDOW_S = 1.2
_ASR_FILLER_WORDS = frozenset({"the", "a", "an", "is", "are", "was", "were"})


def split_sentences(text: str) -> list[str]:
    """Split text at sentence-ending punctuation (. ? ! ।) while preserving order."""
    return [s.strip() for s in _SENTENCE_SPLIT_RE.split((text or "").strip()) if s.strip()]


def _sentence_matches(prev_sent: str, curr_sent: str, *, allow_loose: bool) -> bool:
    """True if curr_sent repeats or merely refines previously finished prev_sent."""
    pw = normalize_words(prev_sent)
    cw = normalize_words(curr_sent)
    if not pw or not cw:
        return False
    # Never treat a lone wake word/starter as a finished multi-word sentence to drop.
    if len(pw) == 1 and (pw[0] in _WAKE_LEAD_WORDS or _is_fuzzy_agent_token(pw[0], pw[0])):
        return False
    if pw == cw or not differs_in_meaning(prev_sent, curr_sent):
        return True
    if not allow_loose:
        return False
    if cw[: len(pw)] == pw or (len(cw) >= 2 and pw[: len(cw)] == cw):
        return True
    if len(cw) <= 2 and all(w in BENIGN_SUFFIX_WORDS or w in pw for w in cw):
        return True
    pw_core = [w for w in pw if w not in _ASR_FILLER_WORDS]
    cw_core = [w for w in cw if w not in _ASR_FILLER_WORDS]
    if len(pw_core) >= 2 and (pw_core == cw_core or (len(cw_core) >= len(pw_core) and cw_core[: len(pw_core)] == pw_core)):
        return True
    if len(pw) >= 2 and len(cw) >= 2:
        p_set, c_set = set(pw), set(cw)
        if len(p_set & c_set) / max(len(p_set), len(c_set)) >= 0.7:
            return True
    return False


def strip_finished_sentences(
    text: str,
    finished_entries: list[tuple[str, float]] | tuple[tuple[str, float], ...],
    now_ts: float,
) -> str:
    """Return only NEW text after any already-finished sentence in cumulative STT output."""
    cleaned = (text or "").strip()
    if not cleaned or not finished_entries:
        return cleaned

    sents = split_sentences(cleaned)
    # Reverse-scan so the rightmost finished sentence wins when STT strings several together.
    if len(sents) >= 2:
        for i in range(len(sents) - 1, -1, -1):
            is_last = i == len(sents) - 1
            for prev_sent, prev_ts in finished_entries:
                if is_last and (now_ts - prev_ts) > REPEAT_SENTENCE_WINDOW_S:
                    continue
                if _sentence_matches(prev_sent, sents[i], allow_loose=not is_last):
                    return "" if is_last else " ".join(sents[i + 1 :]).strip()
    elif len(sents) == 1:
        for prev_sent, prev_ts in finished_entries:
            if (now_ts - prev_ts) <= REPEAT_SENTENCE_WINDOW_S and _sentence_matches(
                prev_sent, sents[0], allow_loose=False
            ):
                return ""

    return strip_leftover_prefix(cleaned, [p for p, _ in finished_entries])
