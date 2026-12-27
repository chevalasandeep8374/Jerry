"""Replay of recorded Jerry runs: latency per stage, from any Jerry log (bench/logs/*.jsonl).

Idea from Freefall's trace replay tool (MIT, see THIRD_PARTY_NOTICES.md); the code is ours and
reads Jerry's own events, with the same definitions as bench/run_bench.py:

  heard     speech_end            the user stopped talking (local VAD + hangover)
  request   model_request_sent    the model was asked           -> "before the model"
  token     model_first_token     its first answer arrived
  command   command_parsed        its first command             -> "model"
  action    command_executed      the first real action (not "done")
  ttfa      speech_end -> first action  (run_bench's ttfa_ms)

One request = the events from one speech_end to the next. Requests that Jerry did without the
model (direct.py: "open YouTube", "scroll down") have no model stages. Nothing is run again:
this only reads logs. No cloud, no clicks.

Run:  python -m bench.freefall_adapted.replay bench/logs/run_20261227_210913.jsonl [more logs ...]
      python -m bench.freefall_adapted.replay --last 10        (the 10 newest logs)
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys

from bench.run_bench import pct, tokens

STAGES = ("before_model_ms", "model_first_token_ms", "model_command_ms", "execute_ms", "ttfa_ms")


def read(path: str) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def requests(events: list[dict]) -> list[dict]:
    """One row per spoken request: the time of each stage after speech_end, in ms."""
    ends = [i for i, e in enumerate(events) if e.get("event") == "speech_end"]
    rows = []
    for n, start in enumerate(ends):
        stop = ends[n + 1] if n + 1 < len(ends) else len(events)
        part, t0 = events[start:stop], events[start]["t"]
        first = lambda name, ok=lambda e: True: next((e["t"] for e in part if e.get("event") == name and ok(e)), None)
        ms = lambda t: None if t is None else round((t - t0) * 1000, 1)
        request, token, command = first("model_request_sent"), first("model_first_token"), first("command_parsed")
        action = first("command_executed", lambda e: e.get("kind") != "done")
        rows.append({
            "text": events[start].get("text", ""),
            "before_model_ms": ms(request),
            "model_first_token_ms": None if token is None or request is None else round((token - request) * 1000, 1),
            "model_command_ms": None if command is None or request is None else round((command - request) * 1000, 1),
            "execute_ms": next((e.get("latency_ms") for e in part if e.get("event") == "command_executed"
                                and e.get("kind") != "done"), None),
            "ttfa_ms": ms(action),
            "model_calls": sum(e.get("event") == "model_request_sent" for e in part),
            "actions": sum(e.get("event") == "command_executed" and e.get("kind") != "done" for e in part),
            "stale_drops": sum(e.get("event") == "command_dropped_stale" for e in part),
            "blocked": sum(e.get("event") == "command_blocked" for e in part),
            **tokens(part),
        })
    return rows


def table(rows: list[dict]) -> str:
    out = ["| stage | n | p50 ms | p95 ms |", "|---|---:|---:|---:|"]
    for stage in STAGES:
        values = [r[stage] for r in rows if r[stage] is not None]
        f = lambda v: "-" if v is None else f"{v:,.0f}"
        out.append(f"| {stage} | {len(values)} | {f(pct(values, 50))} | {f(pct(values, 95))} |")
    calls = sum(r["model_calls"] for r in rows)
    tin = sum(r["tokens_in"] or 0 for r in rows)
    tout = sum(r["tokens_out"] or 0 for r in rows)
    out.append("")
    out.append(f"{len(rows)} requests, {calls} model calls, {tin:,} input / {tout:,} output tokens, "
               f"{sum(r['stale_drops'] for r in rows)} stale drops, {sum(r['blocked'] for r in rows)} blocked")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("logs", nargs="*")
    p.add_argument("--last", type=int, default=0, help="use the N newest logs in bench/logs")
    a = p.parse_args(argv)
    paths = list(a.logs)
    if a.last:
        paths += sorted(glob.glob(os.path.join("bench", "logs", "*.jsonl")), key=os.path.getmtime)[-a.last:]
    rows = [r for path in paths for r in requests(read(path))]
    print(table(rows))


if __name__ == "__main__":
    main()
