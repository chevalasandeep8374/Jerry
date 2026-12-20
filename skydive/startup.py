"""Paths, settings, and "Start SkyDive when Windows starts" (off by default)."""
from __future__ import annotations

import os
import subprocess
import sys

FROZEN = getattr(sys, "frozen", False)  # True inside SkyDive.exe
PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "SkyDive")
CONFIG = os.path.join(CONFIG_DIR, "config.env")  # GEMINI_API_KEY=... , same format as .env
STARTUP_DIR = os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Windows", "Start Menu",
                           "Programs", "Startup")


def load_settings() -> None:
    """The first place that has a value wins: environment, %APPDATA%\\SkyDive\\config.env, .env"""
    from dotenv import load_dotenv
    load_dotenv(CONFIG)
    if FROZEN:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        os.chdir(CONFIG_DIR)  # the exe writes its logs here
    else:
        load_dotenv(os.path.join(PROJECT, ".env"))
        os.chdir(PROJECT)


def shortcut_path(folder: str = STARTUP_DIR) -> str:
    return os.path.join(folder, "SkyDive.lnk")


def starts_with_windows(folder: str = STARTUP_DIR) -> bool:
    return os.path.exists(shortcut_path(folder))


def set_start_with_windows(on: bool, folder: str = STARTUP_DIR) -> None:
    """Create or delete one shortcut in the user's own Startup folder."""
    path = shortcut_path(folder)
    if not on:
        if os.path.exists(path):
            os.remove(path)
        return
    if FROZEN:
        target, arguments, where = sys.executable, "", os.path.dirname(sys.executable)
    else:  # pythonw = python without a console window
        target = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        arguments, where = "-m skydive", PROJECT
    quote = lambda s: "'" + s.replace("'", "''") + "'"
    script = (f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut({quote(path)}); "
              f"$s.TargetPath = {quote(target)}; $s.Arguments = {quote(arguments)}; "
              f"$s.WorkingDirectory = {quote(where)}; $s.Save()")
    subprocess.run(["powershell", "-NoProfile", "-Command", script], check=True,
                   creationflags=subprocess.CREATE_NO_WINDOW)
