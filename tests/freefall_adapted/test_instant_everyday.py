"""Everyday requests that need no model (agent/core/direct.py, agent/core/task.py).

Windows versions of Freefall's ten "everyday requests" (MIT, see THIRD_PARTY_NOTICES.md); the
requests are Freefall's ideas, the expected Windows actions are ours. A request that Jerry can
do with one key, one scroll or one app launch should not wait for the model (1-3 s); one that
reaches the model is slower, not wrong. "reload" in Notepad must never press a browser key.
Only the window list and the Start menu apps are faked; nothing runs (resolve only decides).
"""
from __future__ import annotations

import pytest

from agent.core import desktop, direct, media, task

CHROME = desktop.Window(1, "News - Google Chrome", "chrome")
NOTEPAD = desktop.Window(2, "todo.txt - Notepad", "notepad")
CALC = desktop.Window(3, "Calculator", "applicationframehost")
APPS = {"Google Chrome": "c", "Notepad": "n", "Calculator": "calc", "File Explorer": "e"}


@pytest.fixture
def pc(monkeypatch):
    def front(window):
        monkeypatch.setattr(desktop, "list_windows", lambda: [window, *(w for w in (CHROME, NOTEPAD, CALC) if w != window)])
        monkeypatch.setattr(desktop, "foreground", lambda: window.hwnd)
    monkeypatch.setattr(desktop, "load_apps", lambda: None)
    monkeypatch.setattr(media, "has_media", lambda *a, **k: False, raising=False)
    saved = dict(desktop.apps)
    desktop.apps.clear()
    desktop.apps.update(APPS)
    front(CHROME)
    yield front
    desktop.apps.clear()
    desktop.apps.update(saved)


def outcome(text: str):
    got = direct.resolve(text)
    return "model" if got is None else got


def test_scroll_down(pc):
    kind, a = outcome("scroll down")
    assert kind == "scroll" and a["amount"] < 0


def test_next_tab_in_chrome(pc):
    assert outcome("next tab") == ("key", {"keys": ["ctrl", "tab"]})


def test_open_calculator(pc):
    kind, a = outcome("open calculator")
    assert kind == "open" and a["target"] == "Calculator"


def test_switch_to_chrome(pc):
    pc(NOTEPAD)
    kind, a = outcome("switch to chrome")
    assert kind == "switch" and a["hwnd"] == CHROME.hwnd


def test_reload_in_notepad_presses_no_browser_key(pc):
    pc(NOTEPAD)
    got = outcome("reload")
    assert got == "model" or got[0] != "key", got


def test_zoom_in_in_chrome(pc):
    got = outcome("zoom in")
    assert got != "model" and got[0] == "key" and got[1]["keys"][0] == "ctrl", got


def test_press_7_in_calculator(pc):
    pc(CALC)
    assert outcome("press 7") == ("key", {"keys": ["7"]})


def test_open_downloads(pc):
    got = outcome("open downloads")
    assert got != "model", "the Downloads folder needs the model"


def test_open_two_apps_is_two_steps():
    steps, _ = task.split_steps("open chrome and notepad")
    assert [s.lower().rstrip(".") for s in steps] == ["open chrome", "open notepad"], steps


def test_open_then_calculate_is_two_steps():
    steps, _ = task.split_steps("open calculator and add 2 and 2")
    assert steps[0].lower().rstrip(".") == "open calculator" and len(steps) == 2, steps


@pytest.mark.xfail(reason="Jerry decided on purpose that 'type ...' goes to the model "
                          "(bench/test_direct.py: 'type Sandeep' -> model): it must first find the "
                          "right field. Kept to report the latency difference, not as a bug.", strict=True)
def test_type_hello_world(pc):
    assert outcome("type hello world") != "model"
