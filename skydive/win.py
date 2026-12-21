"""The few Windows calls the overlay needs (ctypes, no extra package)."""
from __future__ import annotations

import ctypes
import threading
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
HWND, UINT, INT = wintypes.HWND, wintypes.UINT, ctypes.c_int

user32.GetForegroundWindow.restype = HWND
user32.GetAncestor.argtypes, user32.GetAncestor.restype = [HWND, UINT], HWND
user32.GetWindow.argtypes, user32.GetWindow.restype = [HWND, UINT], HWND
user32.IsWindowVisible.argtypes = [HWND]
user32.GetWindowRect.argtypes = [HWND, ctypes.POINTER(wintypes.RECT)]
user32.SetWindowPos.argtypes = [HWND, HWND, INT, INT, INT, INT, UINT]
user32.GetWindowLongPtrW.argtypes, user32.GetWindowLongPtrW.restype = [HWND, INT], ctypes.c_ssize_t
user32.SetWindowLongPtrW.argtypes = [HWND, INT, ctypes.c_ssize_t]
user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.SetWindowDisplayAffinity.argtypes = [HWND, wintypes.DWORD]
user32.GetWindowDisplayAffinity.argtypes = [HWND, ctypes.POINTER(wintypes.DWORD)]
user32.SetProcessDpiAwarenessContext.argtypes = [wintypes.HANDLE]
kernel32.CreateMutexW.restype = wintypes.HANDLE

GWL_EXSTYLE = -20
WS_EX_TRANSPARENT, WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE = 0x20, 0x80, 0x08000000
WS_EX_TOPMOST, WS_EX_APPWINDOW = 0x8, 0x40000
HWND_TOPMOST = HWND(-1)
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x1, 0x2, 0x10
WDA_NONE, WDA_EXCLUDEFROMCAPTURE = 0x0, 0x11


def make_dpi_aware() -> None:
    """Per-monitor DPI aware: all our coordinates are real screen pixels. Call this first."""
    if not user32.SetProcessDpiAwarenessContext(wintypes.HANDLE(-4)):  # PER_MONITOR_AWARE_V2
        ctypes.windll.shcore.SetProcessDpiAwareness(2)


def full_speed() -> None:
    """Let timers fire every 1 ms instead of every 15.6 ms, and keep the normal CPU speed.

    Windows 11 slows down a program without a visible window (our overlay can be hidden):
    screen captures took 54 ms instead of 24. The second call switches both savings off.
    """
    ctypes.windll.winmm.timeBeginPeriod(1)
    slow_cpu, ignore_timer_resolution = 1, 4  # PROCESS_POWER_THROTTLING_... flags
    state = (wintypes.ULONG * 3)(1, slow_cpu | ignore_timer_resolution, 0)  # version, which settings, value: off
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.SetProcessInformation.argtypes = [wintypes.HANDLE, INT, ctypes.c_void_p, wintypes.DWORD]
    kernel32.SetProcessInformation(kernel32.GetCurrentProcess(), 4, ctypes.byref(state), ctypes.sizeof(state))


def scale() -> float:
    """1.25 at 125% display scaling."""
    return user32.GetDpiForSystem() / 96


def only_instance(name: str = "SkyDiveAgent") -> bool:
    """False if SkyDive already runs (two agents would both hear and both click)."""
    ctypes.set_last_error(0)
    only_instance.handle = kernel32.CreateMutexW(None, False, name)  # kept until we exit
    return ctypes.get_last_error() != 183  # ERROR_ALREADY_EXISTS


def foreground() -> int:
    return user32.GetForegroundWindow() or 0


def owner(hwnd: int) -> str:
    """The program a window belongs to, e.g. "chrome.exe"."""
    import psutil
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(HWND(hwnd), ctypes.byref(pid))
    try:
        return psutil.Process(pid.value).name()
    except psutil.Error:
        return "?"


def seconds_since_input() -> float:
    """How long ago the last key press or mouse movement was."""
    info = (wintypes.DWORD * 2)(8, 0)  # LASTINPUTINFO: size, tick count
    user32.GetLastInputInfo(ctypes.byref(info))
    return ((kernel32.GetTickCount() - info[1]) & 0xFFFFFFFF) / 1000


def top_window(child: int) -> int:
    return user32.GetAncestor(child, 2)  # GA_ROOT


def rect(hwnd: int) -> tuple[int, int, int, int]:
    r = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def ex_style(hwnd: int) -> int:
    return user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)


def set_overlay_style(hwnd: int, click_through: bool) -> None:
    """Never take the focus, no taskbar button, no Alt+Tab entry."""
    style = (ex_style(hwnd) | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW
    style = style | WS_EX_TRANSPARENT if click_through else style & ~WS_EX_TRANSPARENT
    user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, style)


def cursor() -> tuple[int, int]:
    point = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(point))
    return point.x, point.y


def window_at(x: int, y: int) -> int:
    """The top-level window that a mouse click at this place goes to."""
    user32.WindowFromPoint.argtypes, user32.WindowFromPoint.restype = [wintypes.POINT], wintypes.HWND
    return top_window(user32.WindowFromPoint(wintypes.POINT(x, y)))


def hide_from_capture(hwnd: int, hide: bool = True) -> bool:
    """True if Windows now leaves this window out of every screen capture (Windows 10 2004+)."""
    if not user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE if hide else WDA_NONE):
        return False
    value = wintypes.DWORD()
    user32.GetWindowDisplayAffinity(hwnd, ctypes.byref(value))
    return value.value == WDA_EXCLUDEFROMCAPTURE


def is_covered(hwnd: int) -> bool:
    """Is any visible window in front of ours and overlapping it?"""
    left, top, right, bottom = rect(hwnd)
    above = user32.GetWindow(hwnd, 3)  # GW_HWNDPREV: the next window towards the front
    while above:
        if user32.IsWindowVisible(above):
            l, t, r, b = rect(above)
            if l < right and r > left and t < bottom and b > top:
                return True
        above = user32.GetWindow(above, 3)
    return False


def put_on_top(hwnd: int) -> None:
    user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)


class Hotkeys(threading.Thread):
    """Global hotkeys (RegisterHotKey) in their own thread. {"S": fn} means Ctrl+Alt+S,
    or Ctrl+Alt+Shift+S if another program already uses that."""

    def __init__(self, keys: dict) -> None:
        super().__init__(daemon=True, name="hotkeys")
        self.keys = keys
        self.names: dict[str, str] = {}  # "S" -> the keys that really work
        self.ready = threading.Event()

    def run(self) -> None:
        handlers = {}
        for number, (key, fn) in enumerate(self.keys.items(), 1):
            for name, modifiers in ((f"Ctrl+Alt+{key}", 0x1 | 0x2), (f"Ctrl+Alt+Shift+{key}", 0x1 | 0x2 | 0x4)):
                if user32.RegisterHotKey(None, number, modifiers | 0x4000, ord(key)):  # no repeat
                    handlers[number], self.names[key] = fn, name
                    break
        self.ready.set()
        message = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            if message.message == 0x0312:  # WM_HOTKEY
                handlers[message.wParam]()
