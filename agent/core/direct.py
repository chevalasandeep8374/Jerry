"""Direct commands: simple instructions that need no AI model, done exactly and at once.

    "open YouTube"           -> opens the installed app, or the website
    "close this tab"         -> Ctrl+W        "close this window" -> closes the window
    "search cats on YouTube" -> opens the search results
    "scroll down"            -> one scroll
    "click on Save"          -> the button with that name (buttons.py, only in the Jerry app)
    "minimize this window", "pause the video", "increase the volume", "set the volume to 60"
    "play the next song", "skip this song", "previous song"
    "make it full screen"    -> F (YouTube) or F11;  "escape from full screen" -> Esc (YouTube) or F11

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
from agent.core import buttons, desktop, execute, files, mail, media, memory, observe

ENABLED = os.getenv("DIRECT", "1") == "1"
# Speech-to-text often sends "open anti" first and "open anti-gravity" ~0.5 s later. If a
# sentence could still grow into another command, wait this long for the correction.
# In two live sessions the slowest correction came after 0.40 s.
SETTLE_S = float(os.getenv("DIRECT_SETTLE_S", "0.6"))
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
# "the video", "this song", "it"
_MEDIA = r"(?:(?:the |this |my )?(?:video|song|music|movie)|it|this)"
_VOLUME = r"(?:(?:the|my|system|laptop|computer) )*(?:volumes?|sounds?|audio)"
_A_BIT = r"(?: (?:a )?(?:little bit|little|bit|lot|more))*"
# Keys that mean the same in every program, and shortcuts that every browser knows.
KEYS = {"enter": "enter", "return": "enter", "tab": "tab", "space": "space", "backspace": "backspace"}
# "press 7" / "press seven" (Calculator, a menu, a video's number keys): that one key
KEYS.update({str(d): str(d) for d in range(10)})
KEYS.update(zip("zero one two three four five six seven eight nine".split(), map(str, range(10))))
BROWSER_KEYS = {"reload": ["ctrl", "r"], "refresh": ["ctrl", "r"], "go back": ["alt", "left"],
                "go forward": ["alt", "right"], "next tab": ["ctrl", "tab"],
                "previous tab": ["ctrl", "shift", "tab"], "new tab": ["ctrl", "t"], "open new tab": ["ctrl", "t"],
                "zoom in": ["ctrl", "="], "zoom out": ["ctrl", "-"], "reset zoom": ["ctrl", "0"]}
LEVELS = {"full": 100, "max": 100, "maximum": 100, "half": 50, "zero": 0}
READ_ALOUD = 400  # "read the file": Jerry reads this many characters aloud
THIS = {"", "this", "it", "that"}  # "close", "close this", ...
# Words that start a second step after "search ... and": then it is not just a search
_NEXT_STEP = ("set|open|click|play|send|share|download|save|type|make|post|change|copy|put|add|go|"
              "select|choose|show|tell|write|upload|use|start|close")
# "make it full screen": YouTube's own key in a YouTube tab, otherwise the window (F11)
_FULL_SCREEN = r"(?:(?:make|put|turn) (?:it|this|the video|this video) (?:to |in |into )?(?:a )?|go |enter )?full ?screen(?: mode)?"
_EXIT_FULL_SCREEN = r"(?:exit|leave|escape|close|quit|get out of)(?: from)?(?: the)? full ?screen(?: mode)?"


def clean(text: str) -> str:
    """Lower case, no end punctuation, no polite words around the command."""
    text = re.sub(r"[,!?;:\"]+", " ", text.lower())
    text = re.sub(r"\s+", " ", text).strip(" .")
    if m := re.fullmatch(r"(.+?)(?:[ .]+\1)+", text):  # "pause. pause." -> "pause"
        text = m[1]
    text = re.sub(r"^((please|just|now|actually|no|wait|ok|okay|can you|could you) )+", "", text)
    return re.sub(r"( (please|now|again|also|too|for me))+$", "", text)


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


def resolve_window(name: str) -> dict | None:
    """Which window (or browser tab) is meant: "this", "the window", "YouTube". None = not found."""
    windows = desktop.list_windows()
    name = re.sub(r"^(the |my |current )+|( (app|application|website|site))+$", "", name)
    this = re.fullmatch(r"(?:(?:this|that|the|current) )*(tab|window|app|browser|screen|)", name)
    if name in THIS or this:
        if not windows or windows[0].hwnd != desktop.foreground():
            return None  # the window in front is the desktop or the agent's own: never close the one behind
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


def resolve_volume(text: str) -> dict | None:
    """"increase the volume" -> {"change": 10}, "set the volume to 60" -> {"level": 60}"""
    if m := re.fullmatch(rf"(mute|unmute)(?: (?:{_VOLUME}|it|this|the laptop|the computer))?", text):
        return {"mute": m[1] == "mute"}
    m = (re.fullmatch(rf"(?P<verb>set|change|put|increase|raise|decrease|lower|reduce|turn up|turn down|turn) "
                      rf"{_VOLUME}(?P<way> up| down)?(?P<rest>.*)", text)
         or re.fullmatch(r"(?P<verb>volume)(?P<way> up| down)?(?P<rest>.*)", text))
    if not m:
        return None
    number = re.fullmatch(r" (?:(to|at|by) )?(\d+|full|max|maximum|half|zero)(?: ?%| percent)?", m["rest"])
    if number and number[1] != "by":
        return {"level": min(LEVELS.get(number[2]) if number[2] in LEVELS else int(number[2]), 100)}
    up = m["verb"] in ("increase", "raise", "turn up") or m["way"] == " up"
    down = m["verb"] in ("decrease", "lower", "reduce", "turn down") or m["way"] == " down"
    if up == down or not (number or re.fullmatch(_A_BIT, m["rest"])):
        return None  # no direction, or words we do not understand
    step = int(number[2]) if number and number[2].isdigit() else media.VOLUME_STEP
    return {"change": step if up else -step}


def resolve_mail(text: str) -> tuple[str, dict] | None:
    """ "email Ravi saying ..." -> a Gmail draft, or Jerry says what is missing (never a guessed address)."""
    found = mail.draft(text)
    if found is None:
        return None
    if isinstance(found, str):
        return "say", {"text": found, "problem": True}
    mail.last = found
    return "open", {"name": "Gmail", "target": found.url(), "to": found.to_name, "email": found.to,
                    "subject": found.subject, "file": found.file, "body_chars": len(found.body)}


def resolve_read(text: str) -> tuple[str, dict] | None:
    """ "read the file notes.txt" -> Jerry reads its start aloud. Read-only, allowed folders only."""
    m = re.fullmatch(r"(?:read|read out|read me|what does|what's in|show me what's in) (.+?)(?: say| says)?", text)
    wanted = files.request(m[1]) if m else None
    if not wanted:
        return None
    found = files.find(*wanted)
    if not found:
        return "say", {"text": f"I could not find {wanted[0] or 'that file'} in your allowed folders.", "problem": True}
    if len(found) > 1 and not wanted[0]:
        names = ", ".join(os.path.basename(p) for p in found[:4])
        return "say", {"text": f"There are {len(found)} files: {names}. Say which one.", "problem": True}
    name = os.path.basename(found[0])
    content = " ".join(files.read(found[0]).split())
    return "say", {"text": f"{name}: {content[:READ_ALOUD]}" if content else f"{name} is empty.", "file": name}


def site_in_front() -> str | None:
    """"youtube" or "google" if that is the browser tab in front (where "search ..." should go)."""
    windows = desktop.list_windows()
    if windows and windows[0].is_browser:
        title = windows[0].title.lower()
        return next((site for site in ("youtube", "google") if site in title), None)
    return None


def resolve(text: str) -> tuple[str, dict] | None:
    """Sentence -> (command kind, args), or None if the model has to handle it."""
    said, text = text, clean(text)
    # "open it", "close that": "it" is the last thing named (memory), not just the window in front
    if (filled := memory.fill_in(said)) != said and (action := resolve(filled)):
        return action

    if (action := resolve_mail(said)) or (action := resolve_read(text)):
        return action

    if m := re.fullmatch(r"(?:scroll|page) (down|up)(?: (?:a )?(?:little|bit|more|little bit))?", text):
        amount = -SCROLL_AMOUNT if m[1] == "down" else SCROLL_AMOUNT
        return "scroll", {"x": 500, "y": 500, "amount": amount}

    if (m := re.fullmatch(r"(?:press|hit)(?: the)? (\w+)(?: key| button)?", text)) and m[1] in KEYS:
        return "key", {"keys": [KEYS[m[1]]]}
    keys = BROWSER_KEYS.get(re.sub(r"^(switch to|go to)(?= (?:the )?(?:next|previous))|\b(the|this|a|page|website)\b", "", text)
                            .replace("  ", " ").strip())
    if keys:
        windows = desktop.list_windows()
        return ("key", {"keys": keys}) if windows and windows[0].is_browser else None

    search = (re.fullmatch(r"(?:open|go to) (?:the )?(?P<where>google|youtube) and search (?:for )?(?P<what>.+)", text)
              or re.fullmatch(r"search (?:on |in )?(?P<where>google|youtube) for (?P<what>.+)", text)
              or re.fullmatch(r"search (?:for )?(?P<what>.+?) (?:on|in) (?P<where>google|youtube)", text)
              or re.fullmatch(r"(?:search(?: for)?|google) (?P<what>.+)", text))
    if search and re.search(rf"\band (?:then )?(?:{_NEXT_STEP})\b", search["what"]):
        return None  # "search a picture and set it as my status": two steps, the model plans them
    if search:
        # Not said where: YouTube if YouTube is in front (the user's live test: "search Mahesh
        # Babu songs" on YouTube went to Google), else Google.
        where = search.groupdict().get("where") or site_in_front() or "google"
        return "open", {"name": f"{where} search: {search['what']}",
                        "target": SEARCH[where] + quote_plus(search["what"])}

    # before "go to <website>": "go to the previous song"
    if m := re.fullmatch(r"(?:(?:play|go to) (?:the )?(next|previous)|(skip)(?: (?:this|the))?)"
                         r" (?:song|video|track|one)", text):
        if media.has_media():
            return "media", {"action": "previous" if m[1] == "previous" else "next"}

    if m := re.fullmatch(r"(open|launch|start|go to|visit) (.+)", text):
        args = resolve_open(m[2], sites_only=m[1] in ("go to", "visit"))
        return ("open", args) if args else None

    leave = re.fullmatch(_EXIT_FULL_SCREEN, text)  # before "close": "exit full screen" is no window
    if leave or re.fullmatch(_FULL_SCREEN, text):
        windows = desktop.list_windows()
        if not windows or windows[0].hwnd != desktop.foreground():
            return None
        youtube = windows[0].is_browser and "youtube" in windows[0].title.lower()
        if youtube:  # F switches the video to full screen and back; Esc only leaves it
            return "key", {"keys": ["escape"] if leave else ["f"]}
        return "key", {"keys": ["f11"]}  # F11 switches the window both ways

    if m := re.fullmatch(r"(?:close|quit|exit)(?: (.+))?", text):
        args = resolve_window(m[1] or "")
        return ("close", args) if args else None

    if m := re.fullmatch(r"(?:switch to|go back to|change to|bring up) (?:the )?(.+)", text):
        if args := resolve_window(m[1]):  # "switch to the next tab" was a key above
            return "switch", {"title": args["title"], "hwnd": args["hwnd"]}
        args = resolve_open(m[1])  # not open yet: open it
        return ("open", args) if args else None

    if m := re.fullmatch(r"minimi[sz]e(?: (.+))?", text):
        if re.fullmatch(r"(all|everything)( the)?( windows| apps)?", m[1] or ""):
            return "key", {"keys": ["win", "m"]}
        args = resolve_window(m[1] or "")
        return ("minimize", {"title": args["title"], "hwnd": args["hwnd"]}) if args else None

    if re.fullmatch(rf"pause(?: {_MEDIA})?|stop {_MEDIA}", text) and media.has_media():
        return "media", {"action": "pause"}
    if re.fullmatch(rf"(play|resume)(?: {_MEDIA})?", text) and media.has_media():
        return "media", {"action": "play"}  # nothing to resume: the model finds the video

    args = resolve_volume(text)
    return ("volume", args) if args else None


def window_request(text: str) -> tuple[str, str, str] | None:
    """What was SAID about a window: "close the YouTube tab" -> ("close", "youtube", "tab")"""
    m = re.fullmatch(r"(close|quit|exit|minimi[sz]e)(?: (.+))?", clean(text))
    if not m:
        return None
    small = ("the", "my", "this", "that", "it", "current", "app", "application", "website", "site")
    words = [w for w in (m[2] or "").split() if w not in small]
    what = words.pop() if words and words[-1] in ("tab", "window") else ""
    if m[1].startswith("minimi"):
        return "minimize", " ".join(words), ""  # a tab cannot be minimized: always the window
    return "close", " ".join(words), what


def is_repeat(said: tuple[str, str, str] | None, done: tuple[str, str, str] | None) -> bool:
    """Is this the sentence we just acted on, sent again by speech-to-text?

    Compare the words and not the window: after "close this tab" another tab is in front, so
    the same sentence would now mean the next tab, and one command would close two.
    """
    return bool(said and done) and said[:2] == done[:2] and said[2] in ("", done[2])


def may_continue(text: str) -> bool:
    """True if the sentence could be the first half of another command."""
    text = clean(text)
    if text in ("scroll", "play", "minimize", "minimise") or re.match(r"(search|google|open google and|open youtube and)\b", text):
        return True  # free text: more words can always follow
    if (asked := mail.parse(text)) and not asked["rest"] and not asked["what"]:
        return True  # "email Ravi" ... "saying I am late"
    if mail.NO_ONE.fullmatch(text):
        return True  # "write an email" ... "for my colleague"
    if m := re.fullmatch(r"close(?: (.+))?", text):
        return (m[1] or "") in ("", "this", "that")  # "close this" ... "tab". "close it" ends there.
    if m := re.fullmatch(r"(?:open|launch|start|go to|visit) (?:the )?(.+)", text):
        said, now_opens = desktop.squash(m[1]), resolve_open(m[1])
        # "open WhatsApp" opens the installed app: the website "WhatsApp Web" is no reason to wait.
        longer = desktop.apps if desktop.find_app(m[1]) else [*SITES, *desktop.apps]
        return any(desktop.squash(known).startswith(said) and resolve_open(known) != now_opens
                   for known in longer)
    return False


def start_loading(state: SharedState) -> Future:
    """Read the app list in its own thread (2-4 s). main.py starts this first of all."""
    def load() -> None:
        buttons.warm_up()
        try:
            desktop.load_apps()
            desktop.list_windows()  # warm up: the first call is slow
            media.has_media()
            media.get_volume()
        except Exception as exc:  # websites, close and scroll still work
            state.metrics.log("direct_error", error=f"no app list: {exc}"[:200])
        state.metrics.log("direct_ready", apps=len(desktop.apps))

    return ThreadPoolExecutor(1, thread_name_prefix="direct").submit(load)


async def run(spoken: LatestSlot[Intent], state: SharedState, loading: Future) -> None:
    """Read what listen heard; do it directly, or pass it on to infer (state.intent)."""
    seen, last, last_t = 0, None, 0.0
    last_said = None  # the last close / minimize / click: (what to do, name, "tab" or "window")

    async def corrected() -> bool:
        """Wait a moment: does speech-to-text send a longer or better sentence?"""
        try:
            await asyncio.wait_for(spoken.get_newer(seen), SETTLE_S)
            return True
        except asyncio.TimeoutError:
            return False

    while True:
        intent = await spoken.get_newer(seen)
        seen = spoken.seq
        if intent.final and re.match(r"(open|launch|start)( \S+){1,4}$", clean(intent.text)):
            await asyncio.wrap_future(loading)  # right after startup: "open <app>" needs the app list, nothing else does
        if intent.final and may_continue(intent.text) and await corrected():
            continue  # use the new sentence

        button = buttons.request(clean(intent.text)) if buttons.ENABLED else None
        said = ("click", button, "") if button else window_request(intent.text)
        if is_repeat(said, last_said) and now() - last_t < REPEAT_S:
            continue
        if re.match(r"(click|tap|press|select|open)\b", clean(intent.text)) and not intent.final:
            buttons.wake()
        action = resolve(intent.text)
        if action is None and button and intent.final:
            found = await buttons.find(button, state.metrics)
            if found and not found[1]:  # only a part of the button's name: maybe more words follow
                if await corrected():
                    continue
                found = await buttons.find(button, state.metrics)  # the page may have moved
            action = ("click", found[0]) if found else None
        if action is None:
            await observe.fresh_frame(state)  # pictures paused for a video: the model needs one now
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
        last_said = said and (*said[:2], action[1].get("what", ""))  # "close this" closed a tab or a window?

        frame = state.latest_frame.get()
        frame_id = frame.id if frame else 0
        for kind, args in (action, ("done", {})):
            cmd = Command(kind, args, frame_id, intent.version, now())
            state.metrics.log("command_parsed", mode="direct", kind=kind, args=args,
                              frame_id=frame_id, intent_version=intent.version)
            # Straight to the executor (same checks, log and worker thread), not through
            # the queue: infer empties the queue when it cancels its old work.
            if not await execute.handle(cmd, state):
                if kind == "click":  # e.g. the page moved at that moment: let the model look
                    state.intent.put(intent)
                    state.state_changed.set()
                break
