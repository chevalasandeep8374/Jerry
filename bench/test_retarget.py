"""Offline test of the local re-target (agent/core/execute.py), no clicks, no model.

Draws a fake 1920x1080 screen with the orange "Moving" button, lets the "model"
click its centre, then changes the screen and checks what retarget() decides:

  moved        : the button jumped 330 px, a red Discard took its place  -> follow it
  lookalike    : same, plus an orange "Remove" button of the same size  -> still the right one
  twin         : same, plus a second identical "Moving" button          -> refuse (not unique)
  gone         : the button disappeared                                  -> refuse
  too_far      : the button jumped 550 px (more than RETARGET_MAX_PX)  -> refuse

Run:  python -m bench.test_retarget
"""
from __future__ import annotations

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from agent.contracts import Command
from agent.core import execute, observe

W, H = 1920, 1080
BUTTON = (300, 230)  # width, height in screen pixels (like the test page's big buttons)
FONT = ImageFont.load_default(size=40)


def screen(buttons: list[tuple[int, int, str, str]]) -> Image.Image:
    """White screen with (left, top, colour, label) buttons."""
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    d.text((40, 30), "Moving button test", fill="black", font=FONT)
    for left, top, colour, label in buttons:
        d.rounded_rectangle((left, top, left + BUTTON[0], top + BUTTON[1]), 10, fill=colour)
        d.text((left + 70, top + 90), label, fill="white", font=FONT)
    return img


ORANGE, RED = "#ef6c00", "#c62828"
OLD = (200, 300)
CASES = {
    "moved": [(OLD[0] + 330, OLD[1], ORANGE, "Moving"), (OLD[0], OLD[1], RED, "Discard")],
    "lookalike": [(OLD[0] + 330, OLD[1], ORANGE, "Moving"), (OLD[0], OLD[1], RED, "Discard"),
                  (OLD[0] + 330, OLD[1] + 260, ORANGE, "Remove")],
    "twin": [(OLD[0] + 330, OLD[1], ORANGE, "Moving"), (OLD[0], OLD[1], RED, "Discard"),
             (OLD[0] + 330, OLD[1] + 260, ORANGE, "Moving")],
    "gone": [(OLD[0], OLD[1], RED, "Discard")],
    "too_far": [(OLD[0], 850, ORANGE, "Moving"), (OLD[0], OLD[1], RED, "Discard")],
}
EXPECT = {"moved": (OLD[0] + 330 + 150, OLD[1] + 115), "lookalike": (OLD[0] + 330 + 150, OLD[1] + 115),
          "twin": None, "gone": None, "too_far": None}


def main() -> None:
    before = screen([(OLD[0], OLD[1], ORANGE, "Moving")])
    frame = observe.make_frame(before, 1, 0.0, 1.0)  # what the model saw (stored for the checks)
    cx, cy = OLD[0] + BUTTON[0] // 2, OLD[1] + BUTTON[1] // 2
    click = Command("click", {"x": cx * 1000 / (W - 1), "y": cy * 1000 / (H - 1)}, frame.id, 1, 0.0)

    real_grab, real_area = observe.grab, execute.work_area
    execute.work_area = lambda w, h: (0, 0, W, 1020)  # pretend a 60 px taskbar, like the test PC
    failures = 0
    try:
        for name, buttons in CASES.items():
            now = screen(buttons)
            observe.grab = lambda region=None, img=now: img if region is None else img.crop(
                (region["left"], region["top"], region["left"] + region["width"],
                 region["top"] + region["height"]))
            change = execute.ui_change_around(click)
            moved, info = execute.retarget(click)
            got = None if moved is None else execute.to_pixels(moved.args["x"], moved.args["y"], W, H)
            want = EXPECT[name]
            ok = (got is None) if want is None else (
                got is not None and abs(got[0] - want[0]) <= 6 and abs(got[1] - want[1]) <= 6)
            failures += not ok
            print(f"{'PASS' if ok else 'FAIL'} {name:12} region changed {change:.2f} -> "
                  f"{'click at ' + str(got) if got else 'drop'}  {info}")
    finally:
        observe.grab, execute.work_area = real_grab, real_area
    print("all passed" if not failures else f"{failures} FAILED")
    raise SystemExit(1 if failures else 0)


if __name__ == "__main__":
    main()
