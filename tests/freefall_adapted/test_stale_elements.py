"""Numbered elements that went stale (agent/core/elements.py, agent/brain/model.py, execute.py).

Rewritten for Jerry from the idea of Freefall's element-renumbering tests (MIT, see
THIRD_PARTY_NOTICES.md): the model picks "#2" from the list IT saw; if the list was read again
since, or the element under the point is now another one, Jerry must not click the wrong thing.
Only Windows' UI Automation answer is faked (guard._uia); DRY_RUN=1.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from agent.brain import model
from agent.contracts import Command, Intent, SharedState, now
from agent.core import buttons, elements, execute, guard, observe

from .jerry_adapter import new_metrics

SCREEN = (1920, 1080)


def snap(*names: str) -> elements.Snapshot:
    items = tuple(buttons.Button(n, "button", 100 + 200 * i, 300, 160 + 200 * i, 330) for i, n in enumerate(names))
    return elements.Snapshot(now(), 1, items, SCREEN)


def pick(n: int, seen: elements.Snapshot):
    return model._function_call_to_command(SimpleNamespace(name="click_element", args={"n": n}, id="1"), 5, 1, seen)


class FakeUia:
    """What Windows says is at a point: a text inside a button (parent) or a button."""

    def __init__(self, *chain: str) -> None:
        self.chain = list(chain)
        self.ControlViewWalker = self

    def _el(self, i: int):
        return SimpleNamespace(CurrentName=self.chain[i], i=i) if i < len(self.chain) else None

    def ElementFromPoint(self, point):
        return self._el(0)

    def GetParentElement(self, el):
        return self._el(el.i + 1)


@pytest.fixture
def windows():
    saved = guard._uia, observe.screen_size, execute.ui_change_around
    observe.screen_size = lambda: SCREEN
    execute.ui_change_around = lambda cmd: 0.0  # the picture did not change: only the element check decides
    holder = {}
    guard._uia = lambda: holder["uia"]
    yield holder
    guard._uia, observe.screen_size, execute.ui_change_around = saved


def reason(cmd: Command) -> str | None:
    state = SharedState(metrics=new_metrics("stale_elements"))
    state.intent.put(Intent("click send", cmd.intent_version, True, now()))
    return execute.drop_reason(cmd, state)[0]


def test_number_means_the_list_the_model_saw():
    seen = snap("Reply", "Send", "Archive")
    newer = snap("Reply", "Archive", "Send")  # read again since: #2 is another element now
    cmd = pick(2, seen)
    assert cmd is not None and cmd.args["name"] == "Send"
    assert cmd.args["x"] == seen.point(seen.items[1])[0]
    assert pick(2, newer).args["name"] == "Archive"


def test_unknown_number_is_no_click():
    assert pick(9, snap("Reply", "Send")) is None
    assert pick(0, snap("Reply", "Send")) is None


def test_another_element_under_the_point_is_not_clicked(windows):
    windows["uia"] = FakeUia("Archive")
    assert reason(pick(2, snap("Reply", "Send"))) == "element_changed"


def test_text_inside_the_same_button_is_clicked(windows):
    windows["uia"] = FakeUia("", "Send")  # the hit is the label; its parent is the button
    assert reason(pick(2, snap("Reply", "Send"))) is None


def test_window_closed_under_the_point_is_not_clicked(windows):
    windows["uia"] = FakeUia()  # nothing there any more
    assert reason(pick(2, snap("Reply", "Send"))) == "element_changed"
