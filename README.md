# Low-latency computer-use agent

You speak, it acts on your screen. The target is **under 1 second from the end of
your sentence to the first action**. To check the target, the repo includes a
traditional sequential agent that uses **the same model**, and a benchmark that
compares the two on the same tasks with real clicks.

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
| listen | `agent/brain/listen.py` | streams the microphone to Gemini live speech-to-text; every partial and final transcript becomes an `Intent` (text + version) |
| infer | `agent/brain/infer.py` | sends the newest frame + intent to the model over a persistent Live session; puts each `Command` in the queue the moment it streams in |
| execute | `agent/core/execute.py` | checks every command is still valid, then clicks or types |

`agent/main.py` builds the model client, then starts all four with
`asyncio.gather`. Commands use coordinates **normalized to 0–1000**, so the
model never needs to know the screen resolution; the executor converts them
to pixels.

Time is saved because nothing waits for anything else. The screen is already
captured when the user stops talking. The model session is already open.
Commands start running while the model is still streaming its answer. A new
screen or a new instruction takes effect immediately.

### The model side (`agent/brain/`)
- **Persistent Gemini Live session** (`model.py`). One WebSocket session is
  opened at startup and reused for every turn. Opening a new one costs about
  0.5 s (measured: 511 ms). Each turn sends the JPEG frame and the instruction
  together, so the coordinates always refer to that exact frame. If the session
  drops, it reconnects on the next turn.
- **Streaming tool calls**. The 6 actions (`click`, `double_click`,
  `type_text`, `press_key`, `scroll`, `done`) are function tools. Each tool
  call is turned into a `Command` and yielded at once, so the executor can
  click while the rest of the answer is still arriving.
- **Low-overhead settings**: a short fixed system prompt, minimal thinking,
  low media resolution, temperature 0.
- **Speech-to-text** (`listen.py`). 16 kHz mono audio in 100 ms chunks goes to a
  streaming transcription model (`gemini-transcribe-live-1`). Voice activity
  detection is tuned for a fast end of speech (300 ms of silence). Partial
  transcripts come out as `final=False` intents, the finished sentence as
  `final=True`, and `speech_end` is logged when the voice stops.
- **Speculative start** (`infer.py`, `SPECULATIVE_START=1`). When a partial
  transcript already looks like a complete instruction, the model is asked
  *before* the user has finished. Its commands are held back, not executed.
  If the final transcript is the same sentence, they are released at once, with
  no extra model call. If it differs, they are thrown away.
- **Interrupts** (`infer.py`). If the intent changes while the model is still
  answering, infer cancels that stream, calls `state.cancel_all()` and asks
  again with the new intent.

## The four hard problems

### 1. Back pressure: the screen changes faster than the model can think
- observe captures up to 30 FPS (≈26 FPS measured; one grab costs ~34 ms on
  the test laptop), but each capture is cheap: a raw grab plus a 64×36
  grayscale thumbnail made straight from the pixels (≈6 ms).
- The thumbnail is compared with the **last frame that was sent**. If ≤1% of it
  changed (`CHANGE_THRESHOLD`, default 0.01), the capture is thrown away. It is
  never JPEG-encoded, sent or queued. On a still screen, 1 of 130 captures went
  forward. For scale: the moving button jumping across the test page measures
  1.04%.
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
After a UI-changed drop the rest of that plan is cancelled too
(`state.cancel_all()`): the `done` that followed the click was planned for a
screen that no longer exists. observe is also asked to send a fresh frame.

In testing this check caught a real case: the model typed before clicking the
text field, so a space scrolled the page, and the following "click Save" would
have hit the wrong place. It was dropped (97% of the region had changed).

### 3. Mid-sentence change: "click Delete… no, Cancel"
Every `Intent` has a `version`. When the user changes their mind:
1. listen publishes the new transcript with a higher version;
2. infer sees it, cancels the model stream for the old intent and calls
   `state.cancel_all()`. That raises `state.generation` (late answers for the
   old intent are ignored) and empties the action queue. Then it asks the model
   again;
3. the executor drops any remaining command whose `intent_version` is older.
   This is the last line of defense, for a command that was already parsed.

The baseline only reads the new instruction at its next turn, so it can click
Delete first. The benchmark counts that as a *wrong action*.

### 4. Cost control
- **No change, no call**: frames only go forward when the screen changed, and
  infer skips a call when the same intent sees a tiny change (<2%), when the
  model already said `done`, when it is within a 0.25 s cooldown, or after 6
  calls for one intent.
- **Partial transcripts are debounced** (150 ms), so a burst of partial words is one call.
- **Small images**: frames are downscaled to at most 768 px on the long side and
  JPEG quality 60, about 20–40 KB instead of ~6 MB of raw 1920×1080 pixels.
- **Latest only**: the size-1 slot means we never pay to send a backlog of old frames.
- **Measured**: the benchmark counts model calls per task for both agents.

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

## Baseline (for comparison): same model, traditional loop

`baseline/sequential_agent.py`:
`loop { full screenshot → ask the model and wait for the COMPLETE answer → execute all commands → repeat }`.

- **Same model, same call**: both agents use `LIVE_MODEL`
  (`gemini-3.1-flash-live-preview`) through the same `ModelClient.stream()`,
  with the same system prompt, tools and pre-connected session. The Live model
  answers as a stream, so the baseline **collects the whole turn** (until the
  model finishes the turn) before executing anything. Only the architecture
  differs.
- Why not a plain request/response call? `decide_once()` with the Live model
  name is accepted by the API, but the API bills it as
  `gemini-3.1-flash-lite` (its free-tier quota error names that model), so it
  is probably not the same model. It is still available as `--decide-once`,
  but the benchmark doesn't use it.
- No streaming execution, change detection, stale checks or interrupts. It uses
  the same capture and click code and logs the same events. Both agents get
  the instruction as typed text in the benchmark, so the input is identical.

## How to run

```bash
pip install -r requirements.txt
# .env: GEMINI_API_KEY=..., LIVE_MODEL=gemini-3.1-flash-live-preview, DRY_RUN=1

# 1. Safe first run: fake model, nothing is clicked
DRY_RUN=1 python -m agent.main --mock --text "click the Save button"

# 2. Real model, voice
python -m agent.main

# 3. Real model, typed instruction (the benchmark uses this)
python -m agent.main --text "click the Save button" --exit-on-done

# 4. Baseline
python -m baseline.sequential_agent --text "click the Save button"

# 5. Benchmark (focuses bench/test_page.html in the browser; don't touch the PC while it runs)
python -m bench.run_bench              # N=5 runs per task per agent, real clicks if DRY_RUN=0
python -m bench.run_bench --mock       # pipeline check, no API calls (forces DRY_RUN=1)
python -m bench.voice_bench            # voice latency, speculative start ON vs OFF
python -m bench.run_bench --report-only   # rebuild results.md / chart / README from saved results
```

On Windows PowerShell, set the variable first: `$env:DRY_RUN="1"; python -m agent.main --mock --text "..."`.

Useful options: `--change-to "..." --change-after 0.4` (change the instruction
halfway), `--timeout 20`, `--run NAME` (log file name). Environment:
`SPECULATIVE_START=0/1`, `CHANGE_THRESHOLD`, `STALE_THRESHOLD`, `MAX_COMMAND_AGE_MS`.

### Safety
- `DRY_RUN=1`: every action is logged, the mouse and keyboard are never touched.
- **Esc** (pressed anywhere) stops all loops immediately (pynput kill switch).
- `pyautogui.FAILSAFE` stays on: moving the mouse into a screen corner stops the agent.
- The benchmark only clicks for real while the test page is the focused
  window. If it loses focus for 0.3 s, the agent process is killed and the
  benchmark stops.

## Logs

Every run writes `bench/logs/<run>.jsonl`, one JSON event per line, with
`t = time.perf_counter()`:
`speech_end, frame_captured, model_request_sent, model_first_token,
command_parsed, command_executed, command_dropped_stale, intent_changed, cancelled`
(+ `agent_started`, `agent_stopped`, `observe_stats`, `infer_call`,
`speculative_confirmed`, `model_turn_complete`, `audio_end`).
A latency is the difference of two `t` values, for example
`command_executed.t − speech_end.t` = time to first action.

## Benchmark

`bench/tasks.yaml` has 6 tasks on a local test page (`bench/test_page.html`):

| Task | What it tests |
|---|---|
| `click_save` | one simple click |
| `multi_step_form` | 4 actions: click the Name field, type, tick a checkbox, click Save |
| `moving_button` | stale UI: the button jumps 300 ms after the instruction and a red *Discard* button appears in its old place |
| `change_mind` | "Click Delete" then, 0.4 s later, "No wait, click Cancel" |
| `open_report` | double-click a file |
| `scroll_bottom` | scroll down, then click a button that was off-screen |

The page reports what really happened (clicks, typing) to the benchmark
server, and shows a visible "✓ Clicked: …" so the model can see that an action
worked. A task only counts as successful when the page saw the right action.
Metrics, over N=5 runs per task per agent:
- **time to first action**: the (final) instruction → first action executed (p50 / p95)
- **model's first command**: the (final) instruction → first command parsed from the model
- **task time**: the first instruction → the page saw the task completed (p50 / p95)
- **model calls** per run, **stale drops**, **wrong actions** (e.g. clicked Delete or Discard)

The **voice** benchmark (`bench/voice_bench.py`) plays a Windows
text-to-speech recording of "Click the green Save button." into the agent in
real time, instead of the microphone. Everything after the microphone is
real: transcription, end-of-speech detection, speculative start, model and
click. It reports `speech_end → first action` and also *end of the audio →
first action*, which adds the end-of-speech detection delay the user feels.

## Results

<!-- RESULTS:START -->
Not run with the real model yet. `python -m bench.run_bench` fills in this
section, `bench/results.md` (full table) and `bench/latency.png`.
<!-- RESULTS:END -->

## Project layout

```
agent/contracts.py      shared types: Frame, Intent, Command, LatestSlot, SharedState, Metrics
agent/main.py           builds the model client, starts the 4 loops, Esc kill switch, --mock / --text
agent/core/observe.py   screen capture + change detection (back pressure)
agent/core/execute.py   stale checks + pyautogui actions
agent/brain/model.py    Gemini Live client (streaming) + decide_once (request/response)
agent/brain/infer.py    inference loop: interrupts, speculative start, cost gates
agent/brain/listen.py   microphone -> streaming speech-to-text -> Intent
agent/brain/mock_model.py   fake model for tests without the API
baseline/               sequential agent (+ temp_mock.py, only used if agent/brain is missing)
bench/                  tasks, test page, runners (run_bench, voice_bench), results
```
