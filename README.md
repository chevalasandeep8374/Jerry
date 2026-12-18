# Low-latency computer-use agent

You speak, it acts on your screen. The target is **under 1 second from the end of
your sentence to the first action**. To check the target, the repo includes a
traditional sequential agent that uses **the same model**, and a benchmark that
compares the two on the same tasks with real clicks.

## Requirements checklist

Every requirement and suggestion from the challenge post. **TBD** = filled in
from the final benchmark run (after the latest `agent/brain` changes).

| Requirement / suggestion | How we solve it | Where | Measured evidence |
|---|---|---|---|
| Sees the screen | Local `mss` capture of the primary monitor at up to 30 FPS (≈26 measured), downscaled JPEG to the model; or the browser shares it over WebRTC (`--remote`) | [observe.py](agent/core/observe.py), [agent/remote/](agent/remote/) | Local capture sees a change in 48 / 82 ms (p50 / p95). Captures per run: **TBD** |
| Listens to voice | Streaming speech-to-text (`gemini-transcribe-live-1`) with voice activity detection; partial and final transcripts become versioned `Intent`s | [listen.py](agent/brain/listen.py) | Voice benchmark success: **TBD** / 10 |
| Under 1 s from end of speech to first action | 4 concurrent loops, session already open, frame prefilled, commands executed while the model streams | [main.py](agent/main.py), [infer.py](agent/brain/infer.py), [execute.py](agent/core/execute.py) | Headline, end of audio → first action p50 / p95: **TBD**. Typed instruction → first action p50 / p95: **TBD** |
| Benchmark against a traditional agent | Sequential baseline (screenshot → whole answer → execute → repeat). 7 tasks × N=5, real clicks; the test page reports success | [sequential_agent.py](baseline/sequential_agent.py), [run_bench.py](bench/run_bench.py) | First action p50, concurrent vs baseline: **TBD**. Success: **TBD** / 35 vs **TBD** / 35 |
| Same underlying model | Both agents call the same `ModelClient.stream()`: same `LIVE_MODEL`, `thinking_budget=0`, low media resolution, temperature 0, prompt and tools. Only the architecture differs | [sequential_agent.py](baseline/sequential_agent.py), [model.py](agent/brain/model.py) | Model name logged in every `model_request_sent`, both agents |
| Screen at 30 FPS, model ~2 decisions/s (back pressure) | A 64×36 thumbnail is compared with the last frame *sent*; unchanged captures are dropped before encoding; size-1 `LatestSlot` (newest frame only, no queue) | [observe.py](agent/core/observe.py), [contracts.py](agent/contracts.py) | Frames sent / captured per run: **TBD** |
| UI changes while the model thinks / during a click | Just before each click: compare the ~60×60 px around the target with the frame the model saw. If it changed: **local re-target** (OpenCV, confident and unique match only), otherwise drop and replan | [execute.py](agent/core/execute.py) | `moving_button` / `moving_lookalike` success and wrong clicks: **TBD**. Re-target on vs off: **TBD**. Offline test: 5/5 cases ([test_retarget.py](bench/test_retarget.py)) |
| Instruction changes mid-sentence | Intent versions: infer cancels the old stream (`cancel_all`), and the executor drops commands for an older version | [infer.py](agent/brain/infer.py), [execute.py](agent/core/execute.py) | `change_mind` success and wrong clicks (Delete): **TBD** |
| Stay aware without burning credits | No change, no call; under 2% change, no call; cooldown; at most 6 calls per intent; partial transcripts debounced; small JPEGs | [observe.py](agent/core/observe.py), [infer.py](agent/brain/infer.py) | Model calls and tokens per task, both agents: **TBD** |
| WebRTC for streaming screen and audio | Optional `--remote` mode: `getDisplayMedia` plus the mic → aiortc, into the same pipeline. Local capture is the default on the same machine (faster, pixel-exact) | [agent/remote/](agent/remote/), [webrtc_latency.py](bench/webrtc_latency.py) | Measured cost of WebRTC: +80 / +252 ms on the screen, +79 / +89 ms on the voice (p50 / p95) |
| Persistent connections | One Live WebSocket opened at startup and reused, plus a warm standby for interrupts; the speech-to-text session also stays open | [model.py](agent/brain/model.py), [listen.py](agent/brain/listen.py) | Connecting costs 511 ms, paid once at startup. Swap on interrupt: **TBD** |
| Prompt caching | Short fixed system prompt and tools at the start of a session that stays open; explicit caching is in progress in the brain | [model.py](agent/brain/model.py) | Cached tokens per run: **TBD** |
| Fast model, minimal reasoning | `gemini-3.1-flash-live-preview`, `thinking_budget=0`, low media resolution, temperature 0 | [model.py](agent/brain/model.py) | Model time, request sent → first tool call, p50 / p95: **TBD** |
| Drop stale frames | Size-1 slot: `put()` overwrites. The WebRTC receiver skips straight to the newest decoded frame. Old commands are dropped (older intent, older than 1.5 s, UI changed) | [contracts.py](agent/contracts.py), [server.py](agent/remote/server.py), [execute.py](agent/core/execute.py) | Stale drops per task: **TBD** |
| Execute as soon as streamed | Each tool call becomes a `Command` at once, and the executor runs it while the model is still answering (the baseline waits for the whole turn) | [model.py](agent/brain/model.py), [infer.py](agent/brain/infer.py), [execute.py](agent/core/execute.py) | Command parsed → executed: **TBD** (concurrent) vs **TBD** (baseline) |
| GitHub repository | **TBD**: no remote is set up yet | — | — |
| Demo | **TBD**: video of the live agent on the test page | — | — |
| Findings | [Reading the results honestly](#reading-the-results-honestly): what is still over 1 s and why (model time vs our pipeline) | this README, [results.md](bench/results.md) | Updated after the final run |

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
template matching, within 400 px and inside the usable screen area (never
the taskbar). It follows the button only if the best match is confident
(score ≥ 0.9, `RETARGET_MIN_CONF`) and unique (it beats every other spot by
≥ 0.1, `RETARGET_MARGIN`). Then the click moves there and runs
(`command_retargeted`, with the confidence and the distance moved). A
lookalike button with the same colour and size but another label scores far
lower, and an identical twin makes the match not unique: in both cases the click is
dropped. This takes ~14 ms instead of a second model call (~1 s). Tested
offline in `bench/test_retarget.py` (moved / lookalike / twin / gone / too
far) and on the page in the `moving_lookalike` task.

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
| screen, display itself (tight 20×20 px poll) | 10 / 26 ms (0–36) |
| screen, **local** full-screen capture (like observe) | 48 / 82 ms (16–91) |
| screen, **WebRTC** | 129 / 297 ms (77–434) |
| → screen latency **added by WebRTC** | **80 / 252 ms** (5–366) |
| voice, **added by WebRTC** (encode, transport, jitter buffer, decode) | **79 / 89 ms** (71–93) |

Across three screen runs, the added p50 was 45–80 ms and the p95 78–252 ms.
The video encoder and the receive jitter buffer make WebRTC uneven, while local
capture stays steady. On a 1 s budget, WebRTC costs about 8% at p50 and up to a
quarter of it at p95, for both screen and voice.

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
python -m bench.run_bench --compare retarget   # RETARGET        on moving_button, moving_lookalike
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
Mode: **real model**, N=5 runs per task per agent, run on 2026-12-18 23:09. Both agents use the same model (gemini-3.1-flash-live-preview) with the same Live settings (thinking_budget=0, low media resolution, temperature 0).

Every timing is **p50 / p95 (min–max)** in ms.

| Task | Agent | Success | First action (ms) | Model's first command (ms) | Task time (ms) | Model calls / run | Stale drops | Wrong actions |
|---|---|---|---|---|---|---|---|---|
| click_save | baseline | 5/5 | 1,576 / 2,488 (1,453–2,507) | 1,018 / 1,964 (746–2,091) | 1,569 / 2,484 (1,445–2,504) | 1.0 | 0 | 0 |
| click_save | concurrent | 5/5 | 650 / 781 (600–787) | 594 / 719 (507–726) | 643 / 766 (596–771) | 1.0 | 0 | 0 |
| multi_step_form | baseline | 1/5 | 1,835 / 2,903 (1,458–2,996) | 1,198 / 2,165 (993–2,374) | 3,085 / 3,085 (3,085–3,085) | 1.0 | 0 | 0 |
| multi_step_form | concurrent | 2/5 | 803 / 1,519 (775–1,691) | 727 / 1,439 (700–1,613) | 1,036 / 1,039 (1,034–1,039) | 1.0 | 0 | 0 |
| moving_button | baseline | 0/5 | 1,538 / 1,825 (1,225–1,863) | 964 / 1,106 (812–1,111) | - | 1.0 | 0 | 5 |
| moving_button | concurrent | 5/5 | 1,792 / 2,244 (1,361–2,356) | 728 / 895 (662–932) | 1,784 / 2,233 (1,354–2,342) | 2.0 | 5 | 0 |
| change_mind | baseline | 0/5 | 1,097 / 1,539 (829–1,619) | 306 / 827 (222–929) | - | 1.0 | 0 | 5 |
| change_mind | concurrent | 5/5 | 753 / 830 (618–834) | 695 / 770 (562–773) | 1,149 / 1,218 (1,007–1,225) | 2.0 | 0 | 0 |
| open_report | baseline | 3/5 | 1,769 / 2,079 (1,594–2,150) | 1,096 / 1,199 (866–1,210) | 1,762 / 1,786 (1,594–1,788) | 1.0 | 0 | 0 |
| open_report | concurrent | 5/5 | 689 / 917 (521–970) | 614 / 852 (472–908) | 674 / 905 (509–958) | 1.0 | 0 | 0 |
| scroll_bottom | baseline | 0/5 | 2,081 / 2,272 (1,788–2,302) | 1,343 / 1,441 (1,048–1,451) | - | 1.0 | 0 | 0 |
| scroll_bottom | concurrent | 0/5 | 736 / 1,539 (574–1,727) | 719 / 1,505 (551–1,690) | - | 1.0 | 0 | 0 |
| **all tasks** | baseline | 9/30 | 1,671 / 2,521 (829–2,996) | 1,047 / 1,838 (222–2,374) | 1,762 / 2,852 (1,445–3,085) | 1.0 | 0 | 10 |
| **all tasks** | concurrent | 22/30 | 781 / 1,795 (521–2,356) | 697 / 1,307 (472–1,690) | 1,020 / 1,797 (509–2,342) | 1.3 | 5 | 0 |

Time to first action (p50, all tasks): **781 ms** concurrent vs **1,671 ms** baseline (2.1x faster).

**Where the time to first action goes** (all tasks, p50 / p95 (min–max), ms)

| Agent | Instruction → request sent | Model: request sent → first command | Command parsed → executed |
|---|---|---|---|
| baseline | 163 / 228 (131–423) | 924 / 1,767 (541–2,206) | 679 / 979 (413–1,486) |
| concurrent | 2 / 7 (1–10) | 695 / 1,305 (471–1,686) | 62 / 90 (17–103) |

**Cost and back pressure** (mean per run)

| Task | Agent | Model calls | Tokens in | Tokens out | Cached tokens | Frames sent / captured |
|---|---|---|---|---|---|---|
| click_save | baseline | 1.0 | - | - | - | - / - |
| click_save | concurrent | 1.0 | - | - | - | - / - |
| multi_step_form | baseline | 1.0 | - | - | - | - / - |
| multi_step_form | concurrent | 1.0 | - | - | - | - / - |
| moving_button | baseline | 1.0 | - | - | - | - / - |
| moving_button | concurrent | 2.0 | - | - | - | - / - |
| change_mind | baseline | 1.0 | - | - | - | - / - |
| change_mind | concurrent | 2.0 | - | - | - | - / - |
| open_report | baseline | 1.0 | - | - | - | - / - |
| open_report | concurrent | 1.0 | - | - | - | - / - |
| scroll_bottom | baseline | 1.0 | - | - | - | - / - |
| scroll_bottom | concurrent | 1.0 | - | - | - | - / - |
| **all tasks** | baseline | 1.0 | - | - | - | - / - |
| **all tasks** | concurrent | 1.3 | - | - | - | - / - |

Tokens: `-` = the model client did not log `model_usage` in these runs.

Concurrent agent over 1 s to first action (p95): `multi_step_form` (first action p50 803 ms, p95 1,519 ms), `moving_button` (first action p50 1,792 ms, p95 2,244 ms), `scroll_bottom` (first action p50 736 ms, p95 1,539 ms).

**Frame prefill** (`--compare prefill`: real model, tasks click_save, open_report, N=5 each, on and off alternated)

| FRAME_PREFILL | Success | First action (ms) | Task time (ms) | Model: request sent → first command (ms) | Model calls / run | Re-targeted | Stale drops | Wrong actions |
|---|---|---|---|---|---|---|---|---|
| 1 (on) | 9/10 | 736 / 1,505 (605–1,976) | 713 / 1,560 (601–1,967) | 658 / 1,409 (540–1,916) | 1.0 | 0 | 0 | 0 |
| 0 (off) | 7/10 | 916 / 1,275 (641–1,349) | 903 / 1,216 (633–1,342) | 842 / 1,145 (586–1,184) | 1.0 | 0 | 0 | 0 |

**Voice** (real speech-to-text; Windows TTS saying "Click the green Save button." fed in real time instead of a microphone, real clicks)

Headline: **end of the audio → first action**, what the user feels (it includes end-of-speech detection). Secondary: `speech_end` → first action.

| Speculative start | Runs | Success | **End of audio → first action (ms)** | speech_end → first action (ms) | VAD lag: audio_end − true end (ms) | Model calls / run | Tokens in / out per run |
|---|---|---|---|---|---|---|---|
| ON | 5 | 5/5 | **1,380 / 1,954 (1,256–2,060)** | 635 / 1,241 (571–1,341) | - | 3.0 | - / - |
| OFF | 5 | 5/5 | **1,453 / 2,151 (1,186–2,265)** | 731 / 932 (516–979) | - | 1.0 | - / - |

**WebRTC input (`--remote`) vs local capture** (`webrtc_latency.py`, ms, p50 / p95 (min–max))

| Path | Local | WebRTC | Added by WebRTC |
|---|---|---|---|
| screen | 48 / 82 (16–91) | 129 / 297 (77–434) | 80 / 252 (5–366) |
| voice | 0 (no transport step) | - | 79 / 89 (71–93) |

Details: [bench/results.md](bench/results.md)

![latency](bench/latency.png)
<!-- RESULTS:END -->

### Reading the results honestly

**What the architecture buys.** Same model, same settings, same 30 task
runs per agent. First action p50 is **781 ms vs 1,671 ms** (2.1x). The
concurrent agent finished 22/30 tasks, the baseline 9/30, and the baseline
made 10 wrong clicks (Discard ×5, Delete ×5) against 0 for the concurrent
agent. Two of those wins are not about speed: `moving_button` and `change_mind`
are won by the stale check and the interrupt. The baseline's first action in
those two tasks *is* the wrong click, so its time there is not a fair speed
number.

**Where the time goes.** Our own pipeline costs very little; almost all of
the remaining time is the model server:

| Concurrent agent, p50 (p95) | ms |
|---|---|
| instruction → request sent (frame already captured and prefilled) | 2 (7) |
| model: request sent → first tool call arrives | 695 (1,305) |
| command parsed → checks + click done | 62 (90) |

The baseline spends 163 ms taking and encoding the screenshot *after* the
instruction, 924 ms in the model (no prefill), then waits 679 ms more for the
model to finish the turn before it clicks anything.

**Still over 1 s, and why**
- `moving_button`: p50 1,792 ms. This is by design. The first click is dropped
  (the button moved 300 ms after the instruction), the plan is cancelled and the
  model is asked again on the new screen: **two model round trips** (2 calls
  per run). In run 1 the model took 728 + 965 ms of the 1,792 ms; our pipeline
  (drop, cancel, replan, click) took about 100 ms. The second call is slower
  because the swap to the standby session loses the prefilled frame. Getting
  the right button in 1.8 s beats the baseline's wrong click in 1.5 s.
- `multi_step_form`: p50 803 ms, but p95 1,519 ms. In one run the server took
  1,613 ms to send the first tool call (the other four took 700–741 ms).
  That is server variance, not the pipeline. Success is low for both agents
  (2/5 vs 1/5) for a different reason: model aiming. The same Name field was
  aimed at y = 262 to 352 (out of 1000) across runs, and both agents trust the
  model's `done` without looking at the screen again.
- `scroll_bottom`: p95 1,539 ms (one slow server answer: 1,690 ms), and
  **0/5 for both agents**. The model plans `scroll` + `click` + `done` in one
  turn on the screenshot taken *before* the scroll, despite the prompt rule
  "after scroll() stop and wait". It guesses the button is at the bottom edge
  of the screen, which is the Windows taskbar. The stale check can't catch it,
  because the click comes ~50 ms after the scroll, before the screen visibly
  changes.
- `click_save` once took 1,976 ms in the separate prefill run (model: 1,916 ms).
  Again the server.

So every case over 1 s is either one slow model answer (p95 tail, the server)
or a deliberate second model call after a stale drop. Our pipeline adds about
65 ms at p50 and about 100 ms at p95.

**Frame prefill** saves about 180 ms of model time at p50 (658 vs 842 ms).
The p95 is worse with prefill only because of the single 1,976 ms server
outlier. Prefill also changed the **aim**. With image and text sent together,
the model missed the `open_report` file in 3 of 5 runs (y = 402, 693, 401 out
of 1000). With the frame prefilled it hit y ≈ 600 in 4 of 5 (one miss at
y = 401). With N=5 this is a signal, not proof.
The baseline sends image and text together too, and failed `open_report` the
same way. So part of that success gap comes from how the frame is sent (prefill),
not from streaming execution.

**Voice.** From `speech_end` to the click: 635 ms (speculative ON) vs 731 ms
(OFF) at p50. But from the real end of the audio, it is about 1.4 s in both
cases: end-of-speech detection plus final transcription costs about 0.7 s
(670–807 ms, one outlier at 1,534 ms) before `speech_end` is even logged. That is now the biggest single delay a
user feels. Speculative start does not help yet. It fires on a partial
transcript ("Click the green"), the transcript grows, the call is cancelled,
and the swap to the standby session loses the prefilled frame. Result: 3
model calls per command and no real speed-up.

**Safety incident during the run.** In the first `scroll_bottom` attempt the
baseline's guessed click (500, 978) landed on the taskbar and brought another
window to the front. The focus guard killed the agent and stopped the
benchmark, as designed. Since then **both** agents refuse any click outside the
Windows work area (`command_blocked`): 4 concurrent and 1 baseline clicks were
blocked in the final `scroll_bottom` runs.

**What would fix the rest** (not done here; measured above):
1. After a `scroll`, drop the rest of that plan and replan on a fresh frame
   (enforce it in code, don't rely on the prompt) → fixes `scroll_bottom`.
2. Speculative start: start only when the partial transcript has been stable
   for ~200 ms, and prefill the latest frame on the standby session right after
   a swap → fewer wasted calls, keeps the prefill gain.
3. Look before `done`: one more frame check after the last action would catch
   the aiming misses in `multi_step_form`, at the cost of one extra model call.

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
