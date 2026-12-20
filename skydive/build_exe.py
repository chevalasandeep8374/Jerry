"""Build one file, dist/SkyDive.exe, and check that no secret is inside.

    pip install pyinstaller
    python -m skydive.build_exe

The exe reads the API key from the environment or from %APPDATA%\\SkyDive\\config.env.
Its logs go to %APPDATA%\\SkyDive\\bench\\logs. (--selftest works only from the source.)
"""
from __future__ import annotations

import os
import sys

from skydive.startup import PROJECT

EXE = os.path.join(PROJECT, "dist", "SkyDive.exe")


def build() -> None:
    import PyInstaller.__main__
    work = os.path.join(PROJECT, "build")
    os.makedirs(work, exist_ok=True)
    icon = os.path.join(work, "skydive.ico")
    from skydive.tray import picture
    picture().resize((256, 256)).save(icon)
    PyInstaller.__main__.run([
        os.path.join(PROJECT, "skydive", "__main__.py"), "--name", "SkyDive", "--onefile", "--windowed",
        "--noconfirm", "--log-level", "WARN", "--icon", icon, "--paths", PROJECT,
        "--distpath", os.path.dirname(EXE), "--workpath", work, "--specpath", work,
        "--collect-submodules", "agent", "--collect-all", "winrt", "--hidden-import", "pystray._win32",
        # not needed to run the agent
        "--exclude-module", "bench", "--exclude-module", "skydive.selftest", "--exclude-module", "matplotlib",
        "--exclude-module", "aiortc", "--exclude-module", "agent.remote",
    ])


def secrets_inside(key: str) -> list[str]:
    """Names of packed files that are an .env file or contain the key."""
    from PyInstaller.archive.readers import CArchiveReader
    archive, found = CArchiveReader(EXE), []
    for name in archive.toc:
        data = archive.extract(name)
        if isinstance(data, bytes):
            texts = [data]
        else:  # the archive with all Python modules
            texts = [repr(data.extract(module)).encode() for module in data.toc]
        if os.path.basename(name).endswith(".env") or any(key.encode() in text for text in texts):
            found.append(name)
    return found


if __name__ == "__main__":
    from dotenv import dotenv_values
    build()
    secret = os.getenv("GEMINI_API_KEY") or dotenv_values(os.path.join(PROJECT, ".env")).get("GEMINI_API_KEY")
    if not secret:
        sys.exit(f"built {EXE}, but there is no key here to search for")
    bad = secrets_inside(secret)
    if bad:
        os.remove(EXE)
        sys.exit(f"DELETED the exe: it contained a secret in {bad}")
    print(f"built {EXE} ({os.path.getsize(EXE) / 1e6:.0f} MB), no .env and no API key inside")
