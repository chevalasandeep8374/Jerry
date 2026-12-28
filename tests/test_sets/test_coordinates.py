"""Model coordinates to screen pixels (agent/core/execute.py to_pixels).

Rewritten for Jerry from the idea of Freefall's coordinate tests (MIT, see THIRD_PARTY_NOTICES.md):
the model's 0-1000 numbers must land on the screen, edges included, never outside it.
"""
from __future__ import annotations

import pytest

from agent.core.execute import to_pixels

SCREENS = [(1920, 1080), (1366, 768), (2560, 1440), (3840, 2160), (1280, 800)]


@pytest.mark.parametrize("w,h", SCREENS)
def test_corners(w, h):
    assert to_pixels(0, 0, w, h) == (0, 0)
    assert to_pixels(1000, 1000, w, h) == (w - 1, h - 1)
    assert to_pixels(500, 500, w, h) == (round(0.5 * (w - 1)), round(0.5 * (h - 1)))


@pytest.mark.parametrize("w,h", SCREENS)
@pytest.mark.parametrize("x,y", [(-50, -1), (1001, 2000), (1e9, -1e9), (999.6, 0.4)])
def test_outside_numbers_stay_on_the_screen(w, h, x, y):
    px, py = to_pixels(x, y, w, h)
    assert 0 <= px <= w - 1 and 0 <= py <= h - 1


def test_strings_from_the_model_work():
    assert to_pixels("250", "750", 1001, 1001) == (250, 750)
