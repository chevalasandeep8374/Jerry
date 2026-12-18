# Low-latency computer-use agent

You speak, it acts on your screen. The target is **under 1 second from the end of
your sentence to the first action**. To check the target, the repo includes a
traditional sequential agent and a benchmark that compares the two on the same
tasks.

## Architecture: 4 loops running at the same time

A traditional agent works in turns: screenshot → model → actions → screenshot → …
Each step waits for the one before it. This agent runs four independent asyncio
loops that share one `SharedState` (`agent/contracts.py`):

```
             ┌───────────┐  latest_frame (size-1 slot)  ┌───────────┐
 screen ───▶ │  observe  │ ───────────────────────────▶ │           │
             └───────────┘  state_changed (event)       │   infer   │  actions   ┌───────────┐
             ┌───────────┐  intent (size-1 slot)        │  (model,  │ ─(queue)─▶ │  execute  │ ──▶ mouse /
 voice  ───▶ │  listen   │ ───────────────────────────▶ │ streaming)│            │ (checks)  │     keyboard
             └───────────┘                              └───────────┘            └───────────┘
```

| Loop | File | Job |
|---|---|---|
| observe | `agent/core/observe.py` | captures the screen up to 30 FPS and forwards only frames that changed |
| listen | `agent/brain/listen.py` | turns speech into an `Intent` (text + version) |
| infer | `agent/brain/infer.py` | streams the newest frame and intent to the model; puts each `Command` in the queue as soon as it is parsed |
| execute | `agent/core/execute.py` | checks every command is still valid, then clicks or types |

`agent/main.py` starts all four with `asyncio.gather`. Commands use coordinates
**normalized to 0–1000**, so the model never needs to know the screen
resolution; the executor converts them to pixels.

Most of the time is saved because nothing waits for anything else. The
screen is already captured when the user stops talking. Commands start running
while the model is still streaming its answer. A new screen or a new
instruction takes effect immediately, without waiting for a turn to end.

## The four hard problems

### 1. Back pressure: the screen changes faster than the model can think
- observe captures up to 30 FPS, but a capture is cheap: a raw grab plus a
  64×36 grayscale thumbnail made straight from the pixels (≈6 ms).
- The thumbnail is compared with the **last frame that was sent**. If ≤1% of it
  changed (`CHANGE_THRESHOLD`), the capture is thrown away. It is never
  JPEG-encoded, sent or queued. On a still screen, 1 of 130 captures went forward.
- A changed frame goes into `state.latest_frame`, a **size-1 slot**. `put()`
  overwrites the old frame. Old frames are dropped, never queued, so the model
  always works on the newest screen and there is no backlog to work through.

### 2. Stale UI: the screen changed between "model looked" and "we click"
Before each command the executor (`execute.py`) runs three checks:
- **old intent**: `cmd.intent_version` is older than the current intent → drop.
- **too old**: the command was created more than 1500 ms ago → drop.
- **UI changed** (clicks only): grab the ~60×60 px around the target right now
  and compare it with the same square in the frame the model saw (observe keeps
  the last 30 sent frames by id). If more than 25% of the pixels changed, the
  button moved or something covered it → drop.

Each drop is logged as `command_dropped_stale` with a `reason`. The check and
the click run in one worker-thread call, so nothing can slip in between them.
In the `moving_button` benchmark task the button jumps 300 ms after the
instruction, while the model is still thinking. The baseline has no check, so
it clicks where the button used to be. The concurrent agent drops that click
and acts on the newer frame instead. The benchmark counts both outcomes.

### 3. Mid-sentence change: "click Delete… no, Cancel"
Every `Intent` has a `version`. When the user changes their mind:
1. listen bumps the version and calls `state.cancel_all()`, which increases
   `state.generation` and empties the action queue. infer sees the new
   generation and stops streaming the answer for the old intent;
2. the executor drops any remaining command whose `intent_version` is older.
   This is the last line of defense, for a command that was already parsed.

The `change_mind` benchmark task tests this. The baseline only reads the new
instruction at its next turn, so it can click Delete first. The benchmark
counts that as a *wrong action*.

### 4. Cost control
- **No change, no call**: frames only go forward when the screen changed,
  so a still screen costs nothing.
- **Small images**: frames are downscaled to at most 768 px on the long side and
  JPEG quality 60, about 20–40 KB instead of ~6 MB of raw 1920×1080 pixels.
- **Latest only**: the size-1 slot means we never pay to send a backlog of old frames.
- **Measured**: the benchmark counts `model_request_sent` per task for both agents.

## Why local screen capture and not WebRTC

WebRTC moves live video between two machines over a network. The parts that
make it good at that are a video encoder, a jitter buffer and connection setup
(ICE/SDP). Each of them adds latency, and the lossy video codec changes pixels.
This agent runs **on the same machine as the screen**, so there is no network
between them. `mss` reads the pixels directly in about 30 ms, with no
encode/decode step, and gives exact pixels. The UI-change check needs exact
pixels: codec artifacts would look like UI changes. The only network hop left
is the call to the model, and it gets a small JPEG only when the screen changed.
WebRTC would make sense if the agent controlled a remote desktop.

## Baseline (for comparison)

`baseline/sequential_agent.py` is the traditional design:
`loop { full screenshot → ModelClient.decide_once() (wait for the full answer) → execute all commands }`.
It has no streaming, change detection or stale checks. It uses the same
capture and click code and logs the same events. Both agents take the
instruction as typed text in the benchmark, so they get exactly the same input.

## How to run

```bash
pip install -r requirements.txt
# .env: GEMINI_API_KEY=..., LIVE_MODEL=..., BASELINE_MODEL=..., DRY_RUN=1

# 1. Safe first run: fake model, nothing is clicked
DRY_RUN=1 python -m agent.main --mock --text "click the Save button"

# 2. Real model, voice
python -m agent.main

# 3. Real model, typed instruction (the benchmark uses this)
python -m agent.main --text "click the Save button" --exit-on-done

# 4. Baseline
python -m baseline.sequential_agent --text "click the Save button"

# 5. Benchmark (opens bench/test_page.html; keep the browser in front, maximised)
python -m bench.run_bench              # N=5 runs per task per agent
python -m bench.run_bench --mock       # pipeline check, no API calls (forces DRY_RUN=1)
```

On Windows PowerShell, set the variable first: `$env:DRY_RUN="1"; python -m agent.main --mock --text "..."`.

Useful options: `--change-to "..." --change-after 0.4` (change the instruction
halfway), `--timeout 20`, `--run NAME` (log file name).

### Safety
- `DRY_RUN=1`: every action is logged, the mouse and keyboard are never touched.
- **Esc** (pressed anywhere) stops all loops immediately (pynput kill switch).
- `pyautogui.FAILSAFE` stays on: moving the mouse into a screen corner stops the agent.

## Logs

Every run writes `bench/logs/<run>.jsonl`, one JSON event per line, with
`t = time.perf_counter()`:
`speech_end, frame_captured, model_request_sent, model_first_token,
command_parsed, command_executed, command_dropped_stale, intent_changed, cancelled`
(+ `agent_started`, `agent_stopped`, `observe_stats`).
A latency is the difference of two `t` values, for example
`command_executed.t − speech_end.t` = time to first action.

## Benchmark

`bench/tasks.yaml` has 8 tasks on a local test page (`bench/test_page.html`):
click a named button, type into a field, tick a checkbox, double-click a file,
search + Enter, click a button that **moves 300 ms after the instruction**,
**change the instruction halfway**, and scroll down then click.

The page reports what really happened (clicks, typing) to the benchmark server.
A task only counts as successful when the page saw the right action.
Metrics, each over N runs:
- **time to first action**: instruction given → first action executed (p50 / p95)
- **end-to-end time**: instruction given → the page saw the task completed (p50 / p95)
- **model calls** per run, **stale drops**, **wrong actions** (e.g. clicked Delete)

## Results

<!-- RESULTS:START -->
Not run with the real model yet. `python -m bench.run_bench` fills in this
section, `bench/results.md` (full table) and `bench/latency.png`.
<!-- RESULTS:END -->

## Project layout

```
agent/contracts.py      shared types: Frame, Intent, Command, LatestSlot, SharedState, Metrics
agent/main.py           starts the 4 loops, Esc kill switch, --mock / --text
agent/core/observe.py   screen capture + change detection (back pressure)
agent/core/execute.py   stale checks + pyautogui actions
agent/brain/            model client, streaming inference, speech (listen)
baseline/               sequential agent (+ temp_mock.py, a stand-in model used before brain existed)
bench/                  tasks, test page, runner, results
```
