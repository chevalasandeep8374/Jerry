"""python -m skydive --selftest : prove that the four loops work together, with the overlay on.

Real model, bench/test_page.html, a synthetic voice instead of the microphone. Four blocks in
the order overlay ON, OFF, OFF, ON (so a slow network hits both the same); each block does
5 spoken and 5 typed commands, and one more while the user simply goes on talking.

    python -m skydive --selftest                 # real clicks: do not touch the PC
    DRY_RUN=1 python -m skydive --selftest       # the same without clicking
    python -m skydive --selftest --blocks on     # only one block (quick look)
    python -m skydive --selftest --report-only   # write the report again from the last run

Writes bench/selftest/report.md and timeline.png. The run stops if the test page is not in
front any more (so a click can never land in another window) and on the Esc key.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time

import numpy as np

from bench import run_bench as rb
from bench.voice_bench import make_wav
from skydive import win
from skydive.selftest_child import CHAT, COMMANDS
from skydive.selftest_child import main as child  # noqa: F401  (used by __main__)

FOLDER = os.path.join(rb.BENCH, "selftest")
SAVED = os.path.join(rb.LOGS, "selftest_last.json")  # the last run, with what the page saw
PORT = 8765
URL = f"http://127.0.0.1:{PORT}/test_page.html"
FOUR = ("observe", "listen", "infer", "execute")
TARGET_MS, TARGET_LAG_MS = 1000, 10
BEAT_S = 0.06


def speech_files() -> dict[str, str]:
    """Sentence -> WAV file. Made once with Windows text-to-speech."""
    files = {}
    for i, text in enumerate([*(text for text, _ in COMMANDS), CHAT]):
        files[text] = os.path.join(rb.BENCH, "voice", f"selftest_{i}.wav")
        if not os.path.exists(files[text]):
            make_wav(text, files[text])
    return files


# ---------------------------------------------------------------- run the blocks

def run_block(page: rb.Page, mode: str, run: str, dry: bool) -> dict:
    for end in (".json", ".jsonl"):
        path = os.path.join(rb.LOGS, run + end)
        if os.path.exists(path):
            os.remove(path)
    rb.prepare_page(page, run, dry, URL)
    if not (page.has_focus() and rb.page_is_on_top()):
        raise RuntimeError("the test page is not in front")
    # stdin: the child stops by itself if this process dies
    proc = subprocess.Popen([sys.executable, "-m", "skydive", "--selftest-child", mode, run],
                            cwd=rb.ROOT, stdin=subprocess.PIPE)
    deadline, lost = time.time() + 240, None
    while proc.poll() is None:
        if page.has_focus() and rb.page_is_on_top():
            lost = None
        elif lost is None:
            lost = time.time()
        if (lost and time.time() - lost > 0.3) or time.time() > deadline:
            proc.kill()
            raise RuntimeError(f"stopped: '{rb.foreground_title()}' is in front of the test page "
                               f"(last mouse or key input {win.seconds_since_input():.1f} s ago)" if lost
                               else "stopped: the block took too long")
        time.sleep(0.01)
    with open(os.path.join(rb.LOGS, f"{run}.json"), encoding="utf-8") as f:
        block = json.load(f)
    block["run"] = run
    with page.lock:
        block["page"] = [(t, e["target"]) for t, e in page.events if e.get("type") == "click"]
    if block.get("error"):
        raise RuntimeError(block["error"])
    return block


# ---------------------------------------------------------------- numbers

def analyse(block: dict) -> None:
    """Add the events of its log, and the moments of every command, to a block."""
    events = block["events"] = rb.read_log(os.path.join(rb.LOGS, f"{block['run']}.jsonl"))
    for c in block["commands"]:
        mine = [e for e in events if c["begin"] <= e["t"] <= c["until"]]
        named = lambda *names: [e for e in mine if e["event"] in names]
        click = next((e for e in named("command_executed") if e["kind"] != "done"), None)
        if click is None:
            continue
        parsed = [e["t"] for e in named("command_parsed") if e["t"] <= click["t"] and e["kind"] != "done"]
        sent = [e["t"] for e in named("model_request_sent") if not parsed or e["t"] <= parsed[-1]]
        speech = [e["t"] for e in named("speech_end")]
        usage = [e["t"] for e in named("model_usage") if e["t"] > click["t"]]
        ms = lambda times, i=0: round((times[i] - c["end_t"]) * 1000) if times else None
        c["heard"] = ms(speech)            # end of speech noticed AND transcript ready
        c["sent"] = ms(sent, -1)           # request to the model
        c["parsed"] = ms(parsed, -1)       # first tool call complete
        c["ms"] = round((click["t"] - c["end_t"]) * 1000)
        act = (click["t"] - click.get("exec_ms", 0) / 1000, click["t"])
        c["act"], c["sent_t"], c["stream_end"] = act, sent[-1] if sent else None, usage[0] if usage else None
        c["correct"] = next((target for t, target in block["page"] if c["begin"] <= t <= c["until"]), None) == c["target"]
        # What did the other loops do around the click? A click takes a few ms, so look one beat
        # further on both sides (BEAT_S): new audio arrives every 60 ms, a capture every 33 ms.
        during = {name for t, d, name in block["turns"] if t + d >= act[0] - BEAT_S and t <= act[1] + BEAT_S}
        streaming = bool(sent and usage) and sent[-1] <= act[0] and usage[0] >= act[1]
        c["together"] = {"observe", "listen", "execute"} <= during and streaming
        # New words that arrived while a model answer (the decision or the check after it) was open.
        answers, opened = [], None
        for e in named("model_request_sent", "model_usage"):
            if e["event"] == "model_request_sent":
                opened = e["t"]
            elif opened is not None:
                answers.append((opened, e["t"]))
                opened = None
        c["words"] = sum(e["event"] == "transcript" and not e["final"] and any(a <= e["t"] <= b for a, b in answers)
                         for e in mine)


def p(values, q) -> float:
    return float(np.percentile(values, q)) if len(values) else float("nan")


def median_difference(a: list, b: list) -> tuple[float, float, float]:
    """Median(a) - median(b) and its 95% interval (bootstrap: draw again 10,000 times)."""
    rng = np.random.default_rng(1)
    a, b = np.array(a, float), np.array(b, float)
    draws = (np.median(rng.choice(a, (10_000, len(a))), axis=1)
             - np.median(rng.choice(b, (10_000, len(b))), axis=1))
    return float(np.median(a) - np.median(b)), p(draws, 2.5), p(draws, 97.5)


def table(head: list[str], rows: list[list]) -> str:
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    return "\n".join(lines + ["| " + " | ".join(str(x) for x in row) + " |" for row in rows])


def report(blocks: list[dict]) -> str:
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(os.path.getmtime(SAVED)))  # end of the run
    for block in blocks:
        analyse(block)
    on = [b for b in blocks if b["overlay"]]
    off = [b for b in blocks if not b["overlay"]]
    real = all(b["real"] for b in blocks)
    commands = lambda group, how: [c for b in group for c in b["commands"] if c["how"] == how and not c["chat"]]
    times = lambda group, how: [c["ms"] for c in commands(group, how) if "ms" in c]
    lag = lambda group: [x for b in group for x in b["lag"]]
    checks: list[tuple[str, bool, str]] = []
    add = lambda name, ok, text: checks.append((name, bool(ok), text))
    parts = []

    if on:
        every = [c for b in on for c in b["commands"]]
        # a) alive and together
        beats = [(d * 1000, n) for b in on for t, d, n in b["turns"] if b["start_t"] <= t <= b["end_t"]]
        seconds = sum(b["end_t"] - b["start_t"] for b in on)
        alive = all(any(c["begin"] <= t <= c["until"] and n == name for t, _, n in b["turns"])
                    for b in on for c in b["commands"] for name in FOUR)
        add("a. All four loops alive in every command", alive,
            ", ".join(f"{name} {sum(n == name for _, n in beats) / seconds:.1f}" for name in FOUR) + " turns per second")
        done = [c for c in every if "act" in c]
        together = sum(c["together"] for c in done)
        add("a. Within 60 ms of the click: new audio, a new capture, and the model is still streaming", together == len(done) and done,
            f"{together} of {len(done)} clicks")
        chats = [c for c in every if c["chat"]]
        add("a. Listen keeps writing words while the model answers (user goes on talking)",
            chats and all(c.get("words") for c in chats),
            ", ".join(f"{c.get('words', 0)} updates" for c in chats))
        rows = []
        for name in FOUR:
            mine = [d for d, n in beats if n == name]
            rows.append([name, f"{len(mine):,}", f"{len(mine) / seconds:.1f}", f"{p(mine, 95):.2f}", f"{max(mine):.1f}"])
        parts.append("### Heartbeats (overlay ON)\n\nOne turn = asyncio gave this loop the thread once.\n\n"
                     + table(["loop", "turns", "per second", "p95 length (ms)", "longest (ms)"], rows))

    # b) lag
    for name, group in (("ON", on), ("OFF", off)):
        if group:
            add(f"b. Event-loop lag, overlay {name}: p95 < {TARGET_LAG_MS} ms", p(lag(group), 95) < TARGET_LAG_MS,
                f"p50 {p(lag(group), 50):.2f} / p95 {p(lag(group), 95):.2f} ms ({len(lag(group)):,} timers)")
    if on and off:
        extra = p(lag(on), 95) - p(lag(off), 95)
        own = [p(b["lag"], 95) for b in off]
        add("b. The overlay adds no lag (p95 difference < 1 ms)", extra < 1,
            f"{extra:+.2f} ms (the two OFF blocks alone: {min(own):.2f} and {max(own):.2f} ms)")

    if on:
        # c) back pressure
        totals = [next(e for e in reversed(b["events"]) if e["event"] == "observe_stats" and e.get("final")) for b in on]
        shots = [e["t"] for b in on for e in b["events"] if e["event"] == "capture" and b["start_t"] <= e["t"] <= b["end_t"]]
        fps = len(shots) / sum(b["end_t"] - b["start_t"] for b in on)
        captured, sent = sum(t["total_captured"] for t in totals), sum(t["total_sent"] for t in totals)
        add("c. About 30 captures per second (27 or more)", fps >= 27, f"{fps:.1f} FPS")
        add("c. Only changed frames are sent", sent < captured / 5,
            f"{captured:,} captured, {sent} sent ({sent / captured:.1%})")
        # d) capture
        shots_ok = [b["capture"] for b in on]
        add("d. The overlay is not in captured frames",
            all(c["differs_pct"] < 1 and c["control_pct"] > 20 for c in shots_ok),
            f"{max(c['differs_pct'] for c in shots_ok)}% of its area differs from the desktop behind "
            f"({shots_ok[0]['method']}; with the protection off: {min(c['control_pct'] for c in shots_ok):.0f}%)")
        # e) focus
        updates = sum(b["focus"]["updates"] for b in on)
        changes = [c for b in on for c in b["focus"]["changes"]]
        add("e. The focus never changed", not changes,
            f"{updates:,} overlay updates" + (f"; changes: {changes}" if changes else ", 0 changes"))
        pressed = [b["buttons"] for b in on]
        add(f"e. Pause, Resume and Stop work and keep the focus ({'real mouse' if real else 'simulated'} clicks)",
            all(all(x.values()) for x in pressed), f"{3 * len(pressed)} presses")
        # f) speed
        for how, label in (("voice", "user stops speaking"), ("typed", "instruction typed")):
            t, asked = times(on, how), commands(on, how)
            add(f"f. {label} → first action, p50 < {TARGET_MS:,} ms", p(t, 50) < TARGET_MS and len(t) == len(asked),
                f"{p(t, 50):,.0f} ms (N={len(t)} of {len(asked)})")
            add(f"f. {label} → first action, p95 < {TARGET_MS:,} ms", p(t, 95) < TARGET_MS and len(t) == len(asked),
                f"{p(t, 95):,.0f} ms, slowest {max(t, default=float('nan')):,.0f} ms")
        talking = [c["ms"] for b in blocks for c in b["commands"] if c["chat"] and "ms" in c]
        add("f. user goes on talking right after the command → first action < 1,000 ms (all blocks)",
            bool(talking) and max(talking) < TARGET_MS, ", ".join(f"{t:,.0f}" for t in talking) + " ms")
        if real:
            right = [bool(c.get("correct")) for b in blocks for c in b["commands"]]
            add("f. The right button was clicked (all blocks)", all(right), f"{sum(right)} of {len(right)}")

    rows = []
    for name, group in (("ON", on), ("OFF", off)):
        for how in ("voice", "typed"):
            mine = [c for c in commands(group, how) if "ms" in c]
            if mine:
                cell = lambda key: f"{p([c[key] for c in mine if c[key] is not None], 50):,.0f}"
                t = [c["ms"] for c in mine]
                rows.append([name, how, len(mine), *(cell(k) for k in ("heard", "sent", "parsed", "ms")),
                             f"{p(t, 95):,.0f}", f"{min(t):,} – {max(t):,}"])
    parts.append("### Where the time goes\n\nMedian ms after the user stopped speaking (or after the typed text). "
                 "The request can leave BEFORE the end of speech is certain: that is the speculative start.\n\n"
                 + table(["overlay", "input", "N", "speech end noticed + transcript", "request sent",
                          "first tool call parsed", "action done (p50)", "action done (p95)", "range"], rows))

    # g) ON vs OFF
    if on and off:
        for how in ("voice", "typed"):
            diff, low, high = median_difference(times(on, how), times(off, how))
            add(f"g. {how}: overlay ON − OFF is within noise", low <= 0 <= high,
                f"{diff:+,.0f} ms (95% interval {low:+,.0f} to {high:+,.0f} ms)")
    add("Every model session and loop closed cleanly", all(b["clean_stop"] for b in blocks), f"{len(blocks)} blocks")

    passed = sum(ok for _, ok, _ in checks)
    main_table = table(["", "check", "measured"], [["PASS" if ok else "**FAIL**", n, t] for n, ok, t in checks])
    head = (f"# SkyDive self-test\n\n{when} · "
            f"{'real clicks' if real else 'DRY RUN (no real clicks)'} · blocks: "
            f"{', '.join('ON' if b['overlay'] else 'OFF' for b in blocks)} · synthetic voice (Windows "
            f"text-to-speech) instead of a microphone · real model\n\n**{passed} of {len(checks)} checks passed.**\n")
    text = "\n\n".join([head + "\n" + main_table, *parts,
                        "### One command, all four loops\n\n![timeline](timeline.png)"]) + "\n"
    os.makedirs(FOLDER, exist_ok=True)
    with open(os.path.join(FOLDER, "report.md"), "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    if on:
        timeline(on)
    for n, ok, t in checks:
        print(f"{'PASS' if ok else 'FAIL'}  {n}: {t}")
    print(f"\n{passed} of {len(checks)} checks passed. Wrote bench/selftest/report.md and timeline.png")
    return text


# ---------------------------------------------------------------- the picture

def timeline(blocks: list[dict]) -> None:
    """One command during which the user goes on talking: one row per loop."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    found = [(b, c) for b in blocks for c in b["commands"] if c["chat"] and c.get("stream_end")]
    if not found:
        return
    block, c = max(found, key=lambda bc: bc[1]["words"])
    zero, left, right = c["end_t"], c["start_t"] - 0.15, max(c["stream_end"], c["chat"][0] + 1.2) + 0.4
    ms = lambda t: (t - zero) * 1000
    ink, soft, blue, pale, gray = "#191919", "#666666", "#257de0", "#a9cbf3", "#c9c9c9"
    plt.rcParams.update({"font.family": "Segoe UI", "font.size": 11})
    fig, ax = plt.subplots(figsize=(12, 5.2), dpi=150)
    rows = {"user": 4, "observe": 3, "listen": 2, "infer": 1, "execute": 0}

    def bar(row, start, end, color, text="", inside="white"):
        start, end = max(start, left), min(end, right)
        if end > start:
            ax.barh(rows[row], ms(end) - ms(start), left=ms(start), height=0.46, color=color, linewidth=0)
            if text:
                ax.text(ms(start) + 30, rows[row], text, va="center", color=inside, fontsize=10, clip_on=True)

    inside = [e for e in block["events"] if left <= e["t"] <= right]
    bar("user", c["start_t"], zero, gray, f"“{c['text']}”", ink)
    bar("user", c["chat"][0], c["chat"][1], gray, "goes on talking to a friend", ink)
    for e in inside:
        if e["event"] == "capture":
            bar("observe", e["t"], e["t"] + e["ms"] / 1000, pale)
        elif e["event"] == "frame_captured":
            bar("observe", e["t"] - e["capture_ms"] / 1000, e["t"], blue)
        elif e["event"] == "transcript" and not e["final"]:
            bar("listen", e["t"] - 0.006, e["t"] + 0.006, blue)
    bar("infer", c["sent_t"], zero + c["parsed"] / 1000, pale, "request → first tool call", ink)
    bar("infer", zero + c["parsed"] / 1000, c["stream_end"], blue, "still streaming")
    bar("execute", min(c["act"][0], c["act"][1] - 0.008), c["act"][1], blue)  # at least 8 ms, else invisible
    ax.text(ms(c["act"][1]) + 30, 0, "check target, click", va="center", color=soft, fontsize=10)

    for t, text in ((zero, "user stopped speaking"), (c["act"][1], f"{'click' if block['real'] else 'click (dry run)'}, {c['ms']:,} ms later")):
        ax.axvline(ms(t), color=ink, linewidth=1.2, linestyle=(0, (4, 3)), zorder=3)
        ax.annotate(text, (ms(t), 4.42), xytext=(-5 if t == zero else 5, 0), textcoords="offset points", ha="right" if t == zero else "left",
                    color=ink, fontsize=11, fontweight="semibold")
    notes = {"user": "User", "observe": "Observe\nevery capture", "listen": "Listen\neach new word",
             "infer": "Infer", "execute": "Execute"}
    ax.set_yticks(list(rows.values()), [notes[r] for r in rows], color=ink)
    ax.set_xlim(ms(left), ms(right))
    ax.set_ylim(-0.5, 4.75)
    ax.set_xlabel("ms after the user stopped speaking (dark blue in Observe: a changed frame was sent)", color=soft)
    ax.tick_params(length=0, labelcolor=soft)
    for label in ax.get_yticklabels():
        label.set_color(ink)
    ax.grid(axis="x", color="#e7e7e7", linewidth=0.8)
    ax.set_axisbelow(True)
    for side in ax.spines.values():
        side.set_visible(False)
    ax.set_title(f"All four loops work at the same time ({'real clicks' if block['real'] else 'dry run'}, overlay on)", loc="left", color=ink,
                 fontsize=14, fontweight="semibold", pad=14)
    fig.tight_layout()
    fig.savefig(os.path.join(FOLDER, "timeline.png"), facecolor="white")
    plt.close(fig)


# ---------------------------------------------------------------- start

def main(argv: list[str]) -> None:
    a = argparse.ArgumentParser(prog="skydive --selftest")
    a.add_argument("--blocks", nargs="+", choices=["on", "off"], default=["on", "off", "off", "on"])
    a.add_argument("--report-only", action="store_true", help="analyse the last run again")
    args = a.parse_args(argv)
    sys.stdout.reconfigure(errors="replace")
    if args.report_only:
        with open(SAVED, encoding="utf-8") as f:
            report(json.load(f))
        return

    dry = os.getenv("DRY_RUN") == "1"
    for folder in (FOLDER, rb.LOGS, os.path.join(rb.BENCH, "voice")):
        os.makedirs(folder, exist_ok=True)
    speech_files()
    page = rb.Page()
    server = rb.start_server(page, PORT)
    rb.open_test_page(URL)
    blocks = []
    try:
        for i, mode in enumerate(args.blocks, 1):
            print(f"block {i} of {len(args.blocks)}: overlay {mode.upper()}", flush=True)
            blocks.append(run_block(page, mode, f"selftest_{i}_{mode}", dry))
    except RuntimeError as exc:
        sys.exit(f"\nSELF-TEST NOT FINISHED: {exc}. No report was written.")
    finally:
        server.shutdown()
    with open(SAVED, "w", encoding="utf-8") as f:
        json.dump(blocks, f)
    report(blocks)
