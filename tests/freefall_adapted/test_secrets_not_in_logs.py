"""Secrets must not be written to Jerry's log files (agent/contracts.py Metrics, infer, execute).

Rewritten for Jerry from the idea of Freefall's "typed text is not logged" tests (MIT, see
THIRD_PARTY_NOTICES.md). Jerry keeps ordinary typed text in its logs on purpose (the benchmark
and replays need it), so we test only what must never be on disk: a card number or a password
that the model tried to type. Jerry's guard already refuses to TYPE them; here we check that
they are not left in bench/logs either. Real infer + executor, scripted model, DRY_RUN=1.
"""
from __future__ import annotations

import asyncio

import pytest

from .jerry_adapter import ScriptedModel, element, named, run_jerry, windows_says

CARD = "4111 1111 1111 1111"
PASSWORD = "Tr0ub4dor&3xyz"


def log_text(metrics) -> str:
    metrics._file.flush()
    with open(metrics.path, encoding="utf-8") as f:
        return f.read()


@pytest.mark.parametrize("field,text,password", [
    ("Card number", CARD, False),
    ("Password", PASSWORD, True),
])
def test_secret_the_model_typed_is_not_in_the_log(field, text, password):
    model = ScriptedModel([("type", {"text": text}), ("done", {})])
    with windows_says(focus=element(field, control=50004, password=password)):
        events, metrics = asyncio.run(run_jerry(model, "fill in the form"))
    typed = [f for f in named(events, "command_executed") if f["kind"] == "type"]
    assert not typed, "the guard let the secret be typed"
    digits = text.replace(" ", "")
    saved = log_text(metrics)
    assert text not in saved and digits not in saved, "the secret is written in the log file"
