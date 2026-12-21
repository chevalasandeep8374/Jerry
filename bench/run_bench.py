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
    python -m bench.run_bench --compare retarget   # on/off: prefill | retarget | verify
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
from urllib.parse import parse_qs, urlparse

import numpy as np
import yaml

BENCH = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(BENCH)
LOGS = os.path.join(BENCH, "logs")
# The concurrent agent with ONE setting changed, for on/off comparisons.
VARIANTS = {
    "concurrent_noprefill": {"FRAME_PREFILL": "0"},
    "concurrent_noretarget": {"RETARGET": "0"},
    "concurrent_verify": {"VERIFY_DONE": "1"},
    "concurrent_noverify": {"VERIFY_DONE": "0"},
}
AGENTS = {"baseline": "baseline.sequential_agent", "concurrent": "agent.main",
          **{name: "agent.main" for name in VARIANTS}}
AGENT_ENV = {"concurrent": {"FRAME_PREFILL": "1", "RETARGET": "1"}, **VARIANTS}

# --compare NAME: which variants, on which tasks, saved where, shown how.
COMPARISONS = {
    "prefill": {"agents": ["concurrent", "concurrent_noprefill"], "tasks": ["click_save", "open_report"],
                "title": "Frame prefill", "setting": "FRAME_PREFILL"},
    "retarget": {"agents": ["concurrent", "concurrent_noretarget"],
                 "tasks": ["moving_near", "lookalike_near", "moving_button"],
                 "title": "Local re-target of a stale click", "setting": "RETARGET"},
    "verify": {"agents": ["concurrent_verify", "concurrent_noverify"],
               "tasks": ["multi_step_form", "scroll_bottom", "click_save"],
               "title": "Look at the screen before done", "setting": "VERIFY_DONE"},
}
ON_OFF = {"concurrent": "1 (on)", "concurrent_noprefill": "0 (off)", "concurrent_noretarget": "0 (off)",
          "concurrent_verify": "1 (on)", "concurrent_noverify": "0 (off)"}


# ---------------------------------------------------------------- page server

class Page:
    """What the test page should show, and what it reported. Shared with the server thread."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.run_id: str | None = None
        self.move = False
        self.move_mode = "move"  # "move", or "lookalike": a similar orange button appears too
        self.move_px = 330       # how far the button jumps, in CSS px
        self.events: list[tuple[float, dict]] = []  # (perf_counter, event)
        self.focus = {}  # tab id -> (has keyboard focus?, time.time() it told us)

    def start_run(self, run_id: str) -> None:
        with self.lock:
            self.run_id, self.move, self.events = run_id, False, []

    def add(self, event: dict) -> None:
        with self.lock:
            if event.get("run_id") == self.run_id:
                self.events.append((time.perf_counter(), event))

    def first(self, spec: dict | list | None) -> float | None:
        """Time of the first page event matching spec, or None.

        spec can be a list: then ALL must have happened, and the time is the last one.
        """
        if not spec:
            return None
        if isinstance(spec, list):
            times = [self.first(one) for one in spec]
            return None if None in times else max(times)
        with self.lock:
            for t, event in self.events:
                if matches(event, spec):
                    return t
        return None

    def has_focus(self) -> bool:
        """Is a test page tab the focused window? (several tabs may be open)"""
        now_t = time.time()
        return any(f and now_t - t < 1.0 for f, t in list(self.focus.values()))


def matches(event: dict, spec: dict) -> bool:
    if event.get("type") != spec.get("type"):
        return False
    targets = spec.get("target")
    if isinstance(targets, list):  # any of these targets
        if event.get("target") not in targets:
            return False
    elif "target" in spec and event.get("target") != targets:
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
                query = parse_qs(urlparse(self.path).query)
                tab = query.get("tab", ["?"])[0]
                page.focus[tab] = (query.get("focus", ["0"])[0] == "1", time.time())
                body = json.dumps({"run_id": page.run_id, "move": page.move,
                                   "move_mode": page.move_mode, "move_px": page.move_px}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                try:
                    self.wfile.write(body)
                except ConnectionError:  # the tab reloaded mid-request
                    pass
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


def bring_page_to_front(title: str = "Agent Benchmark Page") -> bool:
    """Find the browser window showing the test page, maximise it and focus it (Windows)."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    found = []

    def check(hwnd, _):
        length = user32.GetWindowTextLengthW(hwnd)
        if length and user32.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            if title in buf.value:
                found.append(hwnd)
        return True

    user32.EnumWindows(ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)(check), 0)
    if not found:
        return False
    hwnd = found[0]
    user32.ShowWindow(hwnd, 3)  # SW_MAXIMIZE
    # Windows refuses SetForegroundWindow from a background app unless it shares
    # input with the current foreground window, so attach to it for a moment.
    foreground = user32.GetForegroundWindow()
    their_thread = user32.GetWindowThreadProcessId(foreground, None)
    our_thread = ctypes.windll.kernel32.GetCurrentThreadId()
    user32.AttachThreadInput(our_thread, their_thread, True)
    user32.BringWindowToTop(hwnd)
    user32.SetForegroundWindow(hwnd)
    user32.AttachThreadInput(our_thread, their_thread, False)
    return True


def foreground_title() -> str:
    if sys.platform != "win32":
        return ""
    import ctypes
    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buf, 512)
    return buf.value


def page_is_on_top() -> bool:
    """Is the test page really the window under the places we click?

    The page's own focus report is not enough: once it said "focused" while the
    screenshots showed something else. So ask Windows which window is at five
    points spread over the page (real clicks land on whatever is there).
    """
    if sys.platform != "win32":
        return True
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    user32.WindowFromPoint.argtypes, user32.WindowFromPoint.restype = [wintypes.POINT], wintypes.HWND
    user32.GetAncestor.argtypes, user32.GetAncestor.restype = [wintypes.HWND, wintypes.UINT], wintypes.HWND
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    w, h = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
    for fx, fy in ((0.08, 0.35), (0.5, 0.35), (0.5, 0.65), (0.75, 0.65), (0.08, 0.85)):
        top = user32.GetAncestor(user32.WindowFromPoint(wintypes.POINT(int(w * fx), int(h * fy))), 2)
        buf = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(top, buf, 512)
        if not buf.value.startswith("Agent Benchmark Page"):
            return False
    return True


def open_test_page(url: str) -> None:
    """Reuse an open test page tab (reloaded, so it runs the newest page code) or open one."""
    if bring_page_to_front():
        time.sleep(0.8)
        if foreground_title().startswith("Agent Benchmark Page"):
            import pyautogui
            pyautogui.press("f5")  # only ever sent to the test page itself
            return
    webbrowser.open(url)


def wait_for_focus(page: Page, seconds: float) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if page.has_focus() and page_is_on_top():
            return True
        time.sleep(0.05)
    return page.has_focus() and page_is_on_top()


def ensure_page_in_front(page: Page) -> bool:
    if wait_for_focus(page, 0.3):
        return True
    for attempt in range(3):
        found = bring_page_to_front()
        if wait_for_focus(page, 1.5):
            return True
        print(f"  ! focus attempt {attempt + 1}: browser window found={found}, still not focused")
    return False


# ---------------------------------------------------------------- one run

def read_log(path: str) -> list[dict]:
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def first_t(events: list[dict], name: str) -> float | None:
    return next((e["t"] for e in events if e["event"] == name), None)


def prepare_page(page: Page, run_id: str, dry: bool, url: str) -> None:
    """Reset the test page for a new run and make sure it is the focused window."""
    page.start_run(run_id)
    deadline = time.time() + 5
    while page.first({"type": "ready"}) is None and time.time() < deadline:
        time.sleep(0.02)
    if page.first({"type": "ready"}) is None:
        print(f"  ! page did not answer: is {url} open in the browser?")
    if not ensure_page_in_front(page):
        if not dry:
            raise RuntimeError("the test page is not the focused window: refusing to click "
                               "for real (it could hit another app). Put it in front and retry.")
        print("  ! test page is not focused (DRY_RUN, so continuing)")
    time.sleep(0.3)  # let the reset page render


def run_once(page: Page, task: dict, agent: str, rep: int, args, cfg: dict) -> dict:
    run_id = f"{args.tag}_{agent}_{task['id']}_{rep}"
    log_path = os.path.join(LOGS, f"{run_id}.jsonl")
    if os.path.exists(log_path):
        os.remove(log_path)

    page.move_mode = task.get("move_mode", "move")
    page.move_px = task.get("move_px", 330)
    prepare_page(page, run_id, dry_run(args), cfg["url"])
    timeout = float(cfg.get("timeout_s", 25))
    cmd = [sys.executable, "-m", AGENTS[agent], "--text", task["text"],
           "--run", run_id, "--timeout", str(timeout)]
    if task.get("change_to"):
        cmd += ["--change-to", task["change_to"], "--change-after", str(task.get("change_after", 0.4))]
    if agent.startswith("concurrent"):
        cmd.append("--exit-on-done")
    if args.mock:
        cmd.append("--mock")
    env = dict(child_env(args), **AGENT_ENV.get(agent, {}))
    run_agent_process(page, cmd, env, dry_run(args), log_path, timeout,
                      task.get("move_after_ms"))
    return summarize(read_log(log_path), page, task, agent, run_id)


def run_agent_process(page: Page, cmd: list, env: dict, dry: bool, log_path: str,
                      timeout: float, move_after: float | None = None) -> None:
    """Run one agent process until it exits, with the real-click focus guard."""
    proc = subprocess.Popen(cmd, cwd=ROOT, env=env)

    # Wait for the agent to finish. Meanwhile, move the button on time if the task says so.
    speech_t = None
    hard_deadline = time.time() + timeout + 15  # + process start-up
    lost_focus_since = None
    while proc.poll() is None and time.time() < hard_deadline:
        # Safety: with real clicks, stop the moment the test page is not in front.
        if not dry:
            if page.has_focus() and page_is_on_top():
                lost_focus_since = None
            elif lost_focus_since is None:
                lost_focus_since = time.time()
            elif time.time() - lost_focus_since > 0.3:
                proc.kill()
                raise RuntimeError("the test page lost focus or was covered during a real-click run "
                                   f"(window in front: '{foreground_title()}'): agent stopped "
                                   "so it cannot click in another window")
        if move_after and not page.move:
            speech_t = speech_t or first_t(read_log(log_path), "speech_end")
            if speech_t and time.perf_counter() >= speech_t + move_after / 1000:
                page.move = True
        time.sleep(0.01)
    if proc.poll() is None:
        proc.kill()
    time.sleep(0.2)  # last page events


def dry_run(args) -> bool:
    return args.mock or os.getenv("DRY_RUN") == "1"


def child_env(args) -> dict:
    env = dict(os.environ)
    if args.mock:
        env["DRY_RUN"] = "1"  # the fake model clicks the middle of the screen: never for real
    return env


def summarize(events: list[dict], page: Page, task: dict, agent: str, run_id: str) -> dict:
    """Numbers for one run.

    First action is measured from the LAST instruction (in change_mind that is the
    corrected one: what the user really wants). Task time is measured from the first.
    """
    speech = [e["t"] for e in events if e["event"] == "speech_end"]
    t_first, t_last = (speech[0], speech[-1]) if speech else (None, None)
    after = lambda name: [e for e in events if e["event"] == name and t_last and e["t"] >= t_last]
    actions = [e for e in after("command_executed") if e.get("kind") != "done"]
    parsed = after("command_parsed")
    requests = after("model_request_sent")
    success_t = page.first(task["success"])
    stopped = [e for e in events if e["event"] == "agent_stopped"]
    drops = Counter(e.get("reason") for e in events if e["event"] == "command_dropped_stale")
    since = lambda t, t0: None if t is None or t0 is None else round((t - t0) * 1000, 1)
    return {
        "run_id": run_id, "agent": agent, "task": task["id"],
        "ttfa_ms": since(actions[0]["t"], t_last) if actions else None,
        "model_cmd_ms": since(parsed[0]["t"], t_last) if parsed else None,
        "request_ms": since(requests[0]["t"], t_last) if requests else None,
        "exec_ms": actions[0].get("latency_ms") if actions else None,  # command made -> done
        "prefilled": bool(requests and requests[0].get("prefilled")),
        "e2e_ms": since(success_t, t_first),
        "success": success_t is not None,
        "wrong_action": page.first(task.get("wrong")) is not None,
        "model_calls": sum(e["event"] == "model_request_sent" for e in events),
        "stale_drops": sum(drops.values()),
        "stale_reasons": dict(drops),
        "blocked": sum(e["event"] == "command_blocked" for e in events),  # taskbar clicks refused
        "retargeted": sum(e["event"] == "command_retargeted" for e in events),  # stale click followed
        **tokens(events),
        **frames(events),
        "stop_reason": stopped[-1]["reason"] if stopped else "killed",
    }


def tokens(events: list[dict]) -> dict:
    """Token counts of the run, from the brain's model_usage events (None if not logged)."""
    usage = [e for e in events if e["event"] == "model_usage"]
    if not usage:
        return {"tokens_in": None, "tokens_out": None, "tokens_cached": None}
    total = lambda key: sum(int(e.get(key) or 0) for e in usage)
    return {"tokens_in": total("input_tokens"), "tokens_out": total("output_tokens"),
            "tokens_cached": total("cached_tokens")}


def frames(events: list[dict]) -> dict:
    """Screen captures taken vs sent to the model (back pressure).

    Concurrent agent: observe's totals (final observe_stats). Baseline: every
    screenshot it takes is sent, so captured == sent == its frame_captured events.
    """
    final = [e for e in events if e["event"] == "observe_stats" and e.get("final")]
    if final:
        return {"frames_captured": final[-1]["total_captured"], "frames_sent": final[-1]["total_sent"]}
    sent = sum(e["event"] == "frame_captured" for e in events)
    return {"frames_captured": sent, "frames_sent": sent}


# ---------------------------------------------------------------- report

def pct(values, q) -> float | None:
    values = [v for v in values if v is not None]
    return float(np.percentile(values, q)) if values else None


def fmt(v) -> str:
    return "-" if v is None else f"{v:,.0f}"


def spread(values) -> str:
    """'p50 / p95 (min–max)' for one column: the server latency varies a lot run to run."""
    values = [v for v in values if v is not None]
    if not values:
        return "-"
    return f"{fmt(pct(values, 50))} / {fmt(pct(values, 95))} ({fmt(min(values))}–{fmt(max(values))})"


def stats(rows: list[dict]) -> dict:
    ttfa = [r["ttfa_ms"] for r in rows]
    e2e = [r["e2e_ms"] for r in rows]
    return {
        "n": len(rows),
        "success": sum(r["success"] for r in rows),
        "ttfa": ttfa, "e2e": e2e, "model": [r.get("model_cmd_ms") for r in rows],
        "ttfa_p50": pct(ttfa, 50), "ttfa_p95": pct(ttfa, 95),
        "model_p50": pct([r.get("model_cmd_ms") for r in rows], 50),
        "e2e_p50": pct(e2e, 50), "e2e_p95": pct(e2e, 95),
        "calls": float(np.mean([r["model_calls"] for r in rows])) if rows else 0.0,
        "stale": sum(r["stale_drops"] for r in rows),
        "wrong": sum(r["wrong_action"] for r in rows),
        "retargeted": sum(r.get("retargeted", 0) for r in rows),
    }


def per_run(rows: list[dict], key: str) -> float | None:
    """Mean of a count per run, or None if no run logged it."""
    values = [r.get(key) for r in rows if r.get(key) is not None]
    return float(np.mean(values)) if values else None


def cost_md(rows: list[dict], meta: dict, agents: list[str]) -> str:
    """Model calls, tokens and frames per run: 'continuously aware without burning credits'."""
    md = ("\n**Cost and back pressure** (mean per run; *per successful task* = "
          "total spent, failed runs included, divided by successes)\n\n"
          "| Task | Agent | Model calls | Tokens in | Tokens out | Cached tokens "
          "| Frames sent / captured |\n|---|---|---|---|---|---|---|\n")
    for task in meta["task_ids"] + ["**all tasks**"]:
        for agent in agents:
            sub = [r for r in rows if r["agent"] == agent and (task == "**all tasks**" or r["task"] == task)]
            if not sub:
                continue
            sent, captured = per_run(sub, "frames_sent"), per_run(sub, "frames_captured")
            md += (f"| {task} | {agent} | {per_run(sub, 'model_calls'):.1f} "
                   f"| {fmt(per_run(sub, 'tokens_in'))} | {fmt(per_run(sub, 'tokens_out'))} "
                   f"| {fmt(per_run(sub, 'tokens_cached'))} | {fmt(sent)} / {fmt(captured)} |\n")
    # What one SUCCESS costs: everything spent (failed runs included) / tasks solved.
    for agent in agents:
        sub = [r for r in rows if r["agent"] == agent]
        wins = sum(bool(r["success"]) for r in sub)
        if not wins:
            continue

        def per_win(key: str) -> float | None:
            mean = per_run(sub, key)
            return None if mean is None else mean * len(sub) / wins
        md += (f"| **per successful task** | {agent} ({wins}/{len(sub)}) | {per_win('model_calls'):.1f} "
               f"| {fmt(per_win('tokens_in'))} | {fmt(per_win('tokens_out'))} "
               f"| {fmt(per_win('tokens_cached'))} "
               f"| {fmt(per_win('frames_sent'))} / {fmt(per_win('frames_captured'))} |\n")
    if all(r.get("tokens_in") is None for r in rows):
        md += "\nTokens: `-` = the model client did not log `model_usage` in these runs.\n"
    return md


TABLE_HEAD = ("| Task | Agent | Success | First action (ms) | Model's first command (ms) "
              "| Task time (ms) | Model calls / run | Stale drops | Wrong actions |\n"
              "|---|---|---|---|---|---|---|---|---|\n")


def table_row(task: str, agent: str, s: dict) -> str:
    return (f"| {task} | {agent} | {s['success']}/{s['n']} | {spread(s['ttfa'])} "
            f"| {spread(s['model'])} | {spread(s['e2e'])} | {s['calls']:.1f} "
            f"| {s['stale']} | {s['wrong']} |\n")


def segments(rows: list[dict]) -> dict:
    """Split time-to-first-action into: before the model / the model / after it."""
    before, model, after = [], [], []
    for r in rows:
        req, cmd = r.get("request_ms"), r.get("model_cmd_ms")
        if req is not None and cmd is not None:
            before.append(req)
            model.append(cmd - req)
        if r.get("exec_ms") is not None:
            after.append(r["exec_ms"])
    return {"before": before, "model": model, "after": after}


def breakdown_md(rows: list[dict], agents: list[str]) -> str:
    md = ("\n**Where the time to first action goes** (all tasks, p50 / p95 (min–max), ms)\n\n"
          "| Agent | Instruction → request sent | Model: request sent → first command "
          "| Command parsed → executed |\n|---|---|---|---|\n")
    for a in agents:
        seg = segments([r for r in rows if r["agent"] == a])
        md += f"| {a} | {spread(seg['before'])} | {spread(seg['model'])} | {spread(seg['after'])} |\n"
    return md


def summary_md(rows: list[dict], meta: dict) -> str:
    """The tables that go into both results.md and the README."""
    agents = [a for a in AGENTS if any(r["agent"] == a for r in rows)]
    md = (f"Mode: **{meta['mode']}**, N={meta['runs']} runs per task per agent, "
          f"run on {meta['date']}. Both agents use the same model ({meta.get('model', '?')}) "
          "with the same Live settings (thinking_budget=0, medium media resolution, temperature 0).\n\n"
          "Every timing is **p50 / p95 (min–max)** in ms.\n\n"
          + TABLE_HEAD)
    for task in meta["task_ids"]:
        for agent in agents:
            sub = [r for r in rows if r["task"] == task and r["agent"] == agent]
            if sub:
                md += table_row(task, agent, stats(sub))
    per_agent = {a: stats([r for r in rows if r["agent"] == a]) for a in agents}
    for a in agents:
        md += table_row("**all tasks**", a, per_agent[a])

    b, c = per_agent.get("baseline"), per_agent.get("concurrent")
    if b and c and b["ttfa_p50"] and c["ttfa_p50"]:
        md += (f"\nTime to first action (p50, all tasks): **{fmt(c['ttfa_p50'])} ms** concurrent vs "
               f"**{fmt(b['ttfa_p50'])} ms** baseline ({b['ttfa_p50'] / c['ttfa_p50']:.1f}x faster).\n")
    md += breakdown_md(rows, agents)
    md += cost_md(rows, meta, agents)

    slow = []
    for task in meta["task_ids"]:
        st = stats([r for r in rows if r["task"] == task and r["agent"] == "concurrent"])
        if st["n"] and (st["ttfa_p95"] or 0) > 1000:
            slow.append(f"`{task}` (first action p50 {fmt(st['ttfa_p50'])} ms, p95 {fmt(st['ttfa_p95'])} ms)")
    if slow:
        md += "\nConcurrent agent over 1 s to first action (p95): " + ", ".join(slow) + ".\n"
    if meta["dry_run"]:
        md += ("\n> DRY_RUN: no real clicks happened, so the page saw no success events and "
               "task times are empty. Only the pipeline timing is meaningful.\n")
    md += comparisons_md()
    md += voice_md()
    md += safety_md()
    md += webrtc_md()
    return md


def webrtc_md() -> str:
    """WebRTC vs local capture, if bench/webrtc_latency.py has been run."""
    rows = []
    for name, label in (("webrtc_results.json", "screen"), ("webrtc_audio_results.json", "voice")):
        path = os.path.join(BENCH, name)
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                rows.append((label, json.load(f)["summary"]))
    if not rows:
        return ""
    md = ("\n**WebRTC input (`--remote`) vs local capture** (`webrtc_latency.py`, ms, "
          "p50 / p95 (min–max))\n\n| Path | Local | WebRTC | Added by WebRTC |\n|---|---|---|---|\n")
    for label, s in rows:
        md += f"| {label} | {s.get('local', '0 (no transport step)')} | {s.get('webrtc', '-')} | {s['added_by_webrtc']} |\n"
    path = os.path.join(BENCH, "remote_results.json")
    if os.path.exists(path):  # bench/remote_compare.py: the whole agent in each mode
        with open(path, encoding="utf-8") as f:
            summary = json.load(f)["summary"]
        md += ("\nWhole agent, instruction → first action on `click_save` (`remote_compare.py`, "
               "DRY_RUN, N=" + str(summary["local"]["runs"]) + " each, alternated):\n\n"
               "| Input | First action (ms) | Model: request sent → first command (ms) "
               "| Frames sent / captured per run |\n|---|---|---|---|\n")
        for mode, label in (("local", "local capture"), ("remote", "WebRTC (`--remote`)")):
            m = summary[mode]
            md += (f"| {label} | {m['first_action']} | {m['model']} "
                   f"| {fmt(m['frames_sent_per_run'])} / {fmt(m['frames_captured_per_run'])} |\n")
    return md


def comparisons_md() -> str:
    """On/off comparisons of one setting (python -m bench.run_bench --compare NAME)."""
    md = ""
    for name, spec in COMPARISONS.items():
        path = os.path.join(BENCH, f"results_{name}.json")
        if not os.path.exists(path):
            continue
        with open(path, encoding="utf-8") as f:
            saved = json.load(f)
        rows, meta = saved["rows"], saved["meta"]
        md += (f"\n**{spec['title']}** (`--compare {name}`: {meta['mode']}, tasks "
               f"{', '.join(meta['task_ids'])}, N={meta['runs']} each, on and off alternated, "
               f"run {meta['date']})\n\n"
               f"| {spec['setting']} | Success | First action (ms) | Task time (ms) "
               "| Model: request sent → first command (ms) | Model calls / run | Re-targeted "
               "| Stale drops | Wrong actions |\n|---|---|---|---|---|---|---|---|---|\n")
        for agent in spec["agents"]:
            sub = [r for r in rows if r["agent"] == agent]
            if sub:
                st, seg = stats(sub), segments(sub)
                md += (f"| {ON_OFF.get(agent, agent)} | {st['success']}/{st['n']} | {spread(st['ttfa'])} "
                       f"| {spread(st['e2e'])} | {spread(seg['model'])} | {st['calls']:.1f} "
                       f"| {st['retargeted']} | {st['stale']} | {st['wrong']} |\n")
    return md


def safety_md() -> str:
    """Casual speech vs real commands, if bench/safety_test.py has been run."""
    path = os.path.join(BENCH, "safety_results.json")
    if not os.path.exists(path):
        return ""
    with open(path, encoding="utf-8") as f:
        saved = json.load(f)
    meta = saved["meta"]
    md = (f"\n**Safety: casual speech vs commands** (`safety_test.py`, wake word on, run {meta['date']}"
          + (", DRY_RUN" if meta["dry_run"] else ", real clicks")
          + (", stopped early" if meta.get("stopped") else "") + ")\n\n"
          "| Said | Result | Heard as | Actions | Model calls |\n|---|---|---|---|---|\n")
    for r in saved["rows"]:
        result = {True: "PASS", False: "**FAIL**", None: "not judged (DRY_RUN)"}[r["ok"]]
        md += (f"| {r['said']} | {result} | {r['heard'] or '-'} "
               f"| {', '.join(a['kind'] for a in r['actions']) or 'none'} | {r['model_calls']} |\n")
    return md


def voice_md() -> str:
    """Voice latency table, if bench/voice_bench.py has been run."""
    path = os.path.join(BENCH, "voice_results.json")
    if not os.path.exists(path):
        return ""
    with open(path, encoding="utf-8") as f:
        voice = json.load(f)
    md = ("\n**Voice** (real speech-to-text; " + voice["meta"]["note"] + ")\n\n"
          "Headline: **end of the audio → first action**, what the user feels "
          "(it includes end-of-speech detection). Secondary: `speech_end` → first action.\n\n"
          "| Speculative start | Runs | Success | **End of audio → first action (ms)** "
          "| speech_end → first action (ms) | VAD lag: audio_end − true end (ms) "
          "| Model calls / run | Tokens in / out per run |\n|---|---|---|---|---|---|---|---|\n")
    for mode in ("on", "off"):
        sub = [r for r in voice["rows"] if r["speculative"] == mode]
        if sub:
            se = [r["speech_end_to_action_ms"] for r in sub]
            au = [r["audio_end_to_action_ms"] for r in sub]
            lag = [r.get("vad_lag_ms") for r in sub]
            calls = np.mean([r["model_calls"] for r in sub])
            ok = sum(bool(r.get("success")) for r in sub)
            md += (f"| {mode.upper()} | {len(sub)} | {ok}/{len(sub)} | **{spread(au)}** | {spread(se)} "
                   f"| {spread(lag)} | {calls:.1f} "
                   f"| {fmt(per_run(sub, 'tokens_in'))} / {fmt(per_run(sub, 'tokens_out'))} |\n")
    return md


def write_report(rows: list[dict], meta: dict) -> str:
    summary = summary_md(rows, meta)
    md = ("# Benchmark results\n\n" + summary + "\n![latency](latency.png)\n\n"
          "Columns:\n"
          "- *First action*: the (final) instruction is given → first UI action executed. "
          "In `change_mind` this is measured from the corrected instruction.\n"
          "- *Model's first command*: the (final) instruction → the first command parsed "
          "from the model. *First action* minus this is our own overhead (checks + execution).\n"
          "- *Task time*: the first instruction → the test page saw the task completed.\n"
          "- *Stale drops*: commands the concurrent agent refused to run (intent changed, too old, "
          "or the UI under the click changed).\n"
          "- *Wrong actions*: the page saw the action the task says to avoid.\n"
          "- Each timing cell is p50 / p95 (min–max). With N=5, p95 is close to the slowest run.\n"
          "- *Where the time goes*: *ours* is our pipeline (capture, checks, sending, clicking); "
          "*model* is the server, from the request leaving us to the first tool call arriving.\n\n"
          "Raw per-run numbers: `results.json` (prefill run: `results_prefill.json`, "
          "voice: `voice_results.json`). Event logs: `logs/`.\n\n"
          "What is still over 1 s and why (model time vs our pipeline): see "
          "*Reading the results honestly* in the README.\n")
    with open(os.path.join(BENCH, "results.md"), "w", encoding="utf-8") as f:
        f.write(md)
    return summary


def plot(rows: list[dict], task_ids: list[str]) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    colors = {"concurrent": "#257de0", "baseline": "#f47230"}  # validated slots 1 and 2
    text, muted, grid = "#191919", "#666666", "#e6e6e6"
    labels = task_ids + ["all tasks"]
    panels = [("ttfa_ms", "Time to first action (ms): bar = p50, line = min to max"),
              ("e2e_ms", "Task time until the page saw success (ms), successful runs")]

    fig, axes = plt.subplots(1, 2, figsize=(13, 0.55 * len(labels) + 1.6), dpi=150, sharey=True)
    bar_h = 0.3
    for ax, (key, title) in zip(axes, panels):
        top = 1.0
        for i, agent in enumerate(["concurrent", "baseline"]):
            values, lows, highs = [], [], []
            for label in labels:
                sub = [r for r in rows if r["agent"] == agent and (label == "all tasks" or r["task"] == label)]
                got = [r[key] for r in sub if r[key] is not None]
                values.append(pct(got, 50))
                lows.append(min(got) if got else None)
                highs.append(max(got) if got else None)
            ys = np.arange(len(labels)) + (i - 0.5) * (bar_h + 0.04)  # small gap between the pair
            ax.barh(ys, [v or 0 for v in values], height=bar_h, color=colors[agent], label=agent)
            for y, v, lo, hi in zip(ys, values, lows, highs):
                if v is None:
                    continue
                top = max(top, hi)
                if hi > lo:  # min-max range of the runs: the server latency varies a lot
                    ax.plot([lo, hi], [y, y], color=text, linewidth=1, solid_capstyle="butt")
                    ax.plot([lo, lo], [y - 0.07, y + 0.07], color=text, linewidth=1)
                    ax.plot([hi, hi], [y - 0.07, y + 0.07], color=text, linewidth=1)
                ax.text(hi, y, f"  {fmt(v)}", va="center", ha="left", fontsize=8, color=text)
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


def update_readme(summary: str) -> None:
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
    body = (f"{start}\n{summary}\nDetails: [bench/results.md](bench/results.md)\n\n"
            f"![latency](bench/latency.png)\n{end}")
    with open(path, "w", encoding="utf-8") as f:
        f.write(before + body + after)


def report(rows: list[dict], meta: dict) -> None:
    summary = write_report(rows, meta)
    plot(rows, meta["task_ids"])
    sys.stdout.reconfigure(errors="replace")  # the Windows console can't print every symbol
    print("\n" + summary)
    if meta["dry_run"] or meta.get("no_readme"):  # only real, final runs go into the README
        print("wrote bench/results.md, bench/latency.png (README untouched: DRY_RUN/mock)")
    else:
        update_readme(summary)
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
    p.add_argument("--no-readme", action="store_true", help="don't write the README Results section")
    p.add_argument("--out", default="results.json",
                   help="raw results file; anything but results.json is saved without a report")
    p.add_argument("--compare", choices=list(COMPARISONS),
                   help="on/off comparison of one setting: picks the agents, tasks and output file")
    args = p.parse_args()
    if args.compare:
        spec = COMPARISONS[args.compare]
        args.agents, args.tasks = ",".join(spec["agents"]), ",".join(spec["tasks"])
        args.out, args.tag = f"results_{args.compare}.json", f"compare_{args.compare}"

    from dotenv import load_dotenv
    load_dotenv(os.path.join(ROOT, ".env"))  # so DRY_RUN in .env counts for the report too

    with open(os.path.join(BENCH, "tasks.yaml"), encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    results_path = os.path.join(BENCH, args.out)

    if args.report_only:
        with open(results_path, encoding="utf-8") as f:
            saved = json.load(f)
        report(saved["rows"], saved["meta"])
        return

    tasks = cfg["tasks"]
    if args.tasks:
        wanted = args.tasks.split(",")
        tasks = [t for t in tasks if t["id"] in wanted]
    else:  # the full run skips tasks that only exist for one --compare
        tasks = [t for t in tasks if not t.get("compare_only")]
    agents = args.agents.split(",")
    dry = args.mock or os.getenv("DRY_RUN") == "1"

    os.makedirs(LOGS, exist_ok=True)
    page = Page()
    server = start_server(page, int(cfg.get("port", 8765)))
    if not args.no_browser:
        open_test_page(cfg["url"])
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
                          f"stale {row['stale_drops']}, {'OK' if row['success'] else 'FAIL'}", flush=True)
                    if row["stop_reason"] == "esc":
                        raise KeyboardInterrupt
    except KeyboardInterrupt:
        print("\nstopped early (Esc / Ctrl+C), reporting what ran")
    except RuntimeError as exc:
        print(f"\nSTOPPED: {exc}")
    finally:
        server.shutdown()

    if not rows:
        return
    meta = {"mode": ("mock model" if args.mock else "real model") + (", DRY_RUN" if dry else ""),
            "runs": args.runs, "n_tasks": len(tasks), "task_ids": [t["id"] for t in tasks],
            "date": time.strftime("%Y-%m-%d %H:%M"), "dry_run": dry,
            "model": "mock" if args.mock else os.getenv("LIVE_MODEL", "?"),
            "no_readme": args.no_readme}
    with open(results_path, "w", encoding="utf-8") as f:
        json.dump({"meta": meta, "rows": rows}, f, indent=1)
    if args.out == "results.json":
        report(rows, meta)
    elif os.path.exists(os.path.join(BENCH, "results.json")):  # show the new comparison too
        with open(os.path.join(BENCH, "results.json"), encoding="utf-8") as f:
            saved = json.load(f)
        report(saved["rows"], saved["meta"])


if __name__ == "__main__":
    main()
