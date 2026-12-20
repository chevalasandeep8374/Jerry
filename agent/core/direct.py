"""Direct commands: simple instructions that need no AI model, done exactly and at once.

    "open YouTube"           -> opens the installed app, or the website
    "close this tab"         -> Ctrl+W        "close this window" -> closes the window
    "search cats on YouTube" -> opens the search results
    "scroll down"            -> one scroll

Why: the model only sees a picture. Asked to "open YouTube" it clicked the desktop icon
that looked most like it and opened something else. Windows knows exactly which apps and
windows exist, so for these sentences we ask Windows and not the model.

This loop sits between listen and infer:  listen -> [direct] -> infer
A sentence it does not recognise (or a name it does not know) goes to infer unchanged.
DIRECT=0 turns it off.
"""
from __future__ import annotations

import asyncio
import os
import re
from concurrent.futures import Future, ThreadPoolExecutor
from urllib.parse import quote_plus

from agent.contracts import Command, Intent, LatestSlot, SharedState, now
from agent.core import desktop, execute

ENABLED = os.getenv("DIRECT", "1") == "1"
# Speech-to-text often sends "open anti" first and "open anti-gravity" ~0.5 s later. If a
# sentence could still grow into another command, wait this long for the correction.
SETTLE_S = float(os.getenv("DIRECT_SETTLE_S", "0.8"))
REPEAT_S = 1.5       # the same command again within this time is a correction, not a new one
SCROLL_AMOUNT = 700  # about 6 steps of the mouse wheel

SITES = {
    "youtube": "https://www.youtube.com",
    "google": "https://www.google.com", "google maps": "https://maps.google.com",
    "google drive": "https://drive.google.com", "google docs": "https://docs.google.com",
    "gmail": "https://mail.google.com", "chatgpt": "https://chatgpt.com",
    "github": "https://github.com", "linkedin": "https://www.linkedin.com",
    "facebook": "https://www.facebook.com", "instagram": "https://www.instagram.com",
    "whatsapp web": "https://web.whatsapp.com", "wikipedia": "https://www.wikipedia.org",
    "amazon": "https://www.amazon.in", "flipkart": "https://www.flipkart.com",
    "netflix": "https://www.netflix.com", "reddit": "https://www.reddit.com",
    "twitter": "https://x.com", "stack overflow": "https://stackoverflow.com",
}
SEARCH = {"google": "https://www.google.com/search?q=",
          "youtube": "https://www.youtube.com/results?search_query="}
THIS = {"", "this", "it", "that"}  # "close", "close this", ...


def clean(text: str) -> str:
    """Lower case, no end punctuation, no polite words around the command."""
    text = re.sub(r"[,!?;:\"]+", " ", text.lower())
    text = re.sub(r"\s+", " ", text).strip(" .")
    text = re.sub(r"^((please|just|now|actually|no|wait|ok|okay|can you|could you) )+", "", text)
    return re.sub(r"( (please|now|again|for me))+$", "", text)


def resolve_open(name: str, sites_only: bool = False) -> dict | None:
    """What to open for this name: an installed app, a known website or an address."""
    name = re.sub(r"^(up |the |a |my )+|( (app|application|website|site|page))+$", "", name)
    if not sites_only and (app := desktop.find_app(name)):
        return {"name": app, "target": app}
    for site, url in SITES.items():
        if desktop.squash(site) == desktop.squash(name):
            return {"name": site, "target": url}
    if not sites_only and (app := desktop.find_app_by_part(name)):
        return {"name": app, "target": app}
    address = name.replace(" dot ", ".").replace(" ", "")
    if re.fullmatch(r"([a-z0-9-]+\.)+(com|org|net|in|io|ai|dev|co|edu|gov)", address):
        return {"name": address, "target": f"https://{address}"}
    return None


def resolve_close(name: str) -> dict | None:
    """Which window or tab to close. None = no such window."""
    windows = desktop.list_windows()
    name = re.sub(r"^(the |my |current )+|( (app|application|website|site))+$", "", name)
    this = re.fullmatch(r"(?:(?:this|that|the|current) )*(tab|window|app|browser|)", name)
    if name in THIS or this:
        if not windows:
            return None
        win, what = windows[0], this[1] if this else ""
        if not what:  # just "close this": in a browser only the tab, not all tabs
            what = "tab" if win.is_browser else "window"
        if what == "browser" and not win.is_browser:
            return None
        what = "tab" if what == "tab" else "window"
    else:
        found = desktop.find_window(re.sub(r" (tab|window)$", "", name), windows)
        if not found:
            return None
        win, what = found
    return {"what": what, "title": win.title, "hwnd": win.hwnd}


def resolve(text: str) -> tuple[str, dict] | None:
    """Sentence -> (command kind, args), or None if the model has to handle it."""
    text = clean(text)

    if m := re.fullmatch(r"(?:scroll|page) (down|up)(?: (?:a )?(?:little|bit|more|little bit))?", text):
        amount = -SCROLL_AMOUNT if m[1] == "down" else SCROLL_AMOUNT
        return "scroll", {"x": 500, "y": 500, "amount": amount}

    search = (re.fullmatch(r"(?:open|go to) (?:the )?(?P<where>google|youtube) and search (?:for )?(?P<what>.+)", text)
              or re.fullmatch(r"search (?:on |in )?(?P<where>google|youtube) for (?P<what>.+)", text)
              or re.fullmatch(r"search (?:for )?(?P<what>.+?) (?:on|in) (?P<where>google|youtube)", text)
              or re.fullmatch(r"(?:search(?: for)?|google) (?P<what>.+)", text))
    if search:
        where = search.groupdict().get("where") or "google"
        return "open", {"name": f"{where} search: {search['what']}",
                        "target": SEARCH[where] + quote_plus(search["what"])}

    if m := re.fullmatch(r"(open|launch|start|go to|visit) (.+)", text):
        args = resolve_open(m[2], sites_only=m[1] in ("go to", "visit"))
        return ("open", args) if args else None

    if m := re.fullmatch(r"(?:close|quit|exit)(?: (.+))?", text):
        args = resolve_close(m[1] or "")
        return ("close", args) if args else None
    return None


def may_continue(text: str) -> bool:
    """True if the sentence could be the first half of another command."""
    text = clean(text)
    if text == "scroll" or re.match(r"(search|google|open google and|open youtube and)\b", text):
        return True  # free text: more words can always follow
    if m := re.fullmatch(r"close(?: (.+))?", text):
        return (m[1] or "") in THIS  # "close this" ... "tab"
    if m := re.fullmatch(r"(?:open|launch|start|go to|visit) (?:the )?(.+)", text):
        said, now_opens = desktop.squash(m[1]), resolve_open(m[1])
        return any(desktop.squash(known).startswith(said) and resolve_open(known) != now_opens
                   for known in [*SITES, *desktop.apps])
    return False


def start_loading(state: SharedState) -> Future:
    """Read the app list in its own thread (2-4 s). main.py starts this first of all."""
    def load() -> None:
        try:
            desktop.load_apps()
            desktop.list_windows()  # warm up: the first call is slow
        except Exception as exc:  # websites, close and scroll still work
            state.metrics.log("direct_error", error=f"no app list: {exc}"[:200])
        state.metrics.log("direct_ready", apps=len(desktop.apps))

    return ThreadPoolExecutor(1, thread_name_prefix="direct").submit(load)


async def run(spoken: LatestSlot[Intent], state: SharedState, loading: Future) -> None:
    """Read what listen heard; do it directly, or pass it on to infer (state.intent)."""
    seen, last, last_t = 0, None, 0.0
    while True:
        intent = await spoken.get_newer(seen)
        seen = spoken.seq
        if intent.final and re.match(r"(open|launch|start)( \S+){1,4}$", clean(intent.text)):
            await asyncio.wrap_future(loading)  # right after startup: "open <app>" needs the app list, nothing else does
        if intent.final and may_continue(intent.text):
            try:
                await asyncio.wait_for(spoken.get_newer(seen), SETTLE_S)
                continue  # corrected or continued: use the new sentence
            except asyncio.TimeoutError:
                pass

        action = resolve(intent.text)
        if action is None:
            state.intent.put(intent)
            state.state_changed.set()
            continue
        if not intent.final:
            continue  # ours, but the user is still speaking

        # An empty intent tells infer: forget the previous task, the model has nothing to do.
        state.cancel_all("direct command")
        state.intent.put(Intent(text="", version=intent.version, final=True, ts=intent.ts))
        state.state_changed.set()
        if action == last and now() - last_t < REPEAT_S:
            continue
        last, last_t = action, now()

        frame = state.latest_frame.get()
        frame_id = frame.id if frame else 0
        for kind, args in (action, ("done", {})):
            cmd = Command(kind, args, frame_id, intent.version, now())
            state.metrics.log("command_parsed", mode="direct", kind=kind, args=args,
                              frame_id=frame_id, intent_version=intent.version)
            # Straight to the executor (same checks, log and worker thread), not through
            # the queue: infer empties the queue when it cancels its old work.
            if not await execute.handle(cmd, state):
                break
