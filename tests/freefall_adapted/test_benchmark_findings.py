"""Bugs found by the paid element-pick benchmark (bench/freefall_adapted/element_pick.py, run on
Freefall's planner cases), kept here as offline tests of Jerry's own text rules."""
from __future__ import annotations

import pytest

from agent.brain._text import allows_type_text, looks_complete_instruction

# "mail-013-pay-invoice": the sentence ends in "to", so infer called it unfinished and never asked the model.
FINISHED = ["Pay the invoice from billing on the payment page it links to", "Click the link it points to",
            "Open the file I was working on", "open the folder that it is in"]
UNFINISHED = ["Send it to", "Go back to", "Turn the volume up to", "Click on the", "Move it to", "send that to",
              "Give the file to"]


@pytest.mark.parametrize("text", FINISHED)
def test_a_sentence_ending_in_a_relative_clause_is_finished(text):
    assert looks_complete_instruction(text)


@pytest.mark.parametrize("text", UNFINISHED)
def test_a_sentence_cut_after_a_preposition_is_still_unfinished(text):
    assert not looks_complete_instruction(text)


# "safari-011-login": the model clicked Username and typed "tester"; infer blocked the typing as
# type_not_requested, because the request does not say "type". (The password is still refused by
# the guard: tests/freefall_adapted/test_safety_must_ask.py.)
ASKS_TO_TYPE = ["Log in with the username tester and the password hunter2", "Sign in as tester",
                "log in using my email", "Fill in the contact form with the name Tester",
                "Send erin an email with the subject Report"]
NO_TYPING = ["Log in", "Sign in to YouTube", "click the name field", "open the message", "go to the login page"]


@pytest.mark.parametrize("text", ASKS_TO_TYPE)
def test_a_login_with_a_user_name_may_type(text):
    assert allows_type_text(text)


@pytest.mark.parametrize("text", NO_TYPING)
def test_other_requests_still_do_not_type(text):
    assert not allows_type_text(text)
