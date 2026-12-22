"""Click a button by its name, without the AI model.

"click on Save" -> ask Windows (UI Automation, the interface that screen readers use) for all
named buttons, links and text boxes of the front window. If exactly one fits, its position is
known: no picture and no model needed. If none or several fit, the model does it as before.

DIRECT_CLICK=1 turns it on. The SkyDive app does that; agent.main and the benchmark do not,
because they measure the model.
"""
from __future__ import annotations

import asyncio
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from agent.core import desktop, observe

ENABLED = os.getenv("DIRECT_CLICK", "0") == "1"
TIMEOUT_S = 0.4  # a window that needs longer: do not wait, let the model do it

# UI Automation numbers: https://learn.microsoft.com/windows/win32/winauto/uiauto-controltype-ids
TYPES = {50000: "button", 50002: "checkbox", 50003: "box", 50004: "box", 50005: "link", 50007: "item",
         50011: "item", 50013: "radio", 50019: "tab", 50031: "button"}  # 50003 list box, 50004 text box
NAME, RECT, TYPE, ENABLED_ID, OFFSCREEN = 30005, 30001, 30003, 30010, 30022
# Buttons with consequences go to the model, which has its own safety rules for them.
RISKY = set("pay buy order checkout purchase confirm delete remove send post publish submit transfer book "
            "erase format reset uninstall unsubscribe".split())
FILLER = {"the", "a", "an", "on", "this", "that"}
OTHER_NAMES = {"skip ad": ["skip ads", "skip"]}  # YouTube changes the text of this button


@dataclass(frozen=True)
class Button:
    name: str
    kind: str
    left: int
    top: int
    right: int
    bottom: int

    @property
    def center(self) -> tuple[int, int]:
        return (self.left + self.right) // 2, (self.top + self.bottom) // 2

    def contains(self, point: tuple[int, int]) -> bool:
        return self.left <= point[0] < self.right and self.top <= point[1] < self.bottom


def request(text: str) -> str | None:
    """"click on the save button" -> "save button", "skip the ad" -> "skip ad". None = not a click."""
    # "open jobs": direct.py tries apps and websites first, then a link with that name on the page.
    m = re.fullmatch(r"(?:click|tap|press|select|open) (.+)|(skip (?:the |this )?ads?|like (?:the |this )?video)", text)
    if not m:
        return None
    return " ".join(w for w in desktop.words(m[1] or m[2]) if w not in FILLER) or None


def choose(wanted: str, buttons: list[Button]) -> tuple[Button, bool] | None:
    """The one button the user means -> (button, has it exactly this name?). None = not sure."""
    said, kinds = wanted.split(), None
    if not said:
        return None
    if len(said) > 1 and said[-1] in ("bar", "box", "field"):
        said, kinds = said[:-1], {"box"}  # "search bar": the text box, not the search button
    elif len(said) > 1 and said[-1] in ("button", "link", "icon", "option"):
        said = said[:-1]
    if RISKY & set(said):
        return None
    # "Full screen (f)": YouTube adds the keyboard shortcut to the name. Nobody says it.
    named = [(b, desktop.words(re.sub(r"\s*\([^()]{1,15}\)$", "", b.name)))
             for b in buttons if not kinds or b.kind in kinds]

    for name in [" ".join(said), *OTHER_NAMES.get(" ".join(said), [])]:
        if found := [b for b, words in named if words == name.split()]:
            return _only_one(found, exact=True)
    if len(said) < 2:
        return None  # one word is too little to guess a longer name
    # A longer name: "like video" -> "like this video along with 200 other people".
    found = []
    for b, words in named:
        rest = iter(words)
        if words and words[0] == said[0] and all(w in rest for w in said) and not RISKY & set(words):
            found.append(b)
    return _only_one(found, exact=False) if found else None


def _only_one(found: list[Button], exact: bool) -> tuple[Button, bool] | None:
    """A link inside a list item is listed twice: take the inner one. Two places = not sure."""
    inner = min(found, key=lambda b: (b.right - b.left) * (b.bottom - b.top))
    return (inner, exact) if all(b.contains(inner.center) for b in found) else None


# ---------- Windows ----------

_thread = ThreadPoolExecutor(1, thread_name_prefix="buttons")  # UI Automation stays in one thread
_uia = _condition = _request = None
_waking = None  # the lookup started by wake()


def _connect() -> None:
    global _uia, _condition, _request
    sys.coinit_flags = 0  # like media.py: multi-threaded mode
    import comtypes
    import comtypes.client
    comtypes.CoInitializeEx(0)
    comtypes.client.GetModule("UIAutomationCore.dll")
    from comtypes.gen.UIAutomationClient import IUIAutomation
    uia = comtypes.client.CreateObject("{ff48dba4-60ef-4201-aa87-54103eef594e}", interface=IUIAutomation)
    types = [uia.CreatePropertyCondition(TYPE, t) for t in TYPES]
    condition = types[0]
    for one in types[1:]:
        condition = uia.CreateOrCondition(condition, one)
    for prop, value in ((OFFSCREEN, False), (ENABLED_ID, True)):
        condition = uia.CreateAndCondition(condition, uia.CreatePropertyCondition(prop, value))
    _request = uia.CreateCacheRequest()  # read all values in one go: one call per button would be slow
    for prop in (NAME, RECT, TYPE):
        _request.AddProperty(prop)
    _uia, _condition = uia, condition


def list_buttons(hwnd: int) -> list[Button]:
    """All visible, enabled, named controls of a window."""
    if _uia is None:
        _connect()
    found = _uia.ElementFromHandle(hwnd).FindAllBuildCache(4, _condition, _request)  # 4 = all levels below
    buttons = []
    for i in range(found.Length):
        e = found.GetElement(i)
        r = e.CachedBoundingRectangle
        if e.CachedName and r.right > r.left and r.bottom > r.top:
            buttons.append(Button(e.CachedName, TYPES[e.CachedControlType], r.left, r.top, r.right, r.bottom))
    return buttons


def on_top(button: Button) -> bool:
    """Is the button really what a click there would hit? A pop-up can cover it."""
    from ctypes.wintypes import POINT
    element, walker = _uia.ElementFromPoint(POINT(*button.center)), _uia.ControlViewWalker
    for _ in range(6):  # we may hit the text inside the button: go up a few levels
        if not element:
            return False
        r = element.CurrentBoundingRectangle
        if element.CurrentName == button.name and (r.left, r.top) == (button.left, button.top):
            return True
        element = walker.GetParentElement(element)
    return False


def _find(wanted: str) -> tuple[dict, bool] | None:
    windows = desktop.list_windows()
    chosen = choose(wanted, list_buttons(windows[0].hwnd)) if windows else None
    if not chosen or not on_top(chosen[0]):
        return None
    (x, y), (screen_w, screen_h) = chosen[0].center, observe.screen_size()
    if not (0 <= x < screen_w and 0 <= y < screen_h):
        return None  # on another monitor
    return {"x": round(x / (screen_w - 1) * 1000, 1), "y": round(y / (screen_h - 1) * 1000, 1),
            "name": chosen[0].name[:60]}, chosen[1]


def warm_up() -> None:
    """The first use is slow (about 1 s): do it at startup."""
    if ENABLED and sys.platform == "win32":
        _thread.submit(_connect)


def wake() -> None:
    """A browser prepares its list only after the first question (about 0.5 s): ask while the user still speaks."""
    global _waking
    if ENABLED and sys.platform == "win32" and (_waking is None or _waking.done()):
        _waking = _thread.submit(_find, "")


async def find(wanted: str, metrics) -> tuple[dict, bool] | None:
    """-> (click args, exact name?) or None: the model has to look."""
    if not ENABLED or sys.platform != "win32":
        return None
    try:
        return await asyncio.wait_for(asyncio.wrap_future(_thread.submit(_find, wanted)), TIMEOUT_S)
    except Exception as exc:  # too slow, window closed, UI Automation missing, ...
        metrics.log("button_lookup_failed", error=f"{type(exc).__name__}: {exc}"[:150])
        return None
