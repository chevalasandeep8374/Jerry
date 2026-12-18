"""Benchmark: sequential baseline vs concurrent agent on the same tasks.

How one run works:
  1. A tiny web server serves bench/test_page.html. The page asks GET /state
     every 50 ms which run is active, resets itself for a new run, and reports
     what happens on it (clicks, typing, ...) with POST /event.
  2. We start the agent as a subprocess with the task's instruction as --text.
     It writes its events to bench/logs/<run>.jsonl.
  3. The task succeeds when the page reports the task's `success` event.

Metrics (all measured from "speech_end", the moment the instruction is given):
  time to first action : first command_executed (not "done")
  end-to-end time      : the page's success event
  model calls          : number of model_request_sent
  stale drops          : number of command_dropped_stale
All processes use time.perf_counter(), which is one system-wide clock on Windows
(QueryPerformanceCounter) and Linux (CLOCK_MONOTONIC), so times can be compared.

Usage:
    python -m bench.run_bench                  # real model, real clicks, N=5
    python -m bench.run_bench --mock           # fake model (forces DRY_RUN=1)
    python -m bench.run_bench --runs 2 --tasks click_save,moving_button
    python -m bench.run_bench --report-only    # rebuild results from results.json
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
import webbrowser
from collections import Counter
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
import yaml

BENCH = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(BENCH)
LOGS = os.path.join(BENCH, "logs")
AGENTS = {"baseline": "baseline.sequential_agent", "concurrent": "agent.main"}


# ---------------------------------------------------------------- page server

class Page:
    """What the test page should show, and what it reported. Shared with the server thread."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.run_id: str | None = None
        self.move = False
        self.events: list[tuple[float, dict]] = []  # (perf_counter, event)

    def start_run(self, run_id: str) -> None:
        with self.lock:
            self.run_id, self.move, self.events = run_id, False, []

    def add(self, event: dict) -> None:
        with self.lock:
            if event.get("run_id") == self.run_id:
                self.events.append((time.perf_counter(), event))

    def first(self, spec: dict | None) -> float | None:
        """Time of the first page event matching spec, or None."""
        if not spec:
            return None
        with self.lock:
            for t, event in self.events:
                if matches(event, spec):
                    return t
        return None


def matches(event: dict, spec: dict) -> bool:
    if event.get("type") != spec.get("type"):
        return False
    if "target" in spec and event.get("target") != spec["target"]:
        return False
    if "value" in spec:  # case-insensitive text compare ("True" == "true")
        return str(event.get("value")).strip().lower() == str(spec["value"]).strip().lower()
    return True


def start_server(page: Page, port: int) -> ThreadingHTTPServer:
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=BENCH, **kw)

        def do_GET(self):
            if self.path.startswith("/state"):
                body = json.dumps({"run_id": page.run_id, "move": page.move}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
            else:
                super().do_GET()

        def do_POST(self):
            if self.path == "/event":
                length = int(self.headers.get("Content-Length", 0))
                page.add(json.loads(self.rfile.read(length) or b"{}"))
            self.send_response(204)
            self.end_headers()

        def log_message(self, *args):  # keep the console quiet
            pass

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


# ---------------------------------------------------------------- one run

def read_log(path: str) -> list[dict]:
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def first_t(events: list[dict], name: str) -> float | None:
    return next((e["t"] for e in events if e["event"] == name), None)


def run_once(page: Page, task: dict, agent: str, rep: int, args, cfg: dict) -> dict:
    run_id = f"{args.tag}_{agent}_{task['id']}_{rep}"
    log_path = os.path.join(LOGS, f"{run_id}.jsonl")
    if os.path.exists(log_path):
        os.remove(log_path)

    page.start_run(run_id)
    deadline = time.time() + 5
    while page.first({"type": "ready"}) is None and time.time() < deadline:
        time.sleep(0.02)
    if page.first({"type": "ready"}) is None:
        print(f"  ! page did not answer: is {cfg['url']} open in the browser?")
    time.sleep(0.3)  # let the reset page render

    timeout = float(cfg.get("timeout_s", 25))
    cmd = [sys.executable, "-m", AGENTS[agent], "--text", task["text"],
           "--run", run_id, "--timeout", str(timeout)]
    if task.get("change_to"):
        cmd += ["--change-to", task["change_to"], "--change-after", str(task.get("change_after", 0.4))]
    if agent == "concurrent":
        cmd.append("--exit-on-done")
    if args.mock:
        cmd.append("--mock")
    proc = subprocess.Popen(cmd, cwd=ROOT, env=child_env(args))

    # Wait for the agent to finish. Meanwhile, move the button on time if the task says so.
    speech_t = None
    move_after = task.get("move_after_ms")
    hard_deadline = time.time() + timeout + 15  # + process start-up
    while proc.poll() is None and time.time() < hard_deadline:
        if move_after and not page.move:
            speech_t = speech_t or first_t(read_log(log_path), "speech_end")
            if speech_t and time.perf_counter() >= speech_t + move_after / 1000:
                page.move = True
        time.sleep(0.01)
    if proc.poll() is None:
        proc.kill()
    time.sleep(0.2)  # last page events
    return summarize(read_log(log_path), page, task, agent, run_id)


def child_env(args) -> dict:
    env = dict(os.environ)
    if args.mock:
        env["DRY_RUN"] = "1"  # the fake model clicks the middle of the screen: never for real
    return env


def summarize(events: list[dict], page: Page, task: dict, agent: str, run_id: str) -> dict:
    t0 = first_t(events, "speech_end")
    actions = [e for e in events if e["event"] == "command_executed" and e.get("kind") != "done"]
    success_t = page.first(task["success"])
    stopped = [e for e in events if e["event"] == "agent_stopped"]
    drops = Counter(e.get("reason") for e in events if e["event"] == "command_dropped_stale")
    ms = lambda t: None if t is None or t0 is None else round((t - t0) * 1000, 1)
    return {
        "run_id": run_id, "agent": agent, "task": task["id"],
        "ttfa_ms": ms(actions[0]["t"]) if actions else None,
        "e2e_ms": ms(success_t),
        "success": success_t is not None,
        "wrong_action": page.first(task.get("wrong")) is not None,
        "model_calls": sum(e["event"] == "model_request_sent" for e in events),
        "stale_drops": sum(drops.values()),
        "stale_reasons": dict(drops),
        "stop_reason": stopped[-1]["reason"] if stopped else "killed",
    }


# ---------------------------------------------------------------- report

def pct(values, q) -> float | None:
    values = [v for v in values if v is not None]
    return float(np.percentile(values, q)) if values else None


def fmt(v) -> str:
    return "-" if v is None else f"{v:,.0f}"


def stats(rows: list[dict]) -> dict:
    ttfa = [r["ttfa_ms"] for r in rows]
    e2e = [r["e2e_ms"] for r in rows]
    return {
        "n": len(rows),
        "success": sum(r["success"] for r in rows),
        "ttfa_p50": pct(ttfa, 50), "ttfa_p95": pct(ttfa, 95),
        "e2e_p50": pct(e2e, 50), "e2e_p95": pct(e2e, 95),
        "calls": float(np.mean([r["model_calls"] for r in rows])) if rows else 0.0,
        "stale": sum(r["stale_drops"] for r in rows),
        "wrong": sum(r["wrong_action"] for r in rows),
    }


TABLE_HEAD = ("| Task | Agent | Success | First action p50 / p95 (ms) | End-to-end p50 / p95 (ms) "
              "| Model calls / run | Stale drops | Wrong actions |\n"
              "|---|---|---|---|---|---|---|---|\n")


def table_row(task: str, agent: str, s: dict) -> str:
    return (f"| {task} | {agent} | {s['success']}/{s['n']} | {fmt(s['ttfa_p50'])} / {fmt(s['ttfa_p95'])} "
            f"| {fmt(s['e2e_p50'])} / {fmt(s['e2e_p95'])} | {s['calls']:.1f} | {s['stale']} | {s['wrong']} |\n")


def overall_md(rows: list[dict], meta: dict) -> str:
    agents = [a for a in AGENTS if any(r["agent"] == a for r in rows)]
    md = (f"Mode: **{meta['mode']}**, {meta['runs']} runs per task, {meta['n_tasks']} tasks, "
          f"run on {meta['date']}.\n\n" + TABLE_HEAD)
    per_agent = {a: stats([r for r in rows if r["agent"] == a]) for a in agents}
    for a in agents:
        md += table_row("**all tasks**", a, per_agent[a])
    b, c = per_agent.get("baseline"), per_agent.get("concurrent")
    if b and c and b["ttfa_p50"] and c["ttfa_p50"]:
        md += (f"\nTime to first action (p50): **{fmt(c['ttfa_p50'])} ms** concurrent vs "
               f"**{fmt(b['ttfa_p50'])} ms** baseline ({b['ttfa_p50'] / c['ttfa_p50']:.1f}x faster).\n")
    if meta["dry_run"]:
        md += ("\n> DRY_RUN: no real clicks happened, so the page saw no success events and "
               "end-to-end times are empty. Only the pipeline timing is meaningful.\n")
    if meta["n_runs_small"]:
        md += "\n> With only a few runs per task, p95 is close to the slowest run.\n"
    return md


def write_report(rows: list[dict], meta: dict) -> str:
    md = "# Benchmark results\n\n" + overall_md(rows, meta) + "\n## Per task\n\n" + TABLE_HEAD
    for task in meta["task_ids"]:
        for agent in AGENTS:
            sub = [r for r in rows if r["task"] == task and r["agent"] == agent]
            if sub:
                md += table_row(task, agent, stats(sub))
    md += ("\n![latency](latency.png)\n\n"
           "Columns: *First action* = instruction given → first UI action executed. "
           "*End-to-end* = instruction given → the test page saw the task completed. "
           "*Stale drops* = commands the concurrent agent refused to run because the "
           "intent changed, they were too old, or the UI under the click moved. "
           "*Wrong actions* = the page saw the action the task says to avoid.\n\n"
           "Raw per-run numbers: `results.json`. Event logs: `logs/`.\n")
    with open(os.path.join(BENCH, "results.md"), "w", encoding="utf-8") as f:
        f.write(md)
    return overall_md(rows, meta)


def plot(rows: list[dict], task_ids: list[str]) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    colors = {"concurrent": "#257de0", "baseline": "#f47230"}  # validated slots 1 and 2
    text, muted, grid = "#191919", "#666666", "#e6e6e6"
    labels = task_ids + ["all tasks"]
    panels = [("ttfa_ms", "Time to first action, p50 (ms)"),
              ("e2e_ms", "End-to-end task time, p50 (ms)")]

    fig, axes = plt.subplots(1, 2, figsize=(13, 0.55 * len(labels) + 1.6), dpi=150, sharey=True)
    bar_h = 0.3
    for ax, (key, title) in zip(axes, panels):
        top = 1.0
        for i, agent in enumerate(["concurrent", "baseline"]):
            values = []
            for label in labels:
                sub = [r for r in rows if r["agent"] == agent and (label == "all tasks" or r["task"] == label)]
                values.append(pct([r[key] for r in sub], 50))
            ys = np.arange(len(labels)) + (i - 0.5) * (bar_h + 0.04)  # small gap between the pair
            ax.barh(ys, [v or 0 for v in values], height=bar_h, color=colors[agent], label=agent)
            for y, v in zip(ys, values):
                top = max(top, v or 0)
                if v is not None:
                    ax.text(v, y, f" {fmt(v)}", va="center", ha="left", fontsize=8, color=text)
        ax.set_xlim(0, top * 1.18)
        ax.set_title(title, loc="left", fontsize=11, color=text)
        ax.set_yticks(np.arange(len(labels)), labels, fontsize=9, color=text)
        if top == 1.0:  # no data at all for this panel (e.g. DRY_RUN has no page success)
            ax.text(0.5, 0.5, "no data\n(DRY_RUN: the page saw no real actions)",
                    transform=ax.transAxes, ha="center", va="center", color=muted, fontsize=10)
            ax.set_xticks([])
        ax.grid(axis="x", color=grid, linewidth=0.8)
        ax.set_axisbelow(True)
        ax.tick_params(axis="x", colors=muted, labelsize=8)
        ax.tick_params(axis="y", length=0)
        for side in ("top", "right", "left"):
            ax.spines[side].set_visible(False)
        ax.spines["bottom"].set_color(grid)
    axes[0].invert_yaxis()  # first task on top (shared y axis: invert once only)
    axes[0].legend(loc="lower right", bbox_to_anchor=(1.0, 1.06), ncol=2, frameon=False,
                   fontsize=9, labelcolor=text)
    fig.tight_layout()
    fig.savefig(os.path.join(BENCH, "latency.png"), facecolor="white")
    plt.close(fig)


def update_readme(summary_md: str) -> None:
    path = os.path.join(ROOT, "README.md")
    start, end = "<!-- RESULTS:START -->", "<!-- RESULTS:END -->"
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        readme = f.read()
    if start not in readme or end not in readme:
        return
    before, rest = readme.split(start, 1)
    after = rest.split(end, 1)[1]
    body = (f"{start}\n{summary_md}\nFull table: [bench/results.md](bench/results.md)\n\n"
            f"![latency](bench/latency.png)\n{end}")
    with open(path, "w", encoding="utf-8") as f:
        f.write(before + body + after)


def report(rows: list[dict], meta: dict) -> None:
    summary = write_report(rows, meta)
    plot(rows, meta["task_ids"])
    update_readme(summary)
    print("\n" + summary)
    print("wrote bench/results.md, bench/latency.png, README.md Results")


# ---------------------------------------------------------------- main

def main() -> None:
    p = argparse.ArgumentParser(description="Baseline vs concurrent agent benchmark")
    p.add_argument("--runs", type=int, default=5, help="runs per task per agent (N)")
    p.add_argument("--tasks", help="comma-separated task ids (default: all)")
    p.add_argument("--agents", default="baseline,concurrent")
    p.add_argument("--mock", action="store_true", help="fake model, forces DRY_RUN=1")
    p.add_argument("--tag", default="bench", help="prefix for log names")
    p.add_argument("--no-browser", action="store_true", help="don't open the test page")
    p.add_argument("--countdown", type=int, default=5, help="seconds to bring the browser to front")
    p.add_argument("--report-only", action="store_true", help="rebuild the report from results.json")
    args = p.parse_args()

    from dotenv import load_dotenv
    load_dotenv(os.path.join(ROOT, ".env"))  # so DRY_RUN in .env counts for the report too

    with open(os.path.join(BENCH, "tasks.yaml"), encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    results_path = os.path.join(BENCH, "results.json")

    if args.report_only:
        with open(results_path, encoding="utf-8") as f:
            saved = json.load(f)
        report(saved["rows"], saved["meta"])
        return

    tasks = cfg["tasks"]
    if args.tasks:
        wanted = args.tasks.split(",")
        tasks = [t for t in tasks if t["id"] in wanted]
    agents = args.agents.split(",")
    dry = args.mock or os.getenv("DRY_RUN") == "1"

    os.makedirs(LOGS, exist_ok=True)
    page = Page()
    server = start_server(page, int(cfg.get("port", 8765)))
    if not args.no_browser:
        webbrowser.open(cfg["url"])
    print(f"Test page: {cfg['url']}")
    print("Put the browser in front (maximised) and don't touch the mouse. Esc stops an agent.")
    for i in range(args.countdown, 0, -1):
        print(f"  starting in {i}...", end="\r")
        time.sleep(1)

    rows = []
    try:
        for task in tasks:
            for rep in range(1, args.runs + 1):
                for agent in agents:  # alternate agents so drift affects both equally
                    row = run_once(page, task, agent, rep, args, cfg)
                    rows.append(row)
                    print(f"{task['id']:>14} {agent:>10} #{rep}: first action {fmt(row['ttfa_ms'])} ms, "
                          f"end-to-end {fmt(row['e2e_ms'])} ms, calls {row['model_calls']}, "
                          f"stale {row['stale_drops']}, {'OK' if row['success'] else 'FAIL'}")
                    if row["stop_reason"] == "esc":
                        raise KeyboardInterrupt
    except KeyboardInterrupt:
        print("\nstopped early (Esc / Ctrl+C), reporting what ran")
    finally:
        server.shutdown()

    if not rows:
        return
    meta = {"mode": ("mock model" if args.mock else "real model") + (", DRY_RUN" if dry else ""),
            "runs": args.runs, "n_tasks": len(tasks), "task_ids": [t["id"] for t in tasks],
            "date": time.strftime("%Y-%m-%d %H:%M"), "dry_run": dry, "n_runs_small": args.runs < 20}
    with open(results_path, "w", encoding="utf-8") as f:
        json.dump({"meta": meta, "rows": rows}, f, indent=1)
    report(rows, meta)


if __name__ == "__main__":
    main()
