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
