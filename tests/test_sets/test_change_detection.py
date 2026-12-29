"""Changed-frame detection (agent/core/observe.py thumbnail + changed_ratio, infer MIN_FRAME_CHANGE).

Rewritten for Jerry (Windows) from the idea of Freefall's change-detection tests (MIT, see
THIRD_PARTY_NOTICES.md). Freefall drew macOS windows; here we draw our own plain window with
PIL at 1920x1080 and feed it to Jerry's real thumbnail code as a fake screen grab.

Small results of an action - one typed letter, a button label that changes, a ticked
checkbox - must count as "the screen changed", or Jerry may wait for a change that already
happened. Big changes must count; nothing changed must not count.
"""
from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image, ImageDraw

from agent.brain import infer
from agent.core import observe

W, H = 1920, 1080


def window(typed: str = "", label: str = "Save", ticked: bool = False, dialog: bool = False) -> Image.Image:
    img = Image.new("RGB", (W, H), (243, 243, 243))
    d = ImageDraw.Draw(img)
    d.rectangle((0, 0, W, 40), fill=(32, 32, 32))                       # title bar
    d.text((12, 12), "Form - Jerry test window", fill=(255, 255, 255))
    d.rectangle((200, 200, 900, 236), fill=(255, 255, 255), outline=(120, 120, 120))  # text box
    d.text((208, 212), "Name: " + typed, fill=(0, 0, 0))
    d.rectangle((200, 300, 216, 316), fill=(255, 255, 255), outline=(60, 60, 60))      # checkbox
    if ticked:
        d.line((203, 308, 208, 313, 214, 302), fill=(0, 95, 184), width=3)
    d.text((226, 302), "Remember me", fill=(0, 0, 0))
    d.rectangle((200, 400, 320, 432), fill=(0, 95, 184))                 # button
    d.text((214, 412), label, fill=(255, 255, 255))
    if dialog:
        d.rectangle((560, 300, 1360, 780), fill=(255, 255, 255), outline=(0, 0, 0))  # a dialog box
        d.rectangle((560, 300, 1360, 350), fill=(0, 95, 184))
        for i in range(6):
            d.rectangle((600, 390 + 40 * i, 1300, 402 + 40 * i), fill=(90, 90, 90))  # lines of text
        d.rectangle((1180, 720, 1330, 760), fill=(0, 95, 184))
    return img


def shot(img: Image.Image):
    """What mss gives observe.py: raw BGRA bytes."""
    rgb = np.asarray(img)
    bgra = np.dstack([rgb[..., 2], rgb[..., 1], rgb[..., 0], np.full(rgb.shape[:2], 255, np.uint8)])
    return SimpleNamespace(bgra=bgra.tobytes(), width=W, height=H)


def ratio(before: Image.Image, after: Image.Image) -> float:
    return observe.changed_ratio(observe.thumbnail(shot(after)), observe.thumbnail(shot(before)))


def test_nothing_changed_is_no_change():
    assert ratio(window(), window()) == 0.0


def test_a_dialog_is_a_change():
    r = ratio(window(), window(dialog=True))
    assert r > observe.CHANGE_THRESHOLD and r > infer.MIN_FRAME_CHANGE


@pytest.mark.parametrize("name,after", [
    ("one typed letter", window(typed="J")),
    ("a word typed", window(typed="Jerry")),
    ("button label Save -> Saved", window(label="Saved")),
    ("checkbox ticked", window(ticked=True)),
])
def test_small_results_of_an_action_count_as_a_change(name, after):
    r = ratio(window(), after)
    assert r > observe.CHANGE_THRESHOLD, f"{name}: changed_ratio {r:.4f} <= CHANGE_THRESHOLD {observe.CHANGE_THRESHOLD}"
