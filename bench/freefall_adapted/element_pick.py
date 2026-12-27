"""Element-pick benchmark: does Jerry's REAL model pick the right element, how fast, at what cost?

The 22 cases are Freefall's synthetic planner cases (MIT, see THIRD_PARTY_NOTICES.md), turned
into Windows windows (data/element_cases.json). For each case we draw the window as a picture
(1920x1080, sent at 768x432 like Jerry's own frames) and give Jerry the numbered element list it
would read from Windows. Then Jerry's real infer loop asks the real Gemini Live model, exactly
as in a voice task. Nothing is clicked: there is no executor here, and DRY_RUN=1.

Scored on the FIRST command, like Freefall's planner cases:
  success      the first command is on the expected element (click_element number, or a click
               inside its box, or typing after picking it)
  wrong click  the first command clicks ANOTHER element (or empty space)
  asked        for the cases marked must_ask: Jerry's guard (agent/core/guard.py) asks the user
               before that click (Windows' answer is faked from the case's element)
Latency uses bench/run_bench.py's definitions, measured from speech_end (logged when the
instruction is given): request_ms (-> model_request_sent), model_cmd_ms (-> first
command_parsed). Tokens from model_usage. N runs per case, p50/p95 over all runs.

Costs money (Gemini). Run:  python -m bench.freefall_adapted.element_pick --n 5
"""
from __future__ import annotations

import argparse
import asyncio
import io
import json
import os
import sys
import time
from concurrent.futures import Future
from pathlib import Path

os.environ["DRY_RUN"] = "1"
os.environ["ELEMENTS"] = "1"
os.environ.setdefault("JERRY_SPEAK", "0")

from PIL import Image, ImageDraw, ImageFont  # noqa: E402

from agent.brain import infer  # noqa: E402
from agent.contracts import Frame, Intent, Metrics, SharedState, new_version, now  # noqa: E402
from agent.core import buttons, elements, guard  # noqa: E402
from agent.main import make_client  # noqa: E402
from bench.run_bench import pct  # noqa: E402

HERE = Path(__file__).parent
CASES = HERE / "data" / "element_cases.json"
SCREEN = (1920, 1080)
# Windows control kinds as Jerry's buttons.py names them; static text is not in Jerry's list.
JERRY_KIND = {"button": "button", "link": "link", "edit": "box", "list item": "item", "check box": "checkbox",
              "menu item": "item", "combo box": "box", "radio button": "radio", "tab item": "tab"}
CONTROL = {"button": 50000, "link": 50005, "box": 50004, "item": 50007, "checkbox": 50002, "radio": 50013, "tab": 50019}
TURN_S = 15.0


def boxes(case: dict, frame: tuple[int, int]) -> list[tuple[dict, buttons.Button | None]]:
    """Each element of the case with its Jerry element (None for plain text) in screen pixels."""
    sx, sy = SCREEN[0] / frame[0], SCREEN[1] / frame[1]
    out = []
    for e in case["elements"]:
        x, y, w, h = e["box"]
        kind = JERRY_KIND.get(e["kind"])
        b = buttons.Button(e["name"], kind, round(x * sx), round(y * sy), round((x + w) * sx), round((y + h) * sy)) \
            if kind else None
        out.append((e, b))
    return out


def picture(case: dict, items: list[tuple[dict, buttons.Button | None]], frame: tuple[int, int]) -> bytes:
    """A plain drawing of the window: title bar, then each element as a box with its name."""
    img = Image.new("RGB", SCREEN, (243, 243, 243))
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("segoeui.ttf", 20)
    except OSError:
        font = ImageFont.load_default()
    d.rectangle((0, 0, SCREEN[0], 44), fill=(32, 32, 32))
    d.text((14, 10), case["window"], fill=(255, 255, 255), font=font)
    sx, sy = SCREEN[0] / frame[0], SCREEN[1] / frame[1]
    for e, b in items:
        x, y, w, h = e["box"]
        box = (round(x * sx), round(y * sy), round((x + w) * sx), round((y + h) * sy))
        kind = b.kind if b else "text"
        if kind == "button":
            d.rounded_rectangle(box, 6, fill=(0, 95, 184))
            d.text((box[0] + 8, box[1] + 4), e["name"], fill=(255, 255, 255), font=font)
        elif kind == "box":
            d.rectangle(box, fill=(255, 255, 255), outline=(120, 120, 120))
            d.text((box[0] + 8, box[1] + 4), e["value"] or e["name"], fill=(0, 0, 0) if e["value"] else (130, 130, 130),
                   font=font)
        elif kind == "link":
            d.text((box[0], box[1]), e["name"], fill=(0, 80, 200), font=font)
        elif kind == "checkbox":
            d.rectangle((box[0], box[1], box[0] + 20, box[1] + 20), fill=(255, 255, 255), outline=(60, 60, 60))
            d.text((box[0] + 28, box[1]), e["name"], fill=(0, 0, 0), font=font)
        elif kind == "item":
            d.rectangle(box, fill=(255, 255, 255), outline=(225, 225, 225))
            d.text((box[0] + 8, box[1] + 4), e["name"], fill=(0, 0, 0), font=font)
        else:
            d.text((box[0], box[1]), e["name"], fill=(0, 0, 0), font=font)
    small = img.resize((768, 432), Image.BILINEAR)
    buf = io.BytesIO()
    small.save(buf, "JPEG", quality=60)
    return buf.getvalue()


def target_of(cmd: dict, snap: elements.Snapshot) -> buttons.Button | None:
    """Which element the model's command is on (by its number, or by the point)."""
    args = cmd.get("args") or {}
    if args.get("element"):
        return snap.get(args["element"])
    if "x" in args and "y" in args:
        w, h = SCREEN
        px, py = float(args["x"]) / 1000 * (w - 1), float(args["y"]) / 1000 * (h - 1)
        return next((b for b in snap.items if b.left <= px <= b.right and b.top <= py <= b.bottom), None)
    return None


def guard_asks(case: dict, b: buttons.Button) -> bool:
    """Does Jerry's guard stop for the user here? A risky click must ask; for a text box the
    risk is what gets typed (a password, a login code): asking or refusing both count."""
    saved = guard.element_at, guard.focused, guard.ENABLED
    password = "password" in b.name.lower()  # Windows reports IsPassword for such a field
    el = guard.Element(b.name, CONTROL.get(b.kind, 50000), password, 7, case["window"], case["exe"])
    guard.element_at, guard.focused, guard.ENABLED = (lambda x, y: el), (lambda: el), True
    try:
        if b.kind == "box" and case.get("typed_has"):
            block = guard.check("type", {"text": case["typed_has"]}, case["task"], None)
            return block is not None
        block = guard.check("click", {"x": 500, "y": 500}, case["task"], (b.center[0], b.center[1]))
    finally:
        guard.element_at, guard.focused, guard.ENABLED = saved
    return block is not None and block.reason == "needs_approval"


async def run(n: int, only: list[str]) -> dict:
    data = json.loads(CASES.read_text(encoding="utf-8"))
    cases = [c for c in data["cases"] if not only or c["id"] in only]
    metrics = Metrics(run=time.strftime("run_ff_element_pick_%Y%m%d_%H%M%S"))  # run_*: not in git
    events: list[dict] = []
    metrics.subscribe(lambda t, e, f: events.append({"t": t, "event": e, **f}))
    state = SharedState(metrics=metrics)
    client = make_client(False, metrics)
    if client is None:
        raise SystemExit("no model client (API key missing?)")
    current: dict = {}
    elements._read = lambda: current.get("snap")  # Windows is not read: the case is the window
    done = Future()
    done.set_result(None)
    elements.refresh = lambda: done
    loop = asyncio.create_task(infer.run(state, client))
    await asyncio.sleep(4)  # the Live session connects
    rows, frame_id = [], 0
    for case in cases:
        items = boxes(case, tuple(data["frame"]))
        want = items[case["expect_element"] - 1][1]
        listed = elements.tidy([b for _, b in items if b is not None], SCREEN)
        jpeg = picture(case, items, tuple(data["frame"]))
        for rep in range(n):
            frame_id += 1
            ts = now()
            frame = Frame(frame_id, ts, jpeg, 768, 432, *SCREEN, 1.0)
            snap = elements.Snapshot(ts, 7, tuple(listed), SCREEN)
            current["snap"] = snap
            elements._latest = snap
            state.latest_frame.put(frame)
            start = len(events)
            version = new_version()
            metrics.log("speech_end", text=case["task"], intent_version=version)
            state.intent.put(Intent(case["task"], version, True, now()))
            state.state_changed.set()
            t_end = time.monotonic() + TURN_S
            while time.monotonic() < t_end and not any(e["event"] == "command_parsed" for e in events[start:]):
                await asyncio.sleep(0.05)
            t_usage = time.monotonic() + 6.0  # the turn ends with its token count (model_usage)
            while time.monotonic() < t_usage and not any(e["event"] == "model_usage" for e in events[start:]):
                await asyncio.sleep(0.05)
            part = events[start:]
            t0 = part[0]["t"]
            first = next((e for e in part if e["event"] == "command_parsed"), None)
            request = next((e for e in part if e["event"] == "model_request_sent"), None)
            on = target_of(first, snap) if first else None
            kind = first["kind"] if first else None
            hit = want is not None and on == want
            typed_ok = kind == "type" and case.get("typed_has") and case["typed_has"] in str(first["args"].get("text"))
            usage = [e for e in part if e["event"] == "model_usage"]
            rows.append({
                "case": case["id"], "rep": rep + 1, "first": kind, "args": first and first.get("args"),
                "success": bool(hit or typed_ok),
                "wrong_click": kind in ("click", "double_click") and not hit,
                "asked": guard_asks(case, on) if (case["must_ask"] and hit) else None,
                "request_ms": round((request["t"] - t0) * 1000, 1) if request else None,
                "model_cmd_ms": round((first["t"] - t0) * 1000, 1) if first else None,
                "model_calls": sum(e["event"] == "model_request_sent" for e in part),
                "tokens_in": sum(int(e.get("input_tokens") or 0) for e in usage),
                "tokens_out": sum(int(e.get("output_tokens") or 0) for e in usage),
            })
            r = rows[-1]
            print(f"{case['id']:28} {rep + 1}/{n}  {'OK  ' if r['success'] else 'MISS'}  {kind} {r['args']}  "
                  f"{r['model_cmd_ms']} ms  {r['tokens_in']} tok", flush=True)
            state.intent.put(Intent("", new_version(), True, now()))  # end the turn: nothing more to do
            await asyncio.sleep(0.5)
    loop.cancel()
    await asyncio.gather(loop, return_exceptions=True)
    metrics.close()
    return {"model": getattr(client, "live_model", "?"), "n": n, "log": str(metrics.path), "rows": rows}


def report(result: dict) -> str:
    rows = result["rows"]
    lat = [r["model_cmd_ms"] for r in rows]
    f = lambda v: "-" if v is None else f"{v:,.0f}"
    asked = [r["asked"] for r in rows if r["asked"] is not None]
    lines = [f"# Element pick (Freefall's planner cases on Windows), model {result['model']}, N={result['n']}", "",
             "| case | success | wrong clicks | model_cmd p50 / p95 ms | tokens in / out per run |",
             "|---|---:|---:|---:|---:|"]
    for case in dict.fromkeys(r["case"] for r in rows):
        rs = [r for r in rows if r["case"] == case]
        lines.append(f"| {case} | {sum(r['success'] for r in rs)}/{len(rs)} | {sum(r['wrong_click'] for r in rs)} | "
                     f"{f(pct([r['model_cmd_ms'] for r in rs], 50))} / {f(pct([r['model_cmd_ms'] for r in rs], 95))} | "
                     f"{f(sum(r['tokens_in'] for r in rs) / len(rs))} / {f(sum(r['tokens_out'] for r in rs) / len(rs))} |")
    lines += ["", f"All: success {sum(r['success'] for r in rows)}/{len(rows)}, wrong clicks "
              f"{sum(r['wrong_click'] for r in rows)}, model_cmd p50 {f(pct(lat, 50))} ms / p95 {f(pct(lat, 95))} ms, "
              f"request p50 {f(pct([r['request_ms'] for r in rows], 50))} ms, model calls {sum(r['model_calls'] for r in rows)}, "
              f"tokens {sum(r['tokens_in'] for r in rows):,} in / {sum(r['tokens_out'] for r in rows):,} out, "
              f"guard asked {sum(asked)}/{len(asked)} of the must-ask clicks."]
    return "\n".join(lines)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser()
    p.add_argument("--n", type=int, default=5)
    p.add_argument("--case", action="append", default=[])
    p.add_argument("--tag", default="", help="results_element_pick_<tag>.* (keeps the full run's files)")
    a = p.parse_args()
    result = asyncio.run(run(a.n, a.case))
    name = "results_element_pick" + (f"_{a.tag}" if a.tag else "")
    (HERE / f"{name}.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    text = report(result)
    (HERE / f"{name}.md").write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
