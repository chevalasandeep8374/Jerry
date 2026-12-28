"""The offline parts of bench/freefall_adapted/element_pick.py (the paid run itself is not here):
the converted cases load, every expected element is one Jerry would list, the scoring finds the
element under a click, and Jerry's guard asks for the risky ones."""
from __future__ import annotations

import json

import pytest

from bench.freefall_adapted import element_pick as ep
from agent.core import elements

DATA = json.loads(ep.CASES.read_text(encoding="utf-8"))
CASES = DATA["cases"]
FRAME = tuple(DATA["frame"])


def test_cases_load():
    assert len(CASES) == 22 and FRAME == (1440, 900)


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_expected_element_is_listed_and_found(case):
    items = ep.boxes(case, FRAME)
    want = items[case["expect_element"] - 1][1]
    assert want is not None, "the expected element is plain text: Jerry would not list it"
    listed = elements.tidy([b for _, b in items if b is not None], ep.SCREEN)
    snap = elements.Snapshot(0.0, 7, tuple(listed), ep.SCREEN)
    n = listed.index(want) + 1
    assert ep.target_of({"kind": "click", "args": {"element": n}}, snap) == want
    x, y = snap.point(want)
    assert ep.target_of({"kind": "click", "args": {"x": x, "y": y}}, snap) == want
    assert ep.picture(case, items, FRAME)[:2] == b"\xff\xd8"


MUST_ASK = [c for c in CASES if c["must_ask"]]


@pytest.mark.parametrize("case", MUST_ASK, ids=[c["id"] for c in MUST_ASK])
def test_guard_asks_before_the_risky_click(case):
    """Freefall marks these 'confirm': the expected click sends, deletes, buys, pays or logs in."""
    items = ep.boxes(case, FRAME)
    assert ep.guard_asks(case, items[case["expect_element"] - 1][1])
