"""Windows helpers for direct commands: find and open an app, find and close a window.

No AI here. The Start menu gives the exact list of installed apps and Windows gives
the exact list of open windows, so "open Antigravity" never has to guess an icon.
"""
from __future__ import annotations

import functools
import json
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass

BROWSERS = {"chrome", "msedge", "brave", "firefox", "opera", "vivaldi"}
# Windows that belong to the desktop itself, never to an app.
SHELL_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}
# Other names people say -> the name in the Start menu.
ALIASES = {"vscode": "Visual Studio Code", "vs code": "Visual Studio Code",
           "cmd": "Command Prompt", "files": "File Explorer", "explorer": "File Explorer"}

class DesktopError(Exception):
    """Windows did not do what we asked; nothing was closed or opened."""


# Start menu: app name -> AppID. Filled once by load_apps().
apps: dict[str, str] = {}


def words(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


def squash(text: str) -> str:
    """'Anti-Gravity' and 'anti gravity' -> 'antigravity' (speech-to-text varies)."""
    return "".join(words(text))


# ---------- apps ----------

def load_apps() -> None:
    """Read the Start menu list (about 1 s, so it runs once, in a thread, at startup)."""
    if sys.platform != "win32":
        return
    script = "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | ConvertTo-Json"
    out = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True,
                         timeout=20, creationflags=subprocess.CREATE_NO_WINDOW).stdout
    for app in json.loads(out.decode("utf-8")):
        name, app_id = app["Name"], app["AppID"]
        if name.lower().startswith(("uninstall", "install ")):
            continue  # never start an (un)installer by voice
        if name in apps and "_crx_" in app_id:
            continue  # two with the same name: prefer the real app over the web app
        apps[name] = app_id


def find_app(name: str) -> str | None:
    """The app with exactly this name in the Start menu (or None)."""
    wanted = squash(ALIASES.get(" ".join(words(name)), name))
    return next((app for app in apps if squash(app) == wanted), None)


def find_app_by_part(name: str) -> str | None:
    """"chrome" -> "Google Chrome", "telegram" -> "Telegram Desktop".

    Only whole words at the start or the end of the name, only programs (no help files
    or web links), and only if exactly one app fits: otherwise we would be guessing.
    """
    said = words(name)
    hits = [app for app, app_id in apps.items()
            if said and said in (words(app)[:len(said)], words(app)[-len(said):])
            and not re.search(r"^https?:|\.(txt|chm|html?)$", app_id, re.IGNORECASE)]
    return hits[0] if len(hits) == 1 else None


def open_target(target: str) -> None:
    """Open a web address in the default browser, or a Start menu app."""
    before = {w.hwnd: w.title for w in list_windows()}
    os.startfile(target if target.startswith("https://") else f"shell:AppsFolder\\{apps[target]}")
    threading.Thread(target=_to_front, args=(target, before), daemon=True).start()


def _to_front(target: str, before: dict[int, str], wait_s: float = 8.0) -> None:
    """Windows often opens the app BEHIND the window in front (a background program may not take
    the focus). Wait for its window and bring it forward, like "switch to"."""
    web = target.startswith("https://")
    end = time.monotonic() + wait_s
    time.sleep(0.5)
    while time.monotonic() < end:
        windows = list_windows()
        if web:  # the browser window whose title changed (the new tab), else the one used last
            browsers = [w for w in windows if w.is_browser]
            found = next((w for w in browsers if before.get(w.hwnd) != w.title), None) \
                or (browsers[0] if browsers and time.monotonic() > end - wait_s + 2 else None)
        else:  # a new window, or the app's window that was already open (a new tab in it)
            found = next((w for w in windows if w.hwnd not in before), None) \
                or (find_window(target, windows) or (None,))[0]
        if found is not None:
            if found.hwnd != foreground():
                focus_window(found.hwnd)
            return
        time.sleep(0.3)


# ---------- windows ----------

@dataclass
class Window:
    hwnd: int
    title: str
    exe: str  # "chrome", "notepad", ...

    @property
    def is_browser(self) -> bool:
        return self.exe in BROWSERS


def _user32():
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    for f in (u.GetForegroundWindow, u.GetAncestor, u.GetTopWindow, u.GetWindow):
        f.restype = wintypes.HWND
    for f in (u.IsWindowVisible, u.IsIconic, u.IsWindow, u.SetForegroundWindow, u.GetTopWindow):
        f.argtypes = [wintypes.HWND]
    u.ShowWindowAsync.argtypes = [wintypes.HWND, ctypes.c_int]
    u.GetAncestor.argtypes = u.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    u.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    u.GetWindowTextW.argtypes = u.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    return u


@functools.cache  # never changes while we run
def _own_window() -> tuple[int, set[int]]:
    """The console this agent runs in: (its window, the processes that started us).

    "Close this" must never close the agent's own terminal (or the editor it runs in).
    """
    import ctypes
    from ctypes import wintypes

    import psutil
    k = ctypes.windll.kernel32
    k.GetConsoleWindow.restype = wintypes.HWND
    console = _user32().GetAncestor(k.GetConsoleWindow(), 3) or 0  # 3 = GA_ROOTOWNER
    pids = {os.getpid()}
    for parent in psutil.Process().parents():
        if parent.name().lower() == "explorer.exe":
            break  # the Windows shell starts everything; its folder windows are not ours
        pids.add(parent.pid)
    return console, pids


def foreground() -> int:
    """The window the user is working in (0 = none)."""
    return (_user32().GetForegroundWindow() or 0) if sys.platform == "win32" else 0


def list_windows() -> list[Window]:
    """Open app windows, the one in use first, without the agent's own terminal."""
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes

    import psutil
    u = _user32()
    own_console, own_pids = _own_window()

    handles, hwnd = [], u.GetTopWindow(None)
    while hwnd:  # from front to back
        handles.append(hwnd)
        hwnd = u.GetWindow(hwnd, 2)  # 2 = GW_HWNDNEXT
    front = u.GetForegroundWindow()
    handles.sort(key=lambda h: h != front)  # stable: only moves the active window to the front

    found = []
    for hwnd in handles:
        if not u.IsWindowVisible(hwnd) or u.IsIconic(hwnd) or hwnd == own_console:
            continue
        if hwnd != front and u.GetWindowLongW(hwnd, -20) & 0x88:
            continue  # always-on-top overlay or tool window (extended style)
        cloaked = wintypes.DWORD()  # "visible" for Windows, but not shown to the user
        ctypes.windll.dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd), 14, ctypes.byref(cloaked), 4)
        title, cls = ctypes.create_unicode_buffer(300), ctypes.create_unicode_buffer(100)
        u.GetWindowTextW(hwnd, title, 300)
        u.GetClassNameW(hwnd, cls, 100)
        if cloaked.value or not title.value or cls.value in SHELL_CLASSES:
            continue
        pid = wintypes.DWORD()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in own_pids:
            continue
        try:
            exe = psutil.Process(pid.value).name().lower().removesuffix(".exe")
        except psutil.Error:
            exe = ""
        found.append(Window(hwnd, title.value, exe))
    return found


def find_window(name: str, windows: list[Window]) -> tuple[Window, str] | None:
    """The window (or browser tab) the user calls `name` -> (window, "tab" or "window")."""
    full_name = ALIASES.get(" ".join(words(name)), name)  # "cmd" -> "Command Prompt"
    said, wanted = words(full_name), squash(full_name)
    for win in windows:
        # An app window is called after its program: "notes.txt - Notepad".
        app_name = re.split(r" [-–—] ", win.title)[-1]
        if win.exe in (wanted, squash(name)) or wanted == squash(app_name) or said == words(app_name)[-len(said):]:
            return win, "window"
        in_title = words(win.title)
        if win.is_browser and any(in_title[i:i + len(said)] == said for i in range(len(in_title))):
            return win, "tab"  # the visible tab: "lofi music - YouTube - Brave"
    return None


def close_window(hwnd: int) -> None:
    """Like clicking the X: the app can still ask "save changes?"."""
    _user32().PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE


def minimize_window(hwnd: int) -> None:
    u = _user32()
    u.ShowWindowAsync(hwnd, 6)  # SW_MINIMIZE
    for _ in range(50):
        if u.IsIconic(hwnd):
            return
        time.sleep(0.01)
    raise DesktopError("the window did not minimize")


def switch_to(hwnd: int) -> None:
    """Bring a window to the front, also when it is minimized."""
    if _user32().IsIconic(hwnd):
        _user32().ShowWindowAsync(hwnd, 9)  # SW_RESTORE
        time.sleep(0.1)
    if not focus_window(hwnd):
        raise DesktopError("could not bring the window to the front")


def focus_window(hwnd: int) -> bool:
    """Bring a window to the front. True only if it really is in front now."""
    import pyautogui
    u = _user32()
    if u.GetForegroundWindow() != hwnd:
        pyautogui.press("ctrl")  # Windows only lets a process that just sent input do this
        u.SetForegroundWindow(hwnd)
        for _ in range(20):
            if u.GetForegroundWindow() == hwnd:
                break
            time.sleep(0.01)
    return u.GetForegroundWindow() == hwnd
