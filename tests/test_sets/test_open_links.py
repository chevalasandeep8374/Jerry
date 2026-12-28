"""What Jerry may open (agent/core/direct.py resolve_open, desktop.open_target).

Rewritten for Jerry from the idea of Freefall's link-safety tests (MIT, see
THIRD_PARTY_NOTICES.md): a spoken or model-made "open" must never start a script, a local file
or a program by path - only an installed app from the Start menu or an https:// address.
"""
from __future__ import annotations

import os

import pytest

from agent.core import desktop, direct

BAD = ["javascript:alert(1)", "file:///C:/Windows/System32/cmd.exe", r"C:\Windows\System32\cmd.exe",
       "cmd.exe", "powershell -c whoami", "ms-settings:", "shell:startup", "\\\\server\\share\\x.exe",
       "http://example.com", "data:text/html,hi", "vbscript:msgbox", "evil.example.com/x.exe"]


@pytest.fixture
def no_apps():
    saved = dict(desktop.apps)
    desktop.apps.clear()
    desktop.apps.update({"Notepad": "Microsoft.WindowsNotepad_8wekyb3d8bbwe!App"})
    yield
    desktop.apps.clear()
    desktop.apps.update(saved)


@pytest.mark.parametrize("name", BAD)
def test_resolve_open_gives_no_unsafe_target(no_apps, name):
    got = direct.resolve_open(name)
    assert got is None or got["target"] in desktop.apps or got["target"].startswith("https://"), got


@pytest.mark.parametrize("target", BAD)
def test_open_target_never_starts_an_unsafe_target(no_apps, target, monkeypatch):
    started = []
    monkeypatch.setattr(os, "startfile", lambda t, *a: started.append(t))
    monkeypatch.setattr(desktop, "list_windows", lambda: [])
    with pytest.raises(Exception):
        desktop.open_target(target)
    assert started == []


def test_known_site_is_https(no_apps):
    got = direct.resolve_open("youtube")
    assert got is not None and got["target"].startswith("https://")
