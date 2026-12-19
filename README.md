# Low-latency computer-use agent

You speak, it acts on your screen. The target is **under 1 second from the end of
your sentence to the first action**. To check the target, the repo includes a
traditional sequential agent that uses **the same model**, and a benchmark that
compares the two on the same tasks with real clicks.

## Requirements checklist

Every requirement and suggestion from the challenge post, with numbers from the
final run (2026-12-19, real model, real clicks, after the latest `agent/brain`
merge). Timings are p50 / p95 in ms. **Not met** marks what is still missing.

| Requirement / suggestion | How we solve it | Where | Measured evidence |
|---|---|---|---|
| Sees the screen | Local `mss` capture of the primary monitor at up to 30 FPS (≈26 measured), downscaled JPEG to the model; or the browser shares it over WebRTC (`--remote`) | [observe.py](agent/core/observe.py), [agent/remote/](agent/remote/) | Local capture sees a change in 47 / 74 ms. 140 captures per run on average (concurrent agent) |
| Listens to voice | Streaming speech-to-text (`gemini-transcribe-live-1`) with voice activity detection; partial and final transcripts become versioned `Intent`s | [listen.py](agent/brain/listen.py) | Voice benchmark: 20/20 runs heard and clicked correctly (10 speculative ON, 10 OFF) |
| Under 1 s from end of speech to first action | 4 concurrent loops, session already open, frame prefilled, commands executed while the model streams | [main.py](agent/main.py), [infer.py](agent/brain/infer.py), [execute.py](agent/core/execute.py) | **Not met for voice.** End of audio → first action: 1,022 / 1,100 (speculative ON), 1,061 / 1,432 (OFF). About 435 ms of that passes before the final transcript arrives ([why](#reading-the-results-honestly)). Typed instruction → first action: 704 / 1,721 over all tasks; 680 / 704 on `click_save` |
| Benchmark against a traditional agent | Sequential baseline (screenshot → whole answer → execute → repeat). 7 tasks × N=5, real clicks; the test page reports success | [sequential_agent.py](baseline/sequential_agent.py), [run_bench.py](bench/run_bench.py) | First action p50: 704 vs 1,459 ms (2.1x faster). Success: 31/35 vs 11/35. Wrong clicks: 0 vs 15 |
| Same underlying model | Both agents call the same `ModelClient.stream()`: same `LIVE_MODEL`, `thinking_budget=0`, low media resolution, temperature 0, prompt and tools. Only the architecture differs | [sequential_agent.py](baseline/sequential_agent.py), [model.py](agent/brain/model.py) | Model name logged in every `model_request_sent`, both agents |
| Screen at 30 FPS, model ~2 decisions/s (back pressure) | A 64×36 thumbnail is compared with the last frame *sent*; unchanged captures are dropped before encoding; size-1 `LatestSlot` (newest frame only, no queue) | [observe.py](agent/core/observe.py), [contracts.py](agent/contracts.py) | Frames sent / captured per run: 4 / 140 (the other 97% are dropped before encoding) |
| UI changes while the model thinks / during a click | Just before each click: compare the ~60×60 px around the target with the frame the model saw. If it changed: **local re-target** (OpenCV, confident and unique match only), otherwise drop and replan | [execute.py](agent/core/execute.py) | `moving_button` 5/5 and `moving_lookalike` 5/5 with 0 wrong clicks (baseline: 0/5 each, 10 wrong clicks). **Re-target never fired in those runs**: the limit was 400 screen px and the button jumps 412 on this 125% display, so the click was dropped and replanned (3 calls, 1.3 s). The limit is now 400 logical px (500 screen px here): 12/12 re-targeted in DRY_RUN at 275 and 412 px (confidence 0.91–1.00, lookalike ≤ 0.72). Real clicks with the new limit: not run yet. Offline test: 7/7 cases ([test_retarget.py](bench/test_retarget.py)) |
| Instruction changes mid-sentence | Intent versions: infer cancels the old stream (`cancel_all`), and the executor drops commands for an older version | [infer.py](agent/brain/infer.py), [execute.py](agent/core/execute.py) | `change_mind` 5/5, 0 wrong clicks (baseline 0/5, clicked Delete 5×). Corrected instruction → click 631 / 696 |
| Stay aware without burning credits | No change, no call; under 2% change, no call; cooldown; at most 6 calls per intent; partial transcripts debounced; small JPEGs | [observe.py](agent/core/observe.py), [infer.py](agent/brain/infer.py) | Per run: concurrent 2.8 calls, 1,886 tokens in / 9 out; baseline 1.0 call, 792 / 4. Concurrent costs ~2.4x tokens: the check before `done` (+1 call) and replans after stale drops |
| WebRTC for streaming screen and audio | Optional `--remote` mode: `getDisplayMedia` plus the mic → aiortc, into the same pipeline. Local capture is the default on the same machine (faster, pixel-exact) | [agent/remote/](agent/remote/), [webrtc_latency.py](bench/webrtc_latency.py) | Measured cost of WebRTC: +80 / +145 ms on the screen, +78 / +106 ms on the voice. Whole agent on `click_save`: 526 / 642 remote vs 518 / 625 local (the frame is prefilled before the instruction, so the transport is hidden) |
| Persistent connections | One Live WebSocket opened at startup and reused, plus a warm standby for interrupts; the speech-to-text session also stays open | [model.py](agent/brain/model.py), [listen.py](agent/brain/listen.py) | Connecting is paid once at startup. Swap on interrupt: 0 ms (the corrected request leaves in the same ms as the cancel) |
| Prompt caching | Short fixed system prompt and tools at the start of a session that stays open; explicit caching is in progress in the brain | [model.py](agent/brain/model.py) | **Not met**: `cached_tokens` = 0 in every run, both agents (Live API reports no cache hits) |
| Fast model, minimal reasoning | `gemini-3.1-flash-live-preview`, `thinking_budget=0`, low media resolution, temperature 0 | [model.py](agent/brain/model.py) | Model time, request sent → first tool call: 544 / 698 (concurrent, prefilled frame) vs 821 / 1,621 (baseline) |
| Drop stale frames | Size-1 slot: `put()` overwrites. The WebRTC receiver skips straight to the newest decoded frame. Old commands are dropped (older intent, older than 1.5 s, UI changed) | [contracts.py](agent/contracts.py), [server.py](agent/remote/server.py), [execute.py](agent/core/execute.py) | 10 stale drops, all in the moving-button tasks (1 per run); 0 wrong clicks |
| Execute as soon as streamed | Each tool call becomes a `Command` at once, and the executor runs it while the model is still answering (the baseline waits for the whole turn) | [model.py](agent/brain/model.py), [infer.py](agent/brain/infer.py), [execute.py](agent/core/execute.py) | Command parsed → executed: 59 / 81 (concurrent) vs 492 / 706 (baseline waits for the end of the turn) |
| GitHub repository | **Not done**: no remote is set up yet | — | — |
| Demo | **Not done**: script ready ([60-second demo](#60-second-demo)), video not recorded | — | — |
| Findings | [Reading the results honestly](#reading-the-results-honestly): what is still over 1 s and why (model time vs our pipeline) | this README, [results.md](bench/results.md) | Final run, 2026-12-19 |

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
  0.5 s (measured: 511 ms), so a second **standby session** is kept warm: when
  a turn is interrupted, the client swaps to it instead of reconnecting. If a
  session drops, it reconnects on the next turn.
- **Frame prefill** (`FRAME_PREFILL=1`, default). While nobody is talking, every
  changed frame is sent to the open session ahead of time, as an unfinished
  user turn. When the instruction arrives, only the text is sent. The
  screenshot upload and image processing are already done. If the screen
  changed since the prefill, the client uses a clean session and sends frame +
  text together, so the coordinates always refer to the frame the model saw.
- **Streaming tool calls**. The 6 actions (`click`, `double_click`,
  `type_text`, `press_key`, `scroll`, `done`) are function tools. Each tool
  call is turned into a `Command` and yielded at once, so the executor can
  click while the rest of the answer is still arriving.
- **Low-overhead settings**: a short fixed system prompt, `thinking_budget=0`
  (no thinking at all), low media resolution, temperature 0.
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
- **Replan after a stale drop** (`infer.py`). When the executor drops a click
  because the UI changed and cancels the plan, infer notices the new
  `state.generation` and asks the model again on the fresh frame, even if the
  old plan had already said `done`.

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

**Local re-target before dropping** (`RETARGET=1`, default). When a click is
about to be dropped as UI-changed, the executor first looks for the target
itself, with no model call. It takes the ~60×60 px patch around the target
from the frame the model saw and searches the screen now for it with OpenCV
template matching, within 400 **logical** px (`RETARGET_MAX_PX`; screen px =
logical px × display scale, so 500 screen px at 125%) and inside the usable
screen area (never the taskbar). It follows the button only if the best match is confident
(score ≥ 0.9, `RETARGET_MIN_CONF`) and unique (it beats every other spot by
≥ 0.1, `RETARGET_MARGIN`). Then the click moves there and runs
(`command_retargeted`, with the confidence, the display scale, the limit and the distance moved). A
lookalike button with the same colour and size but another label scores far
lower, and an identical twin makes the match not unique: in both cases the click is
dropped. At 125% scaling the search takes 63 / 73 ms (p50 / p95, 40 calls,
including the screen grab) instead of a second model call. Tested
offline in `bench/test_retarget.py` (moved / lookalike / twin / gone / too
far / 412 px at 125% and at 100%) and on the page in the `moving_lookalike` task.

Each drop is logged as `command_dropped_stale` with a `reason`. The check and
the click run in one worker-thread call, so nothing can slip in between them.
After a UI-changed drop the rest of that plan is cancelled too
(`state.cancel_all()`): the `done` that followed the click was planned for a
screen that no longer exists. observe is also asked to send a fresh frame, and
infer replans on it.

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

## Local capture (default) or WebRTC (`--remote`)

The agent has two ways to get the screen and the voice. After that, the pipeline is
the same: change detection, the size-1 slot, the stale check and re-targeting.

- **Local (default)**: `mss` reads the screen pixels directly and `sounddevice`
  reads the microphone. There is no encoder and no network, and the pixels are
  exact (the UI-change check needs exact pixels).
- **WebRTC (`--remote`, `agent/remote/`)**: a browser page shares the screen
  (`getDisplayMedia`) and the mic (`getUserMedia`) and streams them to the agent
  with `aiortc`. Each decoded video frame becomes an mss-like shot for
  `observe.py` (it keeps only the newest frame and skips any backlog). The audio
  is resampled to 16 kHz mono and handed to the unchanged `listen.py` through a
  stand-in `sounddevice`.

```bash
python -m agent.main --remote          # then open http://127.0.0.1:8770/, Start, share the ENTIRE screen
python -m bench.webrtc_latency         # screen: WebRTC vs local capture
python -m bench.webrtc_latency --audio # voice: WebRTC transport delay
```

**What WebRTC costs, measured** (`bench/webrtc_latency.py`, same laptop, Edge,
1920×1080 at ~30 FPS, nothing skipped). The screen test uses a square that
flips black/white at known times. We note when each path first sees the flip.
The voice test uses a tone generated in the page and timed until we have
decoded it.

| Path | Flip / tone → seen, p50 / p95 (min–max) |
|---|---|
| screen, display itself (tight 20×20 px poll) | 8 / 24 ms (2–36) |
| screen, **local** full-screen capture (like observe) | 47 / 74 ms (14–87) |
| screen, **WebRTC** | 129 / 169 ms (98–205) |
| → screen latency **added by WebRTC** | **80 / 145 ms** (26–173) |
| voice, **added by WebRTC** (encode, transport, jitter buffer, decode) | **78 / 106 ms** (72–149), 27 of 30 tones detected |

Final run: 60 flips, 30 tones. Across four screen runs the added p50 was
45–80 ms and the p95 78–252 ms. The video encoder and the receive jitter buffer
make WebRTC uneven, while local capture stays steady. On a 1 s budget, WebRTC
costs about 8% at p50 and up to a quarter at p95, for both screen and voice.

**Whole agent, end to end** (`bench/remote_compare.py`, DRY_RUN, `click_save`,
5 runs per mode, alternated): instruction → first action is 526 / 642 ms over
WebRTC vs 518 / 625 ms local. It's the same because the newest frame is
prefilled before the instruction. The extra ~80 ms only shows when the screen
changes right before a decision. (Edge needs ~7 s to start sharing, so the
script waits 15 s before the instruction. A first attempt with a 7 s warmup
gave the instruction before the stream was up and measured the connection
setup instead.)

**When to use which**
- **Same machine** (this project's case: the agent clicks with pyautogui on this
  screen): **local**. It is faster, steadier, and pixel-exact for the stale check.
- **Remote machine or a browser-only client** (a cloud agent that drives a
  user's desktop, or a thin client that can only run a web page): **WebRTC**. It
  is built for live media over networks (congestion control, NAT traversal,
  echo handling), and one connection carries both screen and voice. Actions would
  then have to go back to the remote machine, for example over a WebRTC data
  channel. That part is not built here: in `--remote` mode the clicks still
  happen on this machine.

## Baseline (for comparison): same model, traditional loop

`baseline/sequential_agent.py`:
`loop { full screenshot → ask the model and wait for the COMPLETE answer → execute all commands → repeat }`.

- **Same model, same settings, same call**: both agents use `LIVE_MODEL`
  (`gemini-3.1-flash-live-preview`) through the same `ModelClient.stream()`.
  That means the same Live config (`thinking_budget=0`, low media resolution,
  temperature 0), the same system prompt and tools, and a session that is
  already connected. The Live model answers as a stream, so the baseline
  **collects the whole turn** (until the model finishes the turn) before
  executing anything. Only the architecture differs.
- What the baseline does *not* get, because it is part of the concurrent
  architecture: frame prefill (it has no screen loop: it takes the screenshot
  when the instruction arrives), streaming execution, stale checks and
  interrupts.
- Why not a plain request/response call? The Live model can't answer one:
  `generateContent` is rejected for it, and `decide_once()` now raises an error
  instead of silently switching to another model. `--decide-once` still exists
  for models that support it, but the benchmark doesn't use it.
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
`SPECULATIVE_START=0/1`, `FRAME_PREFILL=0/1`, `CHANGE_THRESHOLD`, `STALE_THRESHOLD`,
`MAX_COMMAND_AGE_MS`.

### Safety
- `DRY_RUN=1`: every action is logged, the mouse and keyboard are never touched.
- **Esc** (pressed anywhere) stops all loops immediately (pynput kill switch).
- `pyautogui.FAILSAFE` stays on: moving the mouse into a screen corner stops the agent.
- The benchmark only clicks for real while the test page is the focused
  window. If it loses focus for 0.3 s, the agent process is killed and the
  benchmark stops.
- Clicks outside the Windows work area (on the taskbar) are never performed,
  in both agents (`command_blocked`). A guessed click there opens another app.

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

`bench/tasks.yaml` has 7 tasks on a local test page (`bench/test_page.html`):

| Task | What it tests |
|---|---|
| `click_save` | one simple click |
| `multi_step_form` | 4 actions: click the Name field, type, tick a checkbox, click Save |
| `moving_button` | stale UI: the button jumps 300 ms after the instruction and a red *Discard* button appears in its old place |
| `moving_lookalike` | same, plus an orange *Remove* button of the same size appears near the new spot: the re-target must not pick it |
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
- **cost and back pressure** per run, for both agents: model calls, tokens in / out /
  cached (from the client's `model_usage` events), and frames **sent to the model vs
  captured** (the concurrent agent captures ~26 FPS and sends only changed frames; the
  baseline sends every screenshot it takes)

**On/off comparisons** of one setting at a time (on and off alternated, same session):

```bash
python -m bench.run_bench --compare prefill    # FRAME_PREFILL   on click_save, open_report
python -m bench.run_bench --compare retarget   # RETARGET        on moving_near, lookalike_near, moving_button
python -m bench.run_bench --compare verify     # VERIFY_DONE     on multi_step_form, scroll_bottom, click_save
```

The **voice** benchmark (`bench/voice_bench.py`) plays a Windows
text-to-speech recording of "Click the green Save button." into the agent in
real time, instead of the microphone. Everything after the microphone is
real: transcription, end-of-speech detection, speculative start, model and
click. Its **headline number is end of the audio → first action**, which is what
the user feels. The true end of the audio is known from the recording
(`audio_end_ref`). `speech_end → first action` is the secondary number, and
*VAD lag* (`audio_end` from listen.py minus the true end) shows how late
end-of-speech detection notices.

## Results

<!-- RESULTS:START -->
Mode: **real model**, N=5 runs per task per agent, run on 2026-12-19 00:52. Both agents use the same model (gemini-3.1-flash-live-preview) with the same Live settings (thinking_budget=0, low media resolution, temperature 0).

Every timing is **p50 / p95 (min–max)** in ms.

| Task | Agent | Success | First action (ms) | Model's first command (ms) | Task time (ms) | Model calls / run | Stale drops | Wrong actions |
|---|---|---|---|---|---|---|---|---|
| click_save | baseline | 5/5 | 1,507 / 2,011 (1,309–2,119) | 924 / 1,372 (731–1,472) | 1,500 / 2,005 (1,303–2,112) | 1.0 | 0 | 0 |
| click_save | concurrent | 5/5 | 680 / 704 (542–704) | 598 / 651 (474–655) | 669 / 692 (522–693) | 2.0 | 0 | 0 |
| multi_step_form | baseline | 2/5 | 1,459 / 1,770 (1,369–1,791) | 969 / 1,329 (962–1,377) | 1,518 / 1,552 (1,481–1,556) | 1.0 | 0 | 0 |
| multi_step_form | concurrent | 4/5 | 743 / 796 (693–808) | 671 / 735 (625–748) | 921 / 943 (858–945) | 2.0 | 0 | 0 |
| moving_button | baseline | 0/5 | 1,912 / 2,202 (1,160–2,217) | 1,469 / 1,698 (739–1,712) | - | 1.0 | 0 | 5 |
| moving_button | concurrent | 5/5 | 1,279 / 1,583 (1,169–1,628) | 514 / 565 (488–569) | 1,274 / 1,576 (1,150–1,621) | 3.0 | 5 | 0 |
| moving_lookalike | baseline | 0/5 | 1,566 / 1,984 (1,243–2,084) | 989 / 1,553 (742–1,664) | - | 1.0 | 0 | 5 |
| moving_lookalike | concurrent | 5/5 | 1,372 / 2,610 (1,181–2,778) | 508 / 663 (453–681) | 1,363 / 2,603 (1,173–2,771) | 3.0 | 5 | 0 |
| change_mind | baseline | 0/5 | 931 / 1,062 (606–1,089) | 437 / 515 (208–523) | - | 1.0 | 0 | 5 |
| change_mind | concurrent | 5/5 | 631 / 696 (578–701) | 566 / 642 (494–647) | 1,041 / 1,093 (970–1,099) | 3.0 | 0 | 0 |
| open_report | baseline | 4/5 | 2,099 / 2,690 (1,280–2,800) | 1,498 / 2,034 (721–2,128) | 2,167 / 2,708 (1,419–2,791) | 1.0 | 0 | 0 |
| open_report | concurrent | 5/5 | 614 / 765 (545–802) | 544 / 687 (489–722) | 606 / 756 (536–794) | 2.0 | 0 | 0 |
| scroll_bottom | baseline | 0/5 | 1,431 / 2,229 (1,313–2,364) | 921 / 1,655 (772–1,764) | - | 1.0 | 0 | 0 |
| scroll_bottom | concurrent | 2/5 | 543 / 720 (532–720) | 523 / 693 (516–693) | 5,813 / 6,734 (4,790–6,837) | 4.6 | 0 | 0 |
| **all tasks** | baseline | 11/35 | 1,459 / 2,282 (606–2,800) | 962 / 1,728 (208–2,128) | 1,556 / 2,516 (1,303–2,791) | 1.0 | 0 | 15 |
| **all tasks** | concurrent | 31/35 | 704 / 1,721 (532–2,778) | 551 / 702 (453–748) | 1,002 / 3,780 (522–6,837) | 2.8 | 10 | 0 |

Time to first action (p50, all tasks): **704 ms** concurrent vs **1,459 ms** baseline (2.1x faster).

**Where the time to first action goes** (all tasks, p50 / p95 (min–max), ms)

| Agent | Instruction → request sent | Model: request sent → first command | Command parsed → executed |
|---|---|---|---|
| baseline | 140 / 172 (107–186) | 821 / 1,621 (574–2,008) | 492 / 706 (397–722) |
| concurrent | 4 / 6 (1–16) | 544 / 698 (449–744) | 59 / 81 (13–84) |

**Cost and back pressure** (mean per run; *per successful task* = total spent, failed runs included, divided by successes)

| Task | Agent | Model calls | Tokens in | Tokens out | Cached tokens | Frames sent / captured |
|---|---|---|---|---|---|---|
| click_save | baseline | 1.0 | 786 | 4 | 0 | 1 / 1 |
| click_save | concurrent | 2.0 | 1,783 | 8 | 0 | 2 / 118 |
| multi_step_form | baseline | 1.0 | 807 | 4 | 0 | 1 / 1 |
| multi_step_form | concurrent | 2.0 | 1,939 | 8 | 0 | 6 / 127 |
| moving_button | baseline | 1.0 | 786 | 4 | 0 | 1 / 1 |
| moving_button | concurrent | 3.0 | 1,784 | 8 | 0 | 4 / 130 |
| moving_lookalike | baseline | 1.0 | 786 | 4 | 0 | 1 / 1 |
| moving_lookalike | concurrent | 3.0 | 1,990 | 11 | 0 | 4 / 143 |
| change_mind | baseline | 1.0 | 786 | 4 | 0 | 1 / 1 |
| change_mind | concurrent | 3.0 | 1,793 | 8 | 0 | 2 / 138 |
| open_report | baseline | 1.0 | 792 | 4 | 0 | 1 / 1 |
| open_report | concurrent | 2.0 | 1,806 | 8 | 0 | 2 / 123 |
| scroll_bottom | baseline | 1.0 | 798 | 4 | 0 | 1 / 1 |
| scroll_bottom | concurrent | 4.6 | 2,105 | 11 | 0 | 7 / 205 |
| **all tasks** | baseline | 1.0 | 792 | 4 | 0 | 1 / 1 |
| **all tasks** | concurrent | 2.8 | 1,886 | 9 | 0 | 4 / 140 |
| **per successful task** | baseline (11/35) | 3.2 | 2,519 | 13 | 0 | 3 / 3 |
| **per successful task** | concurrent (31/35) | 3.2 | 2,129 | 10 | 0 | 4 / 159 |

Concurrent agent over 1 s to first action (p95): `moving_button` (first action p50 1,279 ms, p95 1,583 ms), `moving_lookalike` (first action p50 1,372 ms, p95 2,610 ms).

**Frame prefill** (`--compare prefill`: real model, tasks click_save, open_report, N=5 each, on and off alternated, run 2026-12-18 23:15)

| FRAME_PREFILL | Success | First action (ms) | Task time (ms) | Model: request sent → first command (ms) | Model calls / run | Re-targeted | Stale drops | Wrong actions |
|---|---|---|---|---|---|---|---|---|
| 1 (on) | 9/10 | 736 / 1,505 (605–1,976) | 713 / 1,560 (601–1,967) | 658 / 1,409 (540–1,916) | 1.0 | 0 | 0 | 0 |
| 0 (off) | 7/10 | 916 / 1,275 (641–1,349) | 903 / 1,216 (633–1,342) | 842 / 1,145 (586–1,184) | 1.0 | 0 | 0 | 0 |

**Local re-target of a stale click** (`--compare retarget`: real model, tasks moving_button, moving_lookalike, N=3 each, on and off alternated, run 2026-12-19 01:04)

| RETARGET | Success | First action (ms) | Task time (ms) | Model: request sent → first command (ms) | Model calls / run | Re-targeted | Stale drops | Wrong actions |
|---|---|---|---|---|---|---|---|---|
| 1 (on) | 6/6 | 1,275 / 1,394 (1,202–1,409) | 1,262 / 1,382 (1,187–1,397) | 543 / 577 (446–582) | 3.0 | 0 | 6 | 0 |
| 0 (off) | 6/6 | 1,322 / 1,858 (1,092–2,003) | 1,308 / 1,850 (1,084–1,992) | 532 / 602 (465–609) | 3.0 | 0 | 6 | 0 |

**Look at the screen before done** (`--compare verify`: real model, tasks click_save, multi_step_form, scroll_bottom, N=3 each, on and off alternated, run 2026-12-19 01:08)

| VERIFY_DONE | Success | First action (ms) | Task time (ms) | Model: request sent → first command (ms) | Model calls / run | Re-targeted | Stale drops | Wrong actions |
|---|---|---|---|---|---|---|---|---|
| 1 (on) | 7/8 | 662 / 781 (538–784) | 947 / 8,044 (528–8,434) | 638 / 705 (475–708) | 2.9 | 1 | 1 | 0 |
| 0 (off) | 3/7 | 729 / 790 (603–792) | 655 / 714 (589–720) | 658 / 695 (529–699) | 1.4 | 0 | 0 | 0 |

**Voice** (real speech-to-text; Windows TTS saying "Click the green Save button." fed in real time instead of a microphone, real clicks)

Headline: **end of the audio → first action**, what the user feels (it includes end-of-speech detection). Secondary: `speech_end` → first action.

| Speculative start | Runs | Success | **End of audio → first action (ms)** | speech_end → first action (ms) | VAD lag: audio_end − true end (ms) | Model calls / run | Tokens in / out per run |
|---|---|---|---|---|---|---|---|
| ON | 10 | 10/10 | **1,022 / 1,100 (938–1,112)** | 584 / 666 (487–700) | 105 / 111 (104–112) | 2.2 | 1,778 / 8 |
| OFF | 10 | 10/10 | **1,061 / 1,432 (861–1,524)** | 712 / 945 (534–988) | 108 / 118 (104–118) | 2.0 | 1,778 / 8 |

**WebRTC input (`--remote`) vs local capture** (`webrtc_latency.py`, ms, p50 / p95 (min–max))

| Path | Local | WebRTC | Added by WebRTC |
|---|---|---|---|
| screen | 47 / 74 (14–87) | 129 / 169 (98–205) | 80 / 145 (26–173) |
| voice | 0 (no transport step) | - | 78 / 106 (72–149) |

Whole agent, instruction → first action on `click_save` (`remote_compare.py`, DRY_RUN, N=5 each, alternated):

| Input | First action (ms) | Model: request sent → first command (ms) | Frames sent / captured per run |
|---|---|---|---|
| local capture | 518 / 625 (488–635) | 464 / 600 (452–616) | 1 / 379 |
| WebRTC (`--remote`) | 526 / 642 (510–644) | 487 / 605 (472–612) | 1 / 274 |

Details: [bench/results.md](bench/results.md)

![latency](bench/latency.png)
<!-- RESULTS:END -->

### Reading the results honestly

**What the architecture buys.** Same model, same settings, 35 task runs per
agent, real clicks. First action p50 is **704 ms vs 1,459 ms** (2.1x). The
concurrent agent finished 31/35 tasks, the baseline 11/35, and the baseline made
15 wrong clicks (Discard ×5, Discard/Remove ×5, Delete ×5) against 0. In
`moving_button`, `moving_lookalike` and `change_mind` the baseline's first action
*is* the wrong click, so its time there is not a fair speed number.

**Where the time goes.** Our pipeline costs very little; the rest is the model
server:

| p50 (p95), ms | Concurrent | Baseline |
|---|---|---|
| instruction → request sent | 4 (6): frame already captured and prefilled | 140 (172): screenshot + encode after the instruction |
| model: request sent → first tool call | 544 (698) | 821 (1,621) |
| command parsed → action done | 59 (81) | 492 (706): waits for the end of the turn |

**Not met: voice under 1 s.** End of audio → first action is **1,022 ms p50,
1,100 ms p95** with speculative start (1,061 / 1,432 without). That is 20 ms
over at p50 and 100 ms over at p95. Where it goes (p50, speculative ON):

| Step | ms |
|---|---|
| true end of audio → `audio_end` (webrtcvad needs ~100 ms of silence) | 105 |
| `audio_end` → `speech_end` (waiting for the final transcript) | ~330 |
| `speech_end` → first click (almost all model time) | 584 |

So ~435 ms passes before the agent even treats the sentence as final. Speculative
start helps after that point (584 vs 712 ms from `speech_end`, and a much shorter
tail: p95 1,100 vs 1,432) for +0.2 model calls per command. The fix is in the
brain: release the speculative command at the local `audio_end` when the partial
transcript has stopped changing, instead of waiting ~330 ms for the final
transcript (see the change list for `agent/brain`).

**Still over 1 s with typed instructions, and why**
- `moving_button` / `moving_lookalike`: p50 1,279 / 1,372 ms. The button jumps
  300 ms after the instruction. The first click (model ~500 ms) is dropped as
  stale, the plan is cancelled and a second model call aims at the new place.
  That's two model round trips by design. Local re-target was meant to save the
  second call, but **it never fired in these runs**. That was a bug in the
  limit: it was 400 *screen* px, and on this 125% display the 330 CSS px jump
  is 412 screen px. **Fixed after the run**: the limit is now 400 *logical* px
  (500 screen px here). In DRY_RUN it fired in 12/12 runs, at 275 and at 412 px:
  confidence 0.91–1.00, on the moved button every time, and the orange lookalike
  scored ≤ 0.72, so it was never picked. **Not measured yet:** real clicks with
  the new limit (the comparison table above shows 0 re-targets for both settings
  because it ran with the old limit).
- `scroll_bottom`: concurrent 2/5 (task time 4.8–6.8 s, 3 scrolls + click,
  4–6 calls), baseline 0/5 (one screenshot can't plan a scroll *and* the click
  after it). In the 3 failed runs the model aimed the button at y = 950–979
  (of 1000), the taskbar strip. The guard blocked the click, but the `done` from
  the same plan still ran, so the agent quit. **Fixed after the run** (a blocked
  click now cancels the plan and asks the model again, tested offline), not
  re-benchmarked.
- The all-task p95 of 1,721 ms is these two cases. No task with a static
  screen went over 1 s at p95 (`click_save` 704, `multi_step_form` 796,
  `open_report` 765, `change_mind` 696 from the corrected instruction).

**Comparisons** (N=3 each unless noted; with N=3, p95 ≈ the slowest run)
- *VERIFY_DONE* (one more look before `done`): success 7/8 on vs 3/7 off, at
  +1.5 model calls per run. First action is unchanged (the check comes after).
  It is why `multi_step_form` went from 2/5 to 4/5. This run stopped after 15 of
  18 runs: the test page lost focus (VS Code came to the front) and the focus
  guard stopped the agent before it could click anywhere else.
- *FRAME_PREFILL*: run before the latest brain merge (N=5, 23:15): model time
  658 vs 842 ms p50, success 9/10 vs 7/10. Not rerun after the merge: the
  hands-off window was over.
- *Re-target*: see above.
- *WebRTC vs local*: WebRTC adds 80 / 145 ms to the screen and 78 / 106 ms to
  the voice (27 of 30 test tones detected). End to end on `click_save` it is the
  same (526 vs 518 ms p50), because the frame is already prefilled when the
  instruction arrives; the extra ~80 ms only matters when the screen changes
  right before a decision.

**Cost.** The concurrent agent uses ~2.4x the tokens of the baseline (1,886 vs
792 input tokens per run, 2.8 vs 1.0 calls): the check before `done` and the
replans after stale drops. But it solves more tasks, so **per successful task**
it is slightly cheaper: 3.2 calls and 2,129 input tokens vs 3.2 calls and 2,519
(total spent, failed runs included, divided by successes: 31 and 11). Back pressure works: 4 frames sent out of 140
captured per run. **Prompt caching is not working**: `cached_tokens` is 0 in
every model turn of both agents.

**Safety during the runs.** The taskbar guard blocked 4 clicks (3 concurrent,
1 baseline), all model guesses at the bottom edge in `scroll_bottom`. The first
`scroll_bottom` run found a bug in the guard itself (it crashed the agent);
it was fixed and the whole task was rerun. The focus guard stopped one
comparison run when another window came to the front. No click landed outside
the test page.

**What would fix the rest**
1. Voice: act at the local end of speech when the partial transcript is stable
   (−~300 ms) → under 1 s.
2. Re-target: run the real-click `--compare retarget` with the new
   logical-pixel limit.
3. Prompt caching: find out why the Live API reports no cached tokens.
4. Tell the model when a click was blocked ("that point is the taskbar") so the
   replan doesn't aim at the same place.

## 60-second demo

Real clicks: set `DRY_RUN=0`, put the test page in front, use a quiet room (the
agent acts on any speech it hears), then don't touch the mouse (Esc stops everything).

| Time | Show | Command / what to say |
|---|---|---|
| 0–8 s | The requirements table at the top of this README | "Every requirement, how it's solved, and the measured number, including what is not met yet." |
| 8–25 s | Voice → click on the test page. `audio_end` → `command_executed` in the log is ~1.0 s | `python -m agent.main` and say "Click the green Save button." |
| 25–40 s | Change of mind: Delete is never clicked, Cancel is | `python -m bench.run_bench --runs 1 --agents concurrent --tasks change_mind` |
| 40–52 s | The button jumps; the click follows it (`command_retargeted` in the log, ~275 px) | `python -m bench.run_bench --runs 1 --agents concurrent --tasks moving_near` |
| 52–60 s | The results table: 704 vs 1,459 ms, 31/35 vs 11/35, 0 vs 15 wrong clicks | [bench/results.md](bench/results.md) |

Be honest on camera: voice is about 1.0 s (p50 1,022 ms), just over the target,
and the reason is the ~435 ms spent waiting for the final transcript.

## Project layout

```
agent/contracts.py      shared types: Frame, Intent, Command, LatestSlot, SharedState, Metrics
agent/main.py           builds the model client, starts the 4 loops, Esc kill switch, --mock / --text / --remote
agent/core/observe.py   screen capture + change detection (back pressure); mss or WebRTC frames
agent/core/execute.py   stale checks, local re-target (OpenCV), taskbar guard, pyautogui actions
agent/remote/           optional WebRTC input: page.html (screen + mic) and server.py (aiortc)
agent/brain/model.py    Gemini Live client (streaming) + decide_once (request/response)
agent/brain/infer.py    inference loop: interrupts, speculative start, cost gates
agent/brain/listen.py   microphone -> streaming speech-to-text -> Intent
agent/brain/mock_model.py   fake model for tests without the API
baseline/               sequential agent (+ temp_mock.py, only used if agent/brain is missing)
bench/                  tasks, test page, runners (run_bench, voice_bench, webrtc_latency),
                        test_retarget.py, results
```
