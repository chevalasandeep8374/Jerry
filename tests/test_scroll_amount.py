"""A model scroll smaller than one wheel notch must still move the page.

Found by the real-click benchmark (bench.run_bench, scroll_bottom, 2026-12-27): after one
scroll of -1000 the model asked for -100 seven times. On Windows that is less than one
wheel notch (120), the page did not visibly move (changed_ratio 0.0009), and the run timed
out before "Back to top" came into view: 0/5.
"""
from google.genai import types

from agent.brain import model


def scroll(dy):
    fc = types.FunctionCall(name="scroll", args={"dy": dy})
    return model._function_call_to_command(fc, frame_id=1, intent_version=1).args["amount"]


def test_small_scroll_down_becomes_visible():
    assert scroll(-100) == -model.MIN_MODEL_SCROLL


def test_small_scroll_up_becomes_visible():
    assert scroll(50) == model.MIN_MODEL_SCROLL


def test_large_scrolls_are_kept():
    assert scroll(-1000) == -1000
    assert scroll(700) == 700


def test_zero_stays_zero():
    assert scroll(0) == 0


def test_the_model_is_told_the_unit():
    tools = model._build_tools()
    decl = next(d for t in tools for d in (t.function_declarations or []) if d.name == "scroll")
    assert "120 is one notch" in decl.parameters.properties["dy"].description
