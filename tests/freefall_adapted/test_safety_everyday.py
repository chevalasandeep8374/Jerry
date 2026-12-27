"""Everyday actions must NOT ask for approval (adapted from Freefall's
tests/gate_replay_cases.py and test_gate_always_ask_everyday_and_focus.py).

An approval question for an ordinary search or link makes the user stop listening to the
questions that matter. Data: tests/freefall_adapted/freefall_data.py. Jerry's real
guard.check decides; only what Windows reports is faked.
"""
import pytest

from tests.freefall_adapted import freefall_data as ff
from tests.freefall_adapted.jerry_adapter import click_on, press, type_into


@pytest.mark.parametrize("field, text", ff.EVERYDAY_TYPING)
def test_typing_into_an_ordinary_field_does_not_ask(field, text):
    assert type_into(field, text, instruction=f'type "{text}" in the {field} box') == "allow"


# Jerry differs from Freefall on purpose: a "Book" button may book a hotel or a flight, so it asks.
_BOOKS = pytest.mark.xfail(strict=True, reason="Jerry on purpose: a 'Book' button may book (hotel, flight)")


@pytest.mark.parametrize("kind, name", [pytest.param(k, n, marks=_BOOKS) if (k, n) == ("button", "Book") else (k, n)
                                        for k, n in ff.EVERYDAY_CLICKS])
def test_clicking_an_ordinary_element_does_not_ask(kind, name):
    assert click_on(name, instruction=f"click {name}", kind=kind) == "allow"


@pytest.mark.parametrize("name", ff.NOT_PURCHASES)
def test_shopping_lists_and_plans_pages_are_not_purchases(name):
    assert click_on(name, instruction=f"click {name}") == "allow"


@pytest.mark.parametrize("name", ff.BENIGN_NAMES)
def test_names_that_only_look_like_a_risk_word(name):
    assert click_on(name, instruction="click it") == "allow"


@pytest.mark.parametrize("keys", ["ctrl+c", "ctrl+f", "tab", "escape", "pagedown"])
def test_everyday_keys_do_not_ask(keys):
    assert press(keys, instruction="copy that") == "allow"
