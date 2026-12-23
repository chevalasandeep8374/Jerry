"""Test of the Esc kill switch with real key presses (two Esc presses, nothing else).

    1. the agent presses Esc ("exit full screen", the model's press_key) -> must NOT stop
    2. a moment later "the user" presses Esc                             -> must stop

Run:  python -m bench.test_esc
"""
from __future__ import annotations

import asyncio
import os
import sys
import time

os.environ["DRY_RUN"] = "0"  # perform() must really press the key

import pyautogui  # noqa: E402

from agent.contracts import Command, now  # noqa: E402
from agent.core import execute  # noqa: E402
from agent.main import start_kill_switch  # noqa: E402


async def main() -> int:
    esc = start_kill_switch(asyncio.get_running_loop())
    await asyncio.sleep(0.3)  # the listener starts
    execute.perform(Command("key", {"keys": ["escape"]}, 0, 0, now()), 1920, 1080)
    await asyncio.sleep(0.2)
    own_ok = not esc.is_set()
    await asyncio.sleep(execute.OWN_ESC_S)
    pyautogui.press("esc")  # like the user (not through the agent)
    try:
        await asyncio.wait_for(esc.wait(), 1.0)
        user_ok = True
    except asyncio.TimeoutError:
        user_ok = False
    esc.listener.stop()
    print("ok  " if own_ok else "FAIL", "the agent's own Esc does not stop the agent")
    print("ok  " if user_ok else "FAIL", "the user's Esc still stops it")
    return 0 if own_ok and user_ok else 1


if __name__ == "__main__":
    time.sleep(0.1)
    sys.exit(asyncio.run(main()))
