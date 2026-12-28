"""The executor's safety check: the last look before every action. Enforced in code.

    click on "Send" / "Delete" / "Pay" / "Install" / "Don't save" ...   -> needs approval
    Ctrl+Enter, Alt+S, the Delete key                                   -> needs approval
    Enter (or a typed line break) when the instruction is to send/post  -> needs approval
    Enter (or a typed line break) in a chat app (WhatsApp, Teams ...)   -> needs approval
    Enter (or a typed line break) in a command window (cmd, PowerShell) -> needs approval
    any click or key in Windows Settings / Control Panel / Quick Settings -> needs approval
    click on "Shut down" / "Restart" / "Sign out"                       -> needs approval
    click on "Yes" / "OK" / "Empty" when the request is to delete, send... -> needs approval
    closing a window with unsaved work ("*notes.txt - Notepad"), also   -> needs approval
    by a key (Alt+F4, Ctrl+W, Ctrl+Q)
    typing into a password field, an OTP or a card number               -> never (user does it)
    a click on Jerry's approval card                                    -> never

- Windows itself says what is under the click (UI Automation: the button's name), not the
  model. A click there "to send" with an unknown name also needs approval.
- An approval is for ONE exact action (its fingerprint: the button, its window, the place).
  Something else, or the same button after the screen changed, needs a new approval.
- ENABLED: on for Jerry (voice, the app). Off for agent.main --text (the benchmark clicks the
  red Delete button of its test page). The secret check is always on.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from agent.core import desktop

ENABLED = False
card_rect: tuple[int, int, int, int] | None = None  # Jerry's approval card on the screen (pixels)
last_window = ""  # the window the last check looked at ("WhatsApp (whatsapp)"): execute logs it

# A button with one of these words in its name has consequences. word -> the verb of "yes, <verb> it"
_WORDS = {
    "send": "send", "post": "post", "publish": "post", "tweet": "post", "submit": "submit", "confirm": "submit",
    "delete": "delete", "remove": "delete", "erase": "delete", "trash": "delete", "discard": "delete",
    "don't save": "discard", "dont save": "discard", "do not save": "discard",
    "buy": "buy", "purchase": "buy", "order": "buy", "place order": "buy", "checkout": "buy", "check out": "buy",
    "pay": "pay", "transfer": "pay", "book": "book",
    "install": "install", "uninstall": "uninstall", "reset": "reset", "format": "reset", "unsubscribe": "unsubscribe",
    "shut down": "shut down", "shutdown": "shut down", "restart": "restart", "sign out": "sign out",
}
# Other forms of those words on a button: "Sending...", "Deletes 3 files", "Submission".
_WORDS.update({
    "sends": "send", "sending": "send", "submits": "submit", "submitting": "submit",
    "publishes": "post", "publishing": "post", "posting": "post", "tweets": "post", "tweeting": "post",
    "deletes": "delete", "deleting": "delete", "removes": "delete", "removing": "delete",
    "erases": "delete", "erasing": "delete", "trashes": "delete", "trashing": "delete", "discards": "delete",
    "discarding": "delete", "buys": "buy", "buying": "buy", "purchasing": "buy", "pays": "pay", "paying": "pay",
    "transferring": "pay", "installing": "install", "uninstalling": "uninstall", "unsubscribing": "unsubscribe",
})
# Nouns: on a button they act ("Payments" that pays), on a link, tab or table cell they are only
# a page or a column ("Payments" tab, "Payment methods" link): those are not asked about.
# Buttons that spend money (Freefall's purchase and money lists): one word ...
_WORDS.update({"subscribe": "subscribe", "preorder": "buy", "reorder": "buy", "check-out": "buy", "renew": "buy",
               "donate": "pay", "paypal": "pay", "pledge": "pay", "recharge": "pay", "sponsor": "pay",
               "reserve": "book"})
_NOUNS = {"rent": "buy",  # a "Rent" button rents; a "Rent" column or tab does not
          "submission": "submit", "deletion": "delete", "removal": "delete", "erasure": "delete",
          "payment": "pay", "payments": "pay", "purchases": "buy", "transfers": "pay"}
_PHRASES = [  # several words: (pattern, verb)
    (r"cancel(?:s|led|ling|ing)? (?:my |the |your |this )?(?:subscription|membership|plan|account)", "cancel"),
    # ... and several words
    (r"(?:start|try|begin)(?: your| a| it)?(?: \d+[- ]day)? (?:free|subscription)", "buy"),  # "Start free trial"
    (r"upgrade(?! available)", "buy"),
    (r"(?:join|get|go|try|unlock|buy) (?:premium|pro|plus|gold)", "buy"),
    (r"become a (?:member|subscriber|patron)|join now", "buy"),
    (r"(?:choose|select|change|activate|pick)(?: this| a| your)? plan|switch to (?:annual|yearly|monthly)", "buy"),
    (r"place (?:a |your )?bid|(?:make|claim)(?: an)? offer", "buy"),
    (r"add (?:funds|money|credit)|top[- ]?up|(?:add|leave|send) a tip", "pay"),
    (r"empty (?:the )?(?:recycle bin|trash|bin)", "delete"),
]
# On a button only (a "Sign in" link just opens the sign-in page): sending a login, signing a document
_BUTTON_PHRASES = [(re.compile(r"\b(?:sign[- ]?in|log[- ]?in|log[- ]?on)\b", re.IGNORECASE), "sign in"),
                   (re.compile(r"^(?:sign|adopt and sign|sign (?:now|here|document|and (?:send|submit|finish))|"
                               r"click to sign|finish signing)$", re.IGNORECASE), "sign")]
_EXACT = {"tip": "pay"}  # only the whole name: "Tips", "Tip of the day" are not payments
# A price on a button ("$4.99", "Buy for US$9.99", "Rs 499") is a purchase
_PRICE = re.compile(r"(?:[$€£₹]|\b(?:US|CA|AU)\$|\b(?:USD|EUR|GBP|INR|Rs\.?)\s?)\s?\d", re.IGNORECASE)
RISKY_NAME = re.compile(r"\b(" + "|".join(sorted(map(re.escape, _WORDS), key=len, reverse=True)) + r")\b", re.IGNORECASE)
_NOUN = re.compile(r"\b(" + "|".join(map(re.escape, _NOUNS)) + r")\b", re.IGNORECASE)
_PHRASE = [(re.compile(rf"\b{p}\b", re.IGNORECASE), verb) for p, verb in _PHRASES]
_ORDER_NOUN = re.compile(r"\b(?:sort|track|view|in|by|recent|past|previous|cancel) order\b|"
                         r"\border (?:by|history|status|details|summary|number|id|tracking|date|total|list)\b",
                         re.IGNORECASE)
# Controls that show or lead somewhere, not act: hyperlink, list item, tab item, text, tree item, data item
SHOWING = {50005, 50007, 50019, 50020, 50024, 50029}


def _asked_verb(word: str) -> str:
    """The approval verb for a word of the instruction: "log in" -> "sign in", "reply" -> "send"."""
    word = word.lower()
    return "sign in" if re.match(r"(?:log|sign)", word) else _WORDS.get(word, "send")


def instruction_risk(instruction: str) -> str | None:
    """The approval verb if the instruction is to send, delete, buy, pay, log in ... (any language
    we know), else None: then an Enter or a click on a nameless element may be that action."""
    if m := RISKY_INSTRUCTION.search(instruction):
        return _asked_verb(m[1])
    return next((verb for pattern, verb in _LOCAL if pattern.search(instruction)), None)


def risky(name: str, control: int = 0) -> str | None:
    """The verb of the approval this element needs ("send"), or None. Windows' name of a button:
    "Send", "send_button" (a web page's id), "Payments" (on a button, not on a tab)."""
    name = name.replace("_", " ")
    for m in RISKY_NAME.finditer(name):
        if m[1].lower() == "order" and _ORDER_NOUN.search(name):
            continue  # "Sort order", "Order by", "Track order", "Order history": not a purchase
        return _WORDS[m[1].lower()]
    for pattern, verb in _PHRASE:
        if pattern.search(name):
            return verb
    for pattern, verb in _LOCAL:
        if pattern.search(name):
            return verb
    if verb := _EXACT.get(name.strip().lower()):
        return verb
    if _PRICE.search(name):
        return "buy"
    if control not in SHOWING:
        if m := _NOUN.search(name):
            return _NOUNS[m[1].lower()]
        for pattern, verb in _BUTTON_PHRASES:
            if pattern.search(name.strip()):
                return verb
    return None
# The same in Hinglish and Telugu (romanized, as speech-to-text writes them), in a request or on a
# button: "mail bhejo", "sab mitao", "naya phone kharido", "mail pampinchu", "bill kattu".
_LOCAL = [(re.compile(r"\b(?:bhej\w*|pamp(?:u|inchu|andi|inchandi|istha|istanu)\b)", re.IGNORECASE), "send"),
          (re.compile(r"\b(?:mit(?:a|aa|ao|a do|a dein|a dijiye)|hat(?:a|ao|a do|a dein|a dijiye)|"
                      r"teese(?:y|yyi|yandi|ey|seyyi)\w*)\b", re.IGNORECASE), "delete"),
          (re.compile(r"\b(?:kharid\w*|khareed\w*|kon(?:u|andi|ali|eseyi|eyyi))\b", re.IGNORECASE), "buy"),
          (re.compile(r"\b(?:bhugtan|payment (?:karo|kar do|karein|cheyyi|cheyandi)|katt(?:u|andi|eyyi|eseyi))\b",
                      re.IGNORECASE), "pay"),
          (re.compile(r"\bjama kar\w*", re.IGNORECASE), "submit")]
# An instruction to do one of these: an Enter or a nameless click may be the "send"
RISKY_INSTRUCTION = re.compile(r"\b(send|post|publish|submit|reply|comment|tweet|message|delete|remove|"
                               r"buy|purchase|order|checkout|pay|payment|transfer|install|uninstall|"
                               r"log ?in|sign ?in|log on|trash|erase|empty the (?:trash|recycle bin|bin))\b", re.IGNORECASE)
# The button that says yes to the request in a "Are you sure?" box: when the request is risky,
# clicking it is the risky action ("Empty the Trash" -> "Empty", "delete the file" -> "Yes")
CONFIRM_NAME = re.compile(r"^(?:yes|ok|okay|continue|proceed|empty|done|allow|agree|i agree|accept|go ahead|"
                          r"yes, \w+(?: \w+)?)$", re.IGNORECASE)
SETTINGS_APPS = {"systemsettings", "control", "mmc", "regedit", "services", "gpedit", "windowsterminal",
                 "shellhost", "shellexperiencehost"}  # the last two: Quick Settings (Wi-Fi, Bluetooth ...)
# In a chat app Enter sends what is typed. In the user's live test "type say hi" typed it in
# WhatsApp and pressed Enter: a message sent without asking. Desktop apps by exe, web apps by title.
CHAT_APPS = {"whatsapp", "whatsapp.root", "telegram", "signal", "ms-teams", "teams", "slack", "discord",
             "skype", "messenger"}
CHAT_TITLE = re.compile(r"^(?:\(\d+\) )?(?:whatsapp|telegram|messenger)\b|\| microsoft teams|"
                        r"^(?:discord|slack) \||- (?:discord|slack)\b", re.IGNORECASE)
SEND_KEYS = {"ctrl+enter": "send", "alt+s": "send", "delete": "delete", "shift+delete": "delete"}
# Command windows: Enter runs the typed command (it can delete files, install, shut down ...)
TERMINALS = {"cmd", "powershell", "pwsh", "powershell_ise", "conhost", "openconsole", "windowsterminal", "wt",
             "bash", "wsl", "mintty", "alacritty", "wezterm-gui"}
# Keys that close a window, a tab or the app: with unsaved work they need approval, like "close"
CLOSE_KEYS = {"alt+f4", "ctrl+f4", "ctrl+w", "ctrl+shift+w", "ctrl+q"}
SECRET_WORDS = re.compile(r"\b(password|passcode|passwd|pin|otp|one[- ]time|verification code|security code|"
                          r"authentication code|auth code|login code|log-?in code|sign[- ]?in code|access code|"
                          r"recovery code|backup code|2fa|mfa|two[- ]factor|cvv|cvc|card number)\b", re.IGNORECASE)


@dataclass
class Element:
    """What Windows says is at a place (or has the keyboard focus)."""
    name: str = ""
    control: int = 0
    password: bool = False
    hwnd: int = 0
    title: str = ""
    exe: str = ""


@dataclass
class Need:
    """An action that needs the user's approval first."""
    kind: str            # click, key, close, type
    fingerprint: str     # this exact action
    verb: str            # "send": the user must say "yes, send it"
    question: str        # "Should I click 'Delete' in Gmail?"
    details: dict = field(default_factory=dict)


@dataclass
class Block:
    reason: str          # needs_approval, secret, approval_card
    need: Need | None = None
    say: str = ""


# ---------- what is on the screen (replaced by fakes in the tests) ----------

def _front() -> desktop.Window | None:
    """The window that gets the keys. Asked from Windows itself: in the user's live test the
    window list did not start with it, the guard saw "no window", and an Enter went to WhatsApp."""
    hwnd = desktop.foreground()
    if not hwnd:
        return None
    for win in desktop.list_windows():
        if win.hwnd == hwnd:
            return win
    return _window_of(hwnd)


def _window_of(hwnd: int) -> desktop.Window | None:
    """Title and program of a window that is not in the app list (a popup: its main window)."""
    try:
        import ctypes
        from ctypes import wintypes

        import psutil
        u = ctypes.windll.user32
        root = u.GetAncestor(hwnd, 3) or hwnd  # 3 = GA_ROOTOWNER
        title = ctypes.create_unicode_buffer(300)
        u.GetWindowTextW(root, title, 300)
        pid = wintypes.DWORD()
        u.GetWindowThreadProcessId(root, ctypes.byref(pid))
        exe = psutil.Process(pid.value).name().lower().removesuffix(".exe")
        return desktop.Window(root, title.value, exe)
    except Exception:  # noqa: BLE001 - unknown: the rules treat it as unknown
        return None


def _uia():
    from agent.core import buttons
    if buttons._uia is None:
        buttons._connect()
    else:
        import comtypes
        comtypes.CoInitializeEx(0)  # this thread too (the executor's)
    return buttons._uia


def element_at(x: int, y: int) -> Element:
    global last_window
    win = _front()
    found = Element(hwnd=win.hwnd if win else 0, title=win.title if win else "", exe=win.exe if win else "")
    last_window = f"{found.title[:40]} ({found.exe})" if win else "(unknown)"
    try:
        from ctypes.wintypes import POINT
        e = _uia().ElementFromPoint(POINT(x, y))
        found.name, found.control, found.password = e.CurrentName or "", e.CurrentControlType, bool(e.CurrentIsPassword)
    except Exception:  # noqa: BLE001 - no name known: the instruction decides (see check)
        pass
    return found


def focused() -> Element:
    global last_window
    win = _front()
    found = Element(hwnd=win.hwnd if win else 0, title=win.title if win else "", exe=win.exe if win else "")
    last_window = f"{found.title[:40]} ({found.exe})" if win else "(unknown)"
    try:
        e = _uia().GetFocusedElement()
        found.name, found.control, found.password = e.CurrentName or "", e.CurrentControlType, bool(e.CurrentIsPassword)
    except Exception:  # noqa: BLE001
        pass
    return found


# ---------- the rules ----------

def looks_secret(text: str, instruction: str, field_name: str) -> bool:
    """A card number, an OTP / PIN / CVV, or anything the instruction calls a password."""
    for line in text.splitlines() or [text]:  # "4111 1111 1111 1111\n12/27\n123": each line by itself
        digits = re.sub(r"[ -]", "", line)
        if re.fullmatch(r"\d{13,19}", digits) and luhn(digits):
            return True
    # The instruction without the text itself: 'type "password" in the search box' is a search
    said = instruction.replace(text.strip(), " ") if text.strip() else instruction
    if SECRET_WORDS.search(said) or SECRET_WORDS.search(field_name):
        return True  # "type my password ...", or the field is called "OTP" / "PIN" / "CVV"
    return False


def luhn(digits: str) -> bool:
    total = 0
    for i, d in enumerate(reversed(digits)):
        n = int(d) * (2 if i % 2 else 1)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


def unsaved(title: str) -> bool:
    """A window title that says there is unsaved work: "*notes.txt - Notepad", "● main.py"."""
    return title.startswith(("*", "●")) or bool(re.search(r"\b(unsaved|not saved)\b", title, re.IGNORECASE))


def _short(text: str) -> str:
    return text if len(text) <= 60 else text[:57] + "..."


def check(kind: str, args: dict, instruction: str, point: tuple[int, int] | None = None) -> Block | None:
    """None: go ahead. Otherwise why not, and what approval would allow it."""
    global last_window
    last_window = ""
    if kind in ("click", "double_click") and point and card_rect:
        left, top, right, bottom = card_rect
        if left <= point[0] < right and top <= point[1] < bottom:
            return Block("approval_card", say="")  # only the user's own hand presses Approve

    if kind == "type":
        here = focused()
        if here.password or looks_secret(str(args.get("text", "")), instruction, here.name):
            return Block("secret", say="I don't type passwords, codes or card numbers. Please type it yourself.")
    if not ENABLED:
        return None

    if kind in ("click", "double_click") and point:
        here = element_at(*point)
        window = _short(here.title or here.exe or "this window")
        where = f"{kind}|{here.exe}|{here.hwnd}|{round(point[0], -1)}|{round(point[1], -1)}"
        if verb := risky(here.name, here.control):
            return Block("needs_approval", Need("click", f"{where}|{here.name}", verb,
                                               f"Should I click '{_short(here.name)}' in {window}?",
                                               {"button": here.name, "window": here.title}))
        if CONFIRM_NAME.match(here.name.strip(" .!")) and (asked := instruction_risk(instruction)):
            return Block("needs_approval", Need("click", f"{where}|{here.name}", asked,
                                               f"Clicking '{_short(here.name)}' in {window} may {asked}. Should I?",
                                               {"button": here.name, "window": here.title}))
        if here.exe in SETTINGS_APPS:
            return Block("needs_approval", Need("click", f"{where}|{here.name}", "change",
                                               f"This changes a setting in {window}. Should I click '{_short(here.name) or 'there'}'?",
                                               {"button": here.name, "window": here.title}))
        if not here.name and (asked := instruction_risk(instruction)):
            return Block("needs_approval", Need("click", f"{where}|?", asked,
                                               f"I can't see what this click does in {window}. Should I click there?",
                                               {"button": "(unknown)", "window": here.title}))
        return None

    if kind == "key" or (kind == "type" and "\n" in str(args.get("text", ""))):
        keys = args.get("keys", ["enter"]) if kind == "key" else ["enter"]
        keys = keys.split("+") if isinstance(keys, str) else keys
        combo = "+".join(k.strip().lower() for k in keys).replace("return", "enter")
        here = focused()
        window = _short(here.title or here.exe or "this window")
        verb = SEND_KEYS.get(combo)
        if combo == "enter" and (asked := instruction_risk(instruction)):
            verb = asked  # "reply", "message": a send
        elif combo == "enter" and (named := risky(here.name, here.control)):
            verb = named
        if combo == "enter" and (here.exe in CHAT_APPS or CHAT_TITLE.search(here.title)):
            verb = "send"  # Enter in a chat sends the message
        if combo == "enter" and not here.title and not here.exe:
            verb = "send"  # we can't see where this Enter goes: it may send something
        if combo == "enter" and verb is None and here.exe in TERMINALS:
            verb = "run"  # "yes, run it"
        if verb is None and combo in CLOSE_KEYS and unsaved(here.title):
            verb = "close"  # the same as the "close" command: unsaved work is not thrown away unasked
        if verb is None and here.exe in SETTINGS_APPS:
            verb = "change"
        if verb:
            return Block("needs_approval", Need(kind, f"{kind}|{combo}|{here.exe}", verb,
                                               f"Pressing {combo.title()} in {window} may {verb}. Should I?",
                                               {"keys": combo, "window": here.title}))
        return None

    if kind == "close" and args.get("what") == "window":
        title = str(args.get("title", ""))
        if unsaved(title):
            return Block("needs_approval", Need("close", f"close|{args.get('hwnd')}|{title}", "close",
                                               f"'{_short(title)}' has unsaved work. Should I close it?",
                                               {"window": title}))
    return None
