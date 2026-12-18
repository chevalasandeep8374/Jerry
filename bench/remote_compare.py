"""End to end: WebRTC input (--remote) vs local capture, same agent, same task.

Alternates the two input modes, N runs each, on click_save, and times
instruction -> first action (plus the model's share and frames sent/captured).

Runs with DRY_RUN=1 (actions are logged, not performed). In --remote mode a
second browser window shares the screen; with real clicks the focus guard
would stop the run as soon as that window appears. First-action time doesn't
depend on the click itself. The sharing window is placed off-screen, so the
model sees the same test page in both modes. VERIFY_DONE=0: only the first
action matters here.

Usage:  python -m bench.remote_compare [--runs 5]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time

import yaml

from bench import run_bench as rb
from bench import webrtc_latency as wl

TEXT = "Click the green Save button."


def summarize(events: list[dict], mode: str, run_id: str) -> dict:
    t0 = rb.first_t(events, "speech_end")
    after = lambda name: [e for e in events if e["event"] == name and t0 and e["t"] >= t0]
    acts = [e for e in after("command_executed") if e.get("kind") != "done"]
    req, parsed = after("model_request_sent"), after("command_parsed")
    ms = lambda a, b: None if a is None or b is None else round((a - b) * 1000, 1)
    return {"run_id": run_id, "mode": mode,
            "ttfa_ms": ms(acts[0]["t"], t0) if acts else None,
            "model_ms": ms(parsed[0]["t"], req[0]["t"]) if req and parsed else None,
            "prefilled": bool(req and req[0].get("prefilled")),
            # --remote: was the browser already sharing when the instruction came?
            "connected_first": any(e["event"] == "remote_connection" and e.get("state") == "connected"
                                   and t0 and e["t"] < t0 for e in events) if mode == "remote" else None,
            **rb.frames(events)}


async def share_screen() -> None:
    await wl.connect_browser()


def main() -> None:
    p = argparse.ArgumentParser(description="--remote (WebRTC) vs local capture, end to end")
    p.add_argument("--runs", type=int, default=5)
    p.add_argument("--warmup", type=float, default=15.0,
                   help="seconds before the instruction: Edge needs ~7 s to start sharing")
    args = p.parse_args()

    with open(os.path.join(rb.BENCH, "tasks.yaml"), encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    page = rb.Page()
    server = rb.start_server(page, int(cfg.get("port", 8765)))
    rb.open_test_page(cfg["url"])
    wl.PORT = 8770  # the agent's --remote port
    env = dict(os.environ, DRY_RUN="1", VERIFY_DONE="0")
    rows = []
    try:
        for rep in range(1, args.runs + 1):
            for mode in ("local", "remote"):
                run_id = f"remote_cmp_{mode}_{rep}"
                log_path = os.path.join(rb.LOGS, f"{run_id}.jsonl")
                if os.path.exists(log_path):
                    os.remove(log_path)
                rb.prepare_page(page, run_id, True, cfg["url"])
                cmd = [sys.executable, "-m", "agent.main", "--text", TEXT, "--warmup", str(args.warmup),
                       "--exit-on-done", "--timeout", "25", "--run", run_id]
                if mode == "remote":
                    cmd.append("--remote")
                proc = subprocess.Popen(cmd, cwd=rb.ROOT, env=env)
                browser = None
                if mode == "remote":
                    time.sleep(2.0)  # the agent's WebRTC server is up
                    browser = wl.start_browser("edge", extra=["--window-position=-2400,0"])
                    try:
                        asyncio.run(share_screen())
                    except Exception as e:  # count it as a failed run, and clean up
                        print(f"remote #{rep}: WebRTC did not start: {e}", flush=True)
                        proc.kill()
                try:
                    proc.wait(timeout=45)
                except subprocess.TimeoutExpired:
                    proc.kill()
                if browser is not None:
                    try:
                        asyncio.run(wl.close_browser())
                    except Exception:
                        browser.terminate()
                    time.sleep(1.0)
                row = summarize(rb.read_log(log_path), mode, run_id)
                rows.append(row)
                print(f"{mode:>6} #{rep}: first action {rb.fmt(row['ttfa_ms'])} ms, model "
                      f"{rb.fmt(row['model_ms'])} ms, frames {row['frames_sent']}/"
                      f"{row['frames_captured']}"
                      + ("" if row["connected_first"] is None else f", connected first: {row['connected_first']}"),
                      flush=True)
    finally:
        server.shutdown()

    summary = {mode: {"runs": sum(r["mode"] == mode for r in rows),
                      "first_action": rb.spread([r["ttfa_ms"] for r in rows if r["mode"] == mode]),
                      "model": rb.spread([r["model_ms"] for r in rows if r["mode"] == mode]),
                      "first_action_p50": rb.pct([r["ttfa_ms"] for r in rows if r["mode"] == mode], 50),
                      "frames_sent_per_run": rb.per_run([r for r in rows if r["mode"] == mode], "frames_sent"),
                      "frames_captured_per_run": rb.per_run([r for r in rows if r["mode"] == mode],
                                                            "frames_captured")}
               for mode in ("local", "remote")}
    with open(os.path.join(rb.BENCH, "remote_results.json"), "w", encoding="utf-8") as f:
        json.dump({"summary": summary, "rows": rows}, f, indent=1)
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
