"""Start Jerry.

    python -m jerry                 # overlay + tray icon + agent
    python -m jerry --dry           # the same, but nothing is really clicked
    python -m jerry --recordable    # the overlay shows up in screen recordings (demo video)
    python -m jerry --selftest      # proof that the four loops work together (bench/selftest/)
"""
from __future__ import annotations

import argparse
import os

from jerry import win

win.make_dpi_aware()  # before any other import touches the screen


def main() -> None:
    p = argparse.ArgumentParser(prog="jerry", description="Jerry: voice agent with an overlay")
    p.add_argument("--dry", action="store_true", help="DRY_RUN=1: only show what it would do")
    p.add_argument("--mock", action="store_true", help="fake model (no API calls for decisions)")
    p.add_argument("--recordable", action="store_true",
                   help="let screen recorders see the overlay (the agent still does not)")
    p.add_argument("--text", help="one typed instruction instead of the microphone (for tests)")
    p.add_argument("--run", help="log name: bench/logs/<run>.jsonl")
    p.add_argument("--selftest", action="store_true", help="measure everything and write a report")
    p.add_argument("--selftest-child", nargs=2, metavar=("on|off", "RUN"), help=argparse.SUPPRESS)
    args, selftest_args = p.parse_known_args()

    from jerry import startup
    startup.load_settings()
    if args.dry or args.mock:  # the fake model clicks the middle of the screen: never for real
        os.environ["DRY_RUN"] = "1"
    if args.selftest or args.selftest_child:
        from jerry import selftest
        if args.selftest_child:
            selftest.child(args.selftest_child[0] == "on", args.selftest_child[1])
        else:
            selftest.main(selftest_args)
        return
    if selftest_args:
        p.error(f"unknown arguments: {selftest_args}")
    os.environ.setdefault("ACTIVATION", "jerry")  # a local "Hey Jerry" wakes it (agent/core/assistant.py)
    os.environ.setdefault("VIDEO_PAUSE", "1")  # no screen pictures while a video plays, until you speak (observe.py)
    os.environ.setdefault("DIRECT_CLICK", "1")  # click a button by its name without the model (agent/core/buttons.py)
    os.environ.setdefault("ELEMENTS", "1")  # the model clicks numbered elements, not x and y (agent/core/elements.py)
    from jerry import app
    arguments = ["--mock"] if args.mock else []
    for name in ("run", "text"):
        if getattr(args, name):
            arguments += [f"--{name}", getattr(args, name)]
    app.main(arguments, args.recordable)


if __name__ == "__main__":
    main()
