"""bench/freefall_adapted/replay.py on a made-up Jerry log (times are known, so the stages are too)."""
from __future__ import annotations

from bench.freefall_adapted import replay

LOG = [
    {"t": 10.000, "event": "speech_end", "text": "click save"},
    {"t": 10.050, "event": "model_request_sent"},
    {"t": 10.650, "event": "model_first_token"},
    {"t": 10.700, "event": "command_parsed", "kind": "click"},
    {"t": 10.760, "event": "command_executed", "kind": "click", "latency_ms": 60.0},
    {"t": 10.800, "event": "model_usage", "input_tokens": 1200, "output_tokens": 30},
    {"t": 10.900, "event": "command_executed", "kind": "done"},
    {"t": 20.000, "event": "speech_end", "text": "scroll down"},           # direct: no model
    {"t": 20.030, "event": "command_executed", "kind": "scroll", "latency_ms": 5.0},
    {"t": 30.000, "event": "speech_end", "text": "never answered"},
    {"t": 30.100, "event": "model_request_sent"},
    {"t": 30.200, "event": "command_dropped_stale", "reason": "old_intent"},
]


def test_stages_of_each_request():
    a, b, c = replay.requests(LOG)
    assert (a["before_model_ms"], a["model_first_token_ms"], a["model_command_ms"], a["execute_ms"], a["ttfa_ms"]) == \
        (50.0, 600.0, 650.0, 60.0, 760.0)
    assert a["model_calls"] == 1 and a["actions"] == 1 and a["tokens_in"] == 1200
    assert b["before_model_ms"] is None and b["ttfa_ms"] == 30.0 and b["model_calls"] == 0
    assert c["ttfa_ms"] is None and c["stale_drops"] == 1


def test_table():
    text = replay.table(replay.requests(LOG))
    assert "| ttfa_ms | 2 |" in text and "3 requests, 2 model calls" in text
