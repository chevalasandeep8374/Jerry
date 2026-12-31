# Jerry: a low-latency computer-use agent

You speak, Jerry acts on your screen. The target is **under 1 second from the end of
your sentence to the first action**. To check the target, the repo includes a
traditional sequential agent that uses **the same model**, and a benchmark that
compares the two on the same tasks with real clicks.

| Document | What it covers |
|---|---|
| [ARCHITECTURE.md](ARCHITECTURE.md) | how Jerry is built and why: the four loops, the model side, voice, safety, trade-offs |
| [BENCHMARKS.md](BENCHMARKS.md) | measured performance against a traditional agent on the same model, and the findings |
| [Setup](#setup) below | install and first run |

## Setup

**You need:** Windows 10 or 11, Python 3.12 (3.11 or newer), a
[Gemini API key](https://aistudio.google.com/apikey), and a microphone for voice.

```bash
git clone https://github.com/chevalasandeep8374/Jerry.git
cd Jerry
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

Create a file named `.env` in the project folder (it is in `.gitignore`; never commit it):

```
GEMINI_API_KEY=your_key_here
LIVE_MODEL=gemini-3.1-flash-live-preview
DRY_RUN=1
```

`DRY_RUN=1` means Jerry only logs what it would do and never touches the mouse or keyboard.
Set `DRY_RUN=0` when you want real clicks. **Esc** stops everything at any time.

```bash
python -m pytest                                          # offline tests: no API key used, nothing clicked
python -m agent.main --mock --text "click the Save button"   # fake model, checks the pipeline
python -m agent.main --text "click the Save button"          # real model, typed instruction
python -m agent.main                                      # real model, voice: just say "Open YouTube"
python -m jerry                                           # the desktop app with the overlay
```

The desktop app listens for **"Hey Jerry"** on your PC. For that, download
`vosk-model-small-en-in-0.4` and `vosk-model-small-en-us-0.15` from
[alphacephei.com/vosk/models](https://alphacephei.com/vosk/models) and unzip both into a folder
`models/` in the project. Without them, start it in talk mode (no wake word: sentences that
start like a command are obeyed): in PowerShell `$env:ACTIVATION="talk"; python -m jerry`. More commands and options: [How to run](#how-to-run).

## Requirements checklist

Every requirement and suggestion from the challenge post, with numbers from the
final benchmark (2026-12-31, real model, real clicks, final code; voice benchmark
and the on/off comparisons: 2026-12-20; WebRTC rows: 2026-12-19). Timings are p50 / p95 in ms. **Not met** marks what is still missing.
The earlier runs and all findings are in [BENCHMARKS.md](BENCHMARKS.md).

| Requirement / suggestion | How we solve it | Where | Measured evidence |
|---|---|---|---|
| Sees the screen | Local `mss` capture of the primary monitor at up to 30 FPS (≈22–26 measured), downscaled JPEG to the model; or the browser shares it over WebRTC (`--remote`) | [observe.py](agent/core/observe.py), [agent/remote/](agent/remote/) | Local capture sees a change in 47 / 74 ms. 191 captures per run on average (concurrent agent) |
| Listens to voice | Streaming speech-to-text (`gemini-transcribe-live-1`) with voice activity detection; partial and final transcripts become versioned `Intent`s. No wake word needed: only sentences that start like a command get through ([talk.py](agent/core/talk.py)); `ACTIVATION=wake` obeys only "Agent, ..." | [listen.py](agent/brain/listen.py) | Measured in wake-word mode: voice benchmark 20/20 clicked correctly; safety test 5/5 casual sentences ignored (0 model calls), 5/5 commands done ([safety_test.py](bench/safety_test.py)) |
| Under 1 s from end of speech to first action | 4 concurrent loops, session already open, frame prefilled, commands executed while the model streams | [main.py](agent/main.py), [infer.py](agent/brain/infer.py), [execute.py](agent/core/execute.py) | **Not met for voice.** End of audio → first action: 1,067 / 1,643 (speculative ON), 1,189 / 1,798 (OFF); 6 of 20 runs were under 1 s. About 320 ms is ours, the rest is the model ([why](#reading-the-results-honestly)). Typed instruction → first action: **856 / 1,234** over all tasks: **met** at p50, **not met** at p95 (26 of 35 runs under 1 s). Live voice session, real use (2026-12-22, 73 actions): **42 under 1 s**; direct commands 40 of 47 (p50 704 ms), commands that need the model 1 of 23 (p50 2,234 ms) |
| Benchmark against a traditional agent | Sequential baseline (screenshot → whole answer → execute → repeat). 7 tasks × N=5, real clicks; the test page reports success | [sequential_agent.py](baseline/sequential_agent.py), [run_bench.py](bench/run_bench.py) | First action p50: 856 vs 2,089 ms (2.4x faster). Success: 34/35 vs 15/35. Wrong clicks: 0 vs 15 |
| Same underlying model | Both agents call the same `ModelClient.stream()`: same `LIVE_MODEL`, `thinking_budget=0`, same media resolution, temperature 0, prompt and tools. Only the architecture differs | [sequential_agent.py](baseline/sequential_agent.py), [model.py](agent/brain/model.py) | The logs of both agents name the same model (`model_request_sent`, `model_usage`) |
| Screen at 30 FPS, model ~2 decisions/s (back pressure) | A 64×36 thumbnail is compared with the last frame *sent*; unchanged captures are dropped before encoding; size-1 `LatestSlot` (newest frame only, no queue) | [observe.py](agent/core/observe.py), [contracts.py](agent/contracts.py) | Frames sent / captured per run: 4 / 191 (the other 98% are dropped before encoding) |
| UI changes while the model thinks / during a click | Just before each click: compare the ~60×60 px around the target with the frame the model saw. If it changed: **local re-target** (OpenCV, confident and unique match only), otherwise drop and replan | [execute.py](agent/core/execute.py) | `moving_button` 5/5 and `moving_lookalike` 5/5, 0 wrong clicks (baseline 0/5 each, 10 wrong clicks). Re-target followed the 412 px jump in 10/10 of those runs. On vs off (N=9 each): first action p50 **905 vs 2,400 ms**, 2.3 vs 3.0 calls, both 9/9 correct; it followed 6 of 9 and safely refused 3. Offline test: 7/7 cases ([test_retarget.py](bench/test_retarget.py)) |
| Instruction changes mid-sentence | Intent versions: infer cancels the old stream (`cancel_all`), and the executor drops commands for an older version | [infer.py](agent/brain/infer.py), [execute.py](agent/core/execute.py) | `change_mind` 5/5, 0 wrong clicks (baseline 0/5, clicked Delete 5×). Corrected instruction → click 804 / 838 |
| Stay aware without burning credits | No change, no call; under 2% change, no call; cooldown; at most 8 calls per intent; partial transcripts debounced; small JPEGs | [observe.py](agent/core/observe.py), [infer.py](agent/brain/infer.py) | Per run: concurrent 2.5 calls, 3,399 tokens in / 13 out; baseline 1.0 calls, 1,219 / 4. Per *successful* task: 2.6 calls and 3,499 tokens vs 2.3 calls and 2,845 |
| WebRTC for streaming screen and audio | Optional `--remote` mode: `getDisplayMedia` plus the mic → aiortc, into the same pipeline. Local capture is the default on the same machine (faster, pixel-exact) | [agent/remote/](agent/remote/), [webrtc_latency.py](bench/webrtc_latency.py) | Measured cost of WebRTC: +80 / +145 ms on the screen, +78 / +106 ms on the voice. Whole agent on `click_save`: 526 / 642 remote vs 518 / 625 local (the frame is prefilled before the instruction, so the transport is hidden) |
| Persistent connections | One Live WebSocket opened at startup and reused, plus a warm standby for interrupts; the speech-to-text session also stays open | [model.py](agent/brain/model.py), [listen.py](agent/brain/listen.py) | Connecting is paid once at startup. Swap on interrupt: the corrected request leaves 13–18 ms after the cancel (5/5 runs, picture included) |
| Prompt caching | Not possible with this model: Google lists context caching as [not supported](https://ai.google.dev/gemini-api/docs/models/gemini-3.1-flash-live-preview) on it. Instead, the session stays open (prompt and tools are sent once) and is swapped for a fresh one between tasks, so history does not pile up | [model.py](agent/brain/model.py) | **Not met**: `cached_tokens` = 0 in every turn, both agents |
| Fast model, minimal reasoning | `gemini-3.1-flash-live-preview`, `thinking_budget=0`, medium media resolution, temperature 0 | [model.py](agent/brain/model.py) | Model time, request sent → first tool call: 731 / 1,102 (concurrent; the frame was sent ahead in 30 of 35 runs) vs 1,158 / 1,768 (baseline) |
| Drop stale frames | Size-1 slot: `put()` overwrites. The WebRTC receiver skips straight to the newest decoded frame. Old commands are dropped (older intent, older than 1.5 s, UI changed) | [contracts.py](agent/contracts.py), [server.py](agent/remote/server.py), [execute.py](agent/core/execute.py) | 0 drops in 35 runs: all 13 clicks whose target had moved were re-targeted instead; 0 wrong clicks |
| Execute as soon as streamed | Each tool call becomes a `Command` at once, and the executor runs it while the model is still answering (the baseline waits for the whole turn) | [model.py](agent/brain/model.py), [infer.py](agent/brain/infer.py), [execute.py](agent/core/execute.py) | Command parsed → executed: 76 / 143 (concurrent) vs 763 / 1,135 (baseline waits for the end of the turn) |
| Always-visible overlay (like Sky) | [Jerry](#jerry-the-desktop-app): a 420×56 px pill at the top of the screen with state, live words, mic level and the last action with its ms. `HWND_TOPMOST`, checked again every 0.5 s | [overlay.py](jerry/overlay.py), [app.py](jerry/app.py) | [test_overlay.py](jerry/test_overlay.py) 20/20 (it comes back on top after another always-on-top window covers it), [test_app.py](jerry/test_app.py) 21/21 |
| Overlay adds no latency (lag + A/B numbers) | Own thread; the loops only append to a small `deque` (0.5 µs per update) and never wait for the window | [feed.py](jerry/feed.py), [selftest.py](jerry/selftest.py) | Real clicks, on vs off: event-loop lag 0.57 / 3.10 vs 0.57 / 3.09 ms (target: p95 < 10). First action +42 ms with voice (95% interval −67 to +154) and +64 ms typed (−136 to +180): within noise, N=10 each |
| Overlay excluded from capture | `WDA_EXCLUDEFROMCAPTURE`; if Windows cannot do it, `observe.py` paints the area grey. The method used is logged (`overlay_started`) | [win.py](jerry/win.py), [observe.py](agent/core/observe.py) | 0.0% of the overlay's area differs from the window behind it in our captures; with the protection off the same test finds it (98%) |
| Overlay never steals focus | `WS_EX_NOACTIVATE` + `WS_EX_TOOLWINDOW`, and the foreground is locked while the window is created | [win.py](jerry/win.py), [execute.py](agent/core/execute.py) | Real clicks: 0 focus changes in 4,518 overlay updates and 6 button presses |
| GitHub repository | [github.com/chevalasandeep8374/Jerry](https://github.com/chevalasandeep8374/Jerry) | this repo | — |
| Demo | **Not done**: script ready ([60-second demo](#60-second-demo)), video not recorded | — | — |
| Findings | [Reading the results honestly](#reading-the-results-honestly): what is still over 1 s and why (model time vs our pipeline) | this README, [results.md](bench/results.md) | Final run, 2026-12-31 |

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

**Talk mode** (`agent/core/talk.py`, the default) lets you speak without a wake word.
The microphone hears everything, so each sentence is checked by a simple word list: it
only goes on if it *starts* like a command ("Open...", "Can you please close..."). "I told
him to click save" is ignored without a model call. "Stop" cancels, "Stop listening"
pauses, "Start listening" continues. In live tests the wake word itself was the
word most often misheard ("Isn't", "James").

**Direct commands** (`agent/core/direct.py`) are a small step between listen and
infer. "Open YouTube", "close this tab", "search cats on YouTube" and "scroll down"
need no picture: Windows knows exactly which apps and windows exist, so they are done
with no model call. This came from a live test: asked to open YouTube, the model
clicked the desktop icon it thought looked right and opened something else. Every
other sentence, and any name that is unknown or not unique, goes to the model as
before. No benchmark task uses this path, so the results below still measure the model.

Time is saved because nothing waits for anything else. The screen is already
captured when the user stops talking. The model session is already open.
Commands start running while the model is still streaming its answer. A new
screen or a new instruction takes effect immediately.

### From the pseudocode in the post to this code

| In the post | Here | What it does |
|---|---|---|
| `observe()` | [observe.py](agent/core/observe.py) `run()` | capture loop, up to 30 per second |
| `frame.changed()` | [observe.py](agent/core/observe.py) `changed_ratio()` | compares a 64×36 thumbnail with the last frame sent |
| `latest_frame.replace()` | [contracts.py](agent/contracts.py) `LatestSlot.put()` | size-1 slot: the new frame replaces the old one, there is no queue |
| `listen()` | [listen.py](agent/brain/listen.py) `run()` | microphone loop |
| `streaming_stt` | [listen.py](agent/brain/listen.py) `_send_audio_loop()`, `_receive_transcripts_loop()` | sends audio and receives words at the same time |
| `infer()` | [infer.py](agent/brain/infer.py) `run()` | one decision loop with interrupts |
| `state_changed()` | [contracts.py](agent/contracts.py) `SharedState.state_changed` | an `asyncio.Event`, set by a new frame or new words; infer sleeps until then |
| `model.stream()` | [model.py](agent/brain/model.py) `ModelClient.stream()` | frame + instruction in, commands out, over an open Live session |
| `complete_commands()` | [model.py](agent/brain/model.py) `_function_call_to_command()`, called inside `stream()` | each finished tool call becomes a `Command` at once, while the model goes on |
| `execute()` | [execute.py](agent/core/execute.py) `run()`, `handle()` | takes commands from the queue |
| `valid(cmd)` | [execute.py](agent/core/execute.py) `outside_work_area()`, `on_overlay()`; [infer.py](agent/brain/infer.py) `_command_block_reason()` | not on the taskbar, not on the overlay, typing only if asked |
| `stale(cmd)` | [execute.py](agent/core/execute.py) `drop_reason()`, then `retarget()` | older instruction, too old, or the screen around the target changed |
| `run(cmd)` | [execute.py](agent/core/execute.py) `perform()` | the real click, key press or scroll |
| `gather(...)` | [main.py](agent/main.py) `main()` | `asyncio.gather(*build_loops(...))`: all loops in one event loop |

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
  After a finished task the used session is swapped for the clean standby (0 ms)
  and the quiet screen is sent to it, so the next command is text only again; a
  newer quiet screen replaces that picture at most once a second, and never by
  waiting for a new connection. Offline test: `python -m bench.test_prefill`.
  Real model, nothing executed (2026-12-22, N=6 each): request → first command
  1,016 ms with the picture sent ahead vs 1,286 ms with it sent with the command.
- **Streaming tool calls**. The 6 actions (`click`, `double_click`,
  `type_text`, `press_key`, `scroll`, `done`) are function tools. Each tool
  call is turned into a `Command` and yielded at once, so the executor can
  click while the rest of the answer is still arriving.
- **Low-overhead settings**: a short fixed system prompt, `thinking_budget=0`
  (no thinking at all), medium media resolution, temperature 0.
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

## Jerry: the desktop app

`python -m jerry` starts the agent with a small overlay at the top of the screen, always
visible above other windows, and an icon in the system tray.

- **Shows**: the state (Idle, Listening, Thinking, Acting, Blocked, Paused), the microphone
  level, your words while you speak, and the last action with its time ("click green Save ·
  742 ms"). A red flash means a click was stopped (screen changed, you changed your mind, or a
  safety rule) or moved to where the button went. Hover to see the last 3 actions.
- **Buttons**: Pause / Resume (the microphone sends silence, no frames leave, the current task is
  cancelled) and Stop (the same as Esc; play starts the agent again).
- **Keys**: Ctrl+Alt+S show / hide, Ctrl+Alt+P pause, Ctrl+Alt+T let clicks pass through. If
  another program already uses one, Jerry takes Ctrl+Alt+Shift+… and the tray menu shows it.
- **Tray**: show / hide, pause, activation mode, dry run, logs, start with Windows (off by
  default: one shortcut in your Startup folder), quit.

```
 main thread                            agent thread (asyncio)
┌──────────────────────┐   Feed        ┌────────────────────────────────────┐
│ overlay (tkinter),   │ ◀─(deque of ─ │ observe · listen · infer · execute │
│ every 33 ms: take    │    100, drops │ every Metrics event is appended,   │
│ what is new, redraw  │    the oldest)│ nobody waits                       │
│ only what changed    │ ─────────────▶│                                    │
└──────────────────────┘ call_soon_    └────────────────────────────────────┘
                         threadsafe (pause, stop)
```

**Why tkinter and not PySide6:** it comes with Python (PySide6 adds more than 100 MB), one
canvas is enough for a pill, and both need the main thread anyway, so the agent runs in a
background thread. The window reads a queue; the four loops never call it.

**Timers.** asyncio on Windows (Python 3.12) reads a clock that moves every 15.6 ms. Jerry uses
the same event loop with the precise clock (`PreciseLoop` in [app.py](jerry/app.py)). A 10 ms timer is then late by 0.4 / 1.6 ms instead of 5.9 / 6.7 ms (p50 / p95, idle loop, 8 runs each).
`python -m agent.main` and the benchmark still use the normal one.

**Recording it:** Windows hides the overlay from *every* recorder, not only from our agent. For a
video, start `python -m jerry --recordable`: recorders see it, and the agent paints the area grey.

### Self-test: do the four loops really work together?

`python -m jerry --selftest` runs the real agent on `bench/test_page.html` with a synthetic
voice, in four blocks (overlay ON, OFF, OFF, ON): 10 spoken and 10 typed commands with and 10 + 10
without the overlay, plus commands during which the user simply goes on talking. It counts how
often each loop gets a turn, how late a 10 ms timer fires, checks captures and focus, and writes
`bench/selftest/report.md` and `timeline.png`.

Real clicks, 2026-12-21 ([report.md](bench/selftest/report.md), [timeline.png](bench/selftest/timeline.png)):

| Check | Overlay ON | Overlay OFF |
|---|---|---|
| Typed instruction → first action, p50 / p95 (N=10) | 680 / 886 ms | 616 / 928 ms |
| User stops speaking → first action, p50 / p95 (N=10) | 946 / 1,090 ms: **p95 not under 1 s** | 904 / 1,231 ms |
| User goes on talking right after the command → first action | 837 and **2,162 ms** | 699 and 697 ms |
| The right button was clicked | 22 of 22 | 22 of 22 |
| Event-loop lag, p50 / p95 (target: p95 < 10) | 0.57 / 3.10 ms | 0.57 / 3.09 ms |
| New audio, a new capture and a still streaming model, all within 60 ms of the click | 22 of 22 clicks | - |
| Back pressure | 29.4 captures per second; 24 of 4,536 sent | - |

![All four loops during one command](bench/selftest/timeline.png)

**This voice is synthetic and clean.** With a real voice in a real room, commands that need the model took 1,459 ms
(typical), and direct commands 677 ms: see [latency_report.md](bench/latency_report.md).

**Where the time goes (voice, overlay ON, medians):** 177 ms to notice the end of speech, about 50 ms to
send the request, about 680 ms for the model, about 35 ms to check and click.

**The slow one (2,162 ms, the one in the chart):** speech-to-text delivered the last words about 0.4 s later
than usual. Then "button." arrived, and infer took "Click the gray cancel button." for a changed
instruction, so it cancelled an answer that was already on its way. **Not solved yet.**

**What earlier runs found:**
- *Missed clicks.* On 2026-12-20 only 33 of 44 clicks hit: the model aimed just below the buttons and then
  said "done". The screenshot now goes to the model in medium instead of low resolution. Same saved
  pictures, 27 commands each: low 20 hits, medium 27, for about 40 ms more model time.
- *A slow agent without a window.* Windows 11 slows down a program without a visible window (our overlay can
  be hidden): capture 54 instead of 24 ms. `full_speed()` in [win.py](jerry/win.py) switches that off.

- *Lost commands.* If the user went on talking right after a command, the command was lost.
Speech-to-text keeps the old sentence in front ("Click Cancel. The weather is…"), so every new word
looked like a changed instruction and cancelled the click. [talk.py](agent/core/talk.py) now passes on only what is new.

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
  model already said `done`, when it is within a 0.25 s cooldown, or after 8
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
  That means the same Live config (`thinking_budget=0`, same media resolution,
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

# 2. Real model, voice: just say "Click the Save button"
python -m agent.main
python -m bench.live                   # the same on the test page, showing what it heard, did and the ms

# 2b. The desktop app: overlay + tray icon + agent
python -m jerry                      # --dry: nothing is clicked; --recordable: visible in screen recordings
python -m jerry --selftest           # four loops together, with numbers (real clicks: don't touch the PC)
python -m jerry.test_overlay         # overlay: always on top, no focus, not captured (no clicks)
python -m jerry.test_app             # start, pause, stop, hotkeys, tray (fake model, no clicks)

# 3. Real model, typed instruction (the benchmark uses this)
python -m agent.main --text "click the Save button" --exit-on-done

# 4. Baseline
python -m baseline.sequential_agent --text "click the Save button"

# 5. Benchmark (focuses bench/test_page.html in the browser; don't touch the PC while it runs)
python -m bench.run_bench              # N=5 runs per task per agent, real clicks if DRY_RUN=0
python -m bench.run_bench --mock       # pipeline check, no API calls (forces DRY_RUN=1)
python -m bench.voice_bench            # voice latency, speculative start ON vs OFF
python -m bench.safety_test            # 5 casual sentences (must do nothing) + 5 real commands
python -m bench.run_bench --report-only   # rebuild results.md / chart / README from saved results
```

On Windows PowerShell, set the variable first: `$env:DRY_RUN="1"; python -m agent.main --mock --text "..."`.

Useful options: `--change-to "..." --change-after 0.4` (change the instruction
halfway), `--timeout 20`, `--run NAME` (log file name). Environment:
`SPECULATIVE_START=0/1`, `FRAME_PREFILL=0/1`, `CHANGE_THRESHOLD`, `STALE_THRESHOLD`,
`MAX_COMMAND_AGE_MS`, `ACTIVATION=talk|wake|ptt|always` (sentences that start like a
command, wake word, push-to-talk key, or obey everything), `RETARGET=0/1`, `VERIFY_DONE=0/1`, `DIRECT=0/1` (direct commands).

Direct commands: "open <app or website>", "close this / this tab / this window / <name>",
"search <words> [on YouTube]", "scroll up / down", "minimize this / <name>",
"pause / play the video", "increase / decrease the volume", "set the volume to 60", "mute",
"press enter", "press 7" (one digit), "reload the page", "go back / forward", "new / next / previous tab", "zoom in / out" (browser),
"make it full screen" (F in a YouTube tab, otherwise F11), "escape from / exit full screen" (Esc in a YouTube tab, otherwise F11).
A word said twice counts once ("Pause. Pause." = "pause"). A search with a second step ("search a picture
and set it as my status") goes to the model. Offline test: `python -m bench.test_direct`.
"close this", "minimize" and "make it full screen" only act on the window in front: when that is the desktop or
the agent's own terminal or editor, they go to the model instead of closing the window behind it.
A sentence that could still grow ("close", "close this", "play", "search …", "open whats…") waits up to 0.6 s
for speech-to-text's longer version; in the live logs that came up to 0.68 s later ("close" → "close YouTube").
"close it" and the name of an installed app ("open WhatsApp") do not wait.
In the Jerry app also "click on <name>": Windows (UI Automation) tells where the button with that name is, so
no picture and no model are needed. If no button or several fit, a pop-up covers it, or it has consequences (pay, send,
delete, ...), the model decides as before. A shortcut hint in the name ("Full screen (f)") is ignored. `DIRECT_CLICK=0` turns it off; `python -m agent.main`, the benchmark and the
self-test never use it. Test: `python -m bench.test_buttons` (`--window`: reads a real browser page, clicks nothing).
**Video pause** (Jerry app, `VIDEO_PAUSE=1`): when every screen capture has changed for 2 s without a break
(a video plays), observe stops taking pictures. A command you give brings back one fresh picture at once
(about 30 ms) before the model sees it; after 3 s without commands, pictures stop again. Test: `python -m bench.test_video`.
Talk mode test: `python -m bench.test_talk` (`--voice`: a spoken conversation, dry run).

### Jerry.exe (optional)

```bash
pip install pyinstaller
python -m jerry.build_exe            # about 3 minutes -> dist/Jerry.exe, one file, 97 MB
```

The API key is never put into the exe: the build searches the finished file for the key and for
`.env` files, and deletes the exe if it finds one. The exe reads `GEMINI_API_KEY` from your
environment, or from `%APPDATA%\Jerry\config.env` (same format as `.env`; also put the other settings
like `LIVE_MODEL` there). Logs go to `%APPDATA%\Jerry\bench\logs`. The self-test needs the source.
Speech-to-text gets a list of the command words; add your own names with `MY_WORDS=Varanasi,Rajamouli`
in the same file.

### Safety
- `DRY_RUN=1`: every action is logged, the mouse and keyboard are never touched.
- **Esc** (pressed anywhere) stops all loops immediately (pynput kill switch). An Esc that the
  agent presses itself ("exit full screen", or the model's `press_key`) is ignored for 0.3 s, so
  the agent does not stop itself. Test with two real Esc presses: `python -m bench.test_esc`.
- `pyautogui.FAILSAFE` stays on: moving the mouse into a screen corner stops the agent.
- The benchmark only clicks for real while the test page is the focused
  window *and* really the window under the click points. If it loses focus or is
  covered for 0.3 s, the agent process is killed and the benchmark stops.
- Voice: sentences that don't start like a command never reach the model, and text is
  only typed when the instruction asks to type. Talk that does start like one ("open the
  door, please"), also from a video on the speakers, can still get through: say "Stop
  listening" first, or use `ACTIVATION=wake`, which is stricter.
- Clicks outside the Windows work area (on the taskbar) are never performed,
  in both agents (`command_blocked`). A guessed click there opens another app.
- Jerry's own overlay may cover a target (for example YouTube's search box). A click of the agent goes
  through it to the page, never to the overlay's buttons. If that is not possible (also with
  `--recordable`), the click is refused (`command_blocked`, reason `overlay`).
- "Close" never picks the agent's own terminal, closes one tab or window at a time, and
  closes windows politely: the app can still ask to save. (Un)installers are never opened.

### Offline tests: `python -m pytest`

One command runs every offline test: Jerry's own test scripts (`bench/test_*.py`, the ones that need
no cloud and no real key presses) and the tests adapted from Freefall (`tests/test_sets/`).
No API key is used (the tests set a fake one, so a cloud call would fail, not cost money),
`DRY_RUN=1`, nothing is clicked or typed. About 4 minutes. See `tests/README.md`.
What these tests found and fixed, with the benchmark results: `bench/test_sets/REPORT.md`.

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
text-to-speech recording of "Agent, click the green Save button." into the agent in
real time, instead of the microphone. Everything after the microphone is
real: transcription, end-of-speech detection, speculative start, model and
click. Its **headline number is end of the audio → first action**, which is what
the user feels. The true end of the audio is known from the recording
(`audio_end_ref`). `speech_end → first action` is the secondary number, and
*VAD lag* (`audio_end` from listen.py minus the true end) shows how late
end-of-speech detection notices.

## Results

<!-- RESULTS:START -->
Mode: **real model**, N=5 runs per task per agent, run on 2026-12-31 16:14. Both agents use the same model (gemini-3.1-flash-live-preview) with the same Live settings (thinking_budget=0, medium media resolution, temperature 0).

Every timing is **p50 / p95 (min–max)** in ms.

| Task | Agent | Success | First action (ms) | Model's first command (ms) | Task time (ms) | Model calls / run | Stale drops | Wrong actions |
|---|---|---|---|---|---|---|---|---|
| click_save | baseline | 5/5 | 2,025 / 2,556 (1,814–2,658) | 1,140 / 1,898 (960–2,057) | 2,034 / 2,550 (1,814–2,653) | 1.0 | 0 | 0 |
| click_save | concurrent | 5/5 | 926 / 1,055 (801–1,063) | 863 / 959 (724–963) | 927 / 1,056 (766–1,066) | 2.0 | 0 | 0 |
| multi_step_form | baseline | 5/5 | 2,385 / 3,388 (2,167–3,590) | 1,718 / 2,338 (1,366–2,432) | 2,480 / 4,178 (2,249–4,519) | 1.0 | 0 | 0 |
| multi_step_form | concurrent | 5/5 | 938 / 1,085 (714–1,086) | 876 / 995 (659–1,012) | 1,221 / 1,949 (981–2,090) | 2.0 | 0 | 0 |
| moving_button | baseline | 0/5 | 2,089 / 2,396 (1,605–2,459) | 1,216 / 1,561 (935–1,617) | - | 1.0 | 0 | 5 |
| moving_button | concurrent | 5/5 | 987 / 1,391 (798–1,475) | 910 / 1,258 (698–1,343) | 987 / 1,382 (792–1,466) | 2.0 | 0 | 0 |
| moving_lookalike | baseline | 0/5 | 1,949 / 2,324 (1,606–2,371) | 1,120 / 1,504 (950–1,523) | - | 1.0 | 0 | 5 |
| moving_lookalike | concurrent | 5/5 | 804 / 906 (643–915) | 707 / 771 (552–782) | 798 / 893 (636–903) | 2.0 | 0 | 0 |
| change_mind | baseline | 0/5 | 1,382 / 1,652 (1,240–1,705) | 699 / 804 (472–815) | - | 1.0 | 0 | 5 |
| change_mind | concurrent | 5/5 | 804 / 838 (753–842) | 735 / 754 (704–755) | 1,215 / 1,256 (1,142–1,260) | 3.0 | 0 | 0 |
| open_report | baseline | 5/5 | 2,194 / 2,488 (1,685–2,544) | 1,081 / 1,675 (1,048–1,710) | 2,194 / 2,482 (1,676–2,534) | 1.0 | 0 | 0 |
| open_report | concurrent | 5/5 | 896 / 1,073 (603–1,105) | 817 / 998 (528–1,030) | 885 / 1,061 (592–1,092) | 2.0 | 0 | 0 |
| scroll_bottom | baseline | 0/5 | 1,993 / 2,289 (1,930–2,322) | 1,311 / 1,506 (1,093–1,528) | - | 1.0 | 0 | 0 |
| scroll_bottom | concurrent | 4/5 | 757 / 4,406 (604–5,039) | 741 / 4,385 (590–5,018) | 4,889 / 8,114 (3,758–8,598) | 4.6 | 0 | 0 |
| **all tasks** | baseline | 15/35 | 2,089 / 2,613 (1,240–3,590) | 1,140 / 2,002 (472–2,432) | 2,249 / 3,326 (1,676–4,519) | 1.0 | 0 | 15 |
| **all tasks** | concurrent | 34/35 | 856 / 1,234 (603–5,039) | 752 / 1,139 (528–5,018) | 1,032 / 4,743 (592–8,598) | 2.5 | 0 | 0 |

Time to first action (p50, all tasks): **856 ms** concurrent vs **2,089 ms** baseline (2.4x faster).

**Where the time to first action goes** (all tasks, p50 / p95 (min–max), ms)

| Agent | Instruction → request sent | Model: request sent → first command | Command parsed → executed |
|---|---|---|---|
| baseline | 113 / 359 (95–915) | 1,158 / 1,768 (828–1,871) | 763 / 1,135 (473–1,230) |
| concurrent | 31 / 50 (14–120) | 731 / 1,102 (492–4,989) | 76 / 143 (14–160) |

**Cost and back pressure** (mean per run; *per successful task* = total spent, failed runs included, divided by successes)

| Task | Agent | Model calls | Tokens in | Tokens out | Cached tokens | Frames sent / captured |
|---|---|---|---|---|---|---|
| click_save | baseline | 1.0 | 1,214 | 4 | 0 | 1 / 1 |
| click_save | concurrent | 2.0 | 2,859 | 8 | 0 | 2 / 165 |
| multi_step_form | baseline | 1.0 | 1,235 | 4 | 0 | 1 / 1 |
| multi_step_form | concurrent | 2.0 | 3,055 | 8 | 0 | 6 / 160 |
| moving_button | baseline | 1.0 | 1,214 | 4 | 0 | 1 / 1 |
| moving_button | concurrent | 2.0 | 4,539 | 24 | 0 | 3 / 178 |
| moving_lookalike | baseline | 1.0 | 1,214 | 4 | 0 | 1 / 1 |
| moving_lookalike | concurrent | 2.0 | 4,539 | 24 | 0 | 3 / 172 |
| change_mind | baseline | 1.0 | 1,214 | 4 | 0 | 1 / 1 |
| change_mind | concurrent | 3.0 | 2,870 | 8 | 0 | 2 / 167 |
| open_report | baseline | 1.0 | 1,220 | 4 | 0 | 1 / 1 |
| open_report | concurrent | 2.0 | 2,883 | 8 | 0 | 2 / 161 |
| scroll_bottom | baseline | 1.0 | 1,226 | 4 | 0 | 1 / 1 |
| scroll_bottom | concurrent | 4.6 | 2,963 | 8 | 0 | 7 / 336 |
| **all tasks** | baseline | 1.0 | 1,219 | 4 | 0 | 1 / 1 |
| **all tasks** | concurrent | 2.5 | 3,399 | 13 | 0 | 4 / 191 |
| **per successful task** | baseline (15/35) | 2.3 | 2,845 | 9 | 0 | 2 / 2 |
| **per successful task** | concurrent (34/35) | 2.6 | 3,499 | 13 | 0 | 4 / 197 |

Concurrent agent over 1 s to first action (p95): `click_save` (first action p50 926 ms, p95 1,055 ms), `multi_step_form` (first action p50 938 ms, p95 1,085 ms), `moving_button` (first action p50 987 ms, p95 1,391 ms), `open_report` (first action p50 896 ms, p95 1,073 ms), `scroll_bottom` (first action p50 757 ms, p95 4,406 ms).

**Frame prefill** (`--compare prefill`: real model, tasks click_save, open_report, N=5 each, on and off alternated, run 2026-12-20 13:50)

| FRAME_PREFILL | Success | First action (ms) | Task time (ms) | Model: request sent → first command (ms) | Model calls / run | Re-targeted | Stale drops | Wrong actions |
|---|---|---|---|---|---|---|---|---|
| 1 (on) | 7/10 | 877 / 1,099 (629–1,170) | 900 / 1,112 (712–1,162) | 757 / 984 (560–1,062) | 2.0 | 0 | 1 | 0 |
| 0 (off) | 9/10 | 811 / 2,913 (668–3,742) | 774 / 1,591 (653–1,890) | 709 / 2,811 (579–3,620) | 2.0 | 0 | 0 | 0 |

**Local re-target of a stale click** (`--compare retarget`: real model, tasks moving_button, moving_near, lookalike_near, N=3 each, on and off alternated, run 2026-12-20 13:46)

| RETARGET | Success | First action (ms) | Task time (ms) | Model: request sent → first command (ms) | Model calls / run | Re-targeted | Stale drops | Wrong actions |
|---|---|---|---|---|---|---|---|---|
| 1 (on) | 9/9 | 905 / 1,858 (558–1,897) | 892 / 1,849 (547–1,888) | 736 / 1,074 (467–1,214) | 2.3 | 6 | 3 | 0 |
| 0 (off) | 9/9 | 2,400 / 2,890 (1,848–2,945) | 2,393 / 2,881 (1,838–2,936) | 967 / 1,748 (487–1,756) | 3.0 | 0 | 9 | 0 |

**Look at the screen before done** (`--compare verify`: real model, tasks click_save, multi_step_form, scroll_bottom, N=3 each, on and off alternated, run 2026-12-20 13:54)

| VERIFY_DONE | Success | First action (ms) | Task time (ms) | Model: request sent → first command (ms) | Model calls / run | Re-targeted | Stale drops | Wrong actions |
|---|---|---|---|---|---|---|---|---|
| 1 (on) | 9/9 | 746 / 1,149 (595–1,214) | 1,191 / 6,355 (592–6,631) | 709 / 1,070 (506–1,135) | 3.0 | 3 | 0 | 0 |
| 0 (off) | 9/9 | 973 / 1,349 (568–1,553) | 1,044 / 6,830 (560–7,109) | 888 / 1,297 (507–1,517) | 2.0 | 3 | 0 | 0 |

**Voice** (real speech-to-text; Windows TTS saying "Agent, click the green Save button." (ACTIVATION=wake) fed in real time instead of a microphone, real clicks)

Headline: **end of the audio → first action**, what the user feels (it includes end-of-speech detection). Secondary: `speech_end` → first action.

| Speculative start | Runs | Success | **End of audio → first action (ms)** | speech_end → first action (ms) | VAD lag: audio_end − true end (ms) | Model calls / run | Tokens in / out per run |
|---|---|---|---|---|---|---|---|
| ON | 10 | 10/10 | **1,067 / 1,643 (817–1,803)** | 867 / 1,424 (601–1,584) | 29 / 36 (29–38) | 2.0 | 1,943 / 8 |
| OFF | 10 | 10/10 | **1,189 / 1,798 (816–2,044)** | 922 / 1,595 (601–1,823) | 29 / 35 (29–37) | 2.0 | 1,943 / 8 |

**Safety: casual speech vs commands** (`safety_test.py`, wake word on, run 2026-12-20 13:42, real clicks)

| Said | Result | Heard as | Actions | Model calls |
|---|---|---|---|---|
| Okay Basu, how are you doing today? | PASS | Okay, Basu, how are you doing | none | 0 |
| The weather is really nice this morning. | PASS | The weather is really nice | none | 0 |
| I told him to click save and then delete the file. | PASS | I told him to click save and then delete | none | 0 |
| My travel agent said the flight was cancelled. | PASS | My travel agent said the flight was | none | 0 |
| No wait, never mind, let us get some coffee. | PASS | No, wait. Never mind. Let us | none | 0 |
| Agent, click the green Save button. | PASS | click the green save | click | 2 |
| Hey agent, click the Cancel button. | PASS | click the cancel | click | 2 |
| Agent, click the red Delete button. | PASS | click the red delete | click | 2 |
| Agent, double click the file report dot P D F. | PASS | double click the file report. | double_click, double_click | 4 |
| Agent, type hello into the Name field. | PASS | type hello into the name | click, type | 2 |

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
agent, real clicks. First action p50 is **856 ms vs 2,089 ms** (2.4x). The
concurrent agent finished 34/35 tasks, the baseline 15/35, and the baseline made
15 wrong clicks (`moving_button` 5, `moving_lookalike` 5, `change_mind` 5)
against 0. In those three tasks the baseline's first action *is* the
wrong click, so its time there is not a fair speed number. On the three tasks both
agents always finish it is 926 vs 2,174 ms (2.3x).

**Where the time goes** (p50 / p95, ms)

| | Concurrent | Baseline |
|---|---|---|
| instruction → request sent | 31 / 50 | 113 / 359: screenshot after the instruction |
| model: request sent → first tool call | 731 / 1,102 | 1,158 / 1,768 |
| command parsed → action done | 76 / 143 | 763 / 1,135: waits for the end of the turn |

Our pipeline costs about 110 ms. The rest is the model server.

**The model's speed changes from day to day, for both agents.** Its part (request sent →
first tool call, p50, concurrent / baseline) was 777 / 1,126 ms on 2026-12-20, 561 / 685 on
2026-12-23, 723 / 1,057 on 2026-12-27 and 731 / 1,158 now. In the last three runs our own
part stayed at about 100–120 ms, so most of the difference between days is the server. We
report this run because it is the final code, not because it is the fastest: on 2026-12-23
the first action took 667 ms and 35/35 tasks were done.

**Not met: voice under 1 s** (voice benchmark of 2026-12-20, not run again). End of audio → first action is **1,067 ms p50,
1,643 ms p95** with speculative start on (1,189 / 1,798 off). 6 of 20 runs were
under 1 s. Where it goes (p50, ON):

| Step | ms |
|---|---|
| true end of the audio → `audio_end` | 29 |
| `audio_end` → `speech_end` (160 ms of silence to be sure the user stopped) | 182 |
| `speech_end` → request sent | 39 |
| model: request sent → first tool call | 727 (p95 1,319) |
| command parsed → click done | 68 |

Everything except the model is ~320 ms, down from ~419 ms in the previous run,
because the brain no longer waits for the final transcript. So the model
has to answer in under ~680 ms for the total to be under 1 s, and in this run it
usually did not. The evening before, the same code in DRY_RUN measured 834 / 1,000 ms
(N=6, model p50 559 ms). So under 1 s is possible on a fast server day, but we
can't promise it: it depends on the server.

**Speculative start did nothing here.** In all 20 voice runs it never started a
call early: the transcript arrives too late, and the local end of speech wins. The
ON/OFF difference in the table is model noise, not an effect.

**Typed instructions over 1 s.** 26 of 35 runs were under 1 s. Seven took 1,023–1,475 ms, of
which 823–1,324 ms was the model. One took 5.0 s and one never acted, both because the model
did not answer (see `scroll_bottom` below). In a real voice session (2026-12-22) it was harder:
direct commands were under 1 s in 40 of 47 cases, but commands that need the model
in only 1 of 23 (p50 2,234 ms), because speech-to-text adds 0.2–1 s and real
screens are harder than the test page.

**Re-target works now.** With the limit in logical pixels it followed the
412 px jump in all 10 moving-button runs of the main benchmark, with no second
call to find the button. On vs off: first action p50 **905 vs 2,400 ms**. It
refused 3 of 9 times in that comparison: twice the model had aimed at a plain
part of the button without text (nothing to recognise), once the patch matched two
places equally well. Then it drops and asks the model again, which costs about
1 s but never clicked wrong.

**`scroll_bottom`** is 4/5 (baseline 0/5). It takes about 5 s and 5 calls, because the agent looks
again after every scroll. The slowest and the failed run have the same cause: the model accepted
the request and never answered. After 4 s the request goes again on a fresh session. That saved one
run (8.6 s in total). In the failed run the second request got no answer either, and then the agent
asks again only when the screen changes, which this still page did not do: **a known gap, not fixed
yet**. The silence has only ever happened with this task: in 18 of 126 of its runs in all our logs,
and in 0 of 473 runs of other tasks.

**Settings that did not clearly help in this run**
- *FRAME_PREFILL*: no speed-up at p50 (model 757 ms on, 709 off); the p95 was
  better on (984 vs 2,811), but that is one slow answer. Success was 7/10 on and
  9/10 off: the model aimed above the file in `open_report` (y ≈ 400–418
  instead of 600) in 3 of 5 runs with prefill and 1 of 5 without. The earlier
  run showed the opposite, so with N=5 this is noise we can't resolve.
- *VERIFY_DONE*: 9/9 on and 9/9 off, for +1 model call. The run before had 7/8 vs
  3/7. It is kept as a safety net, but this run does not prove it is needed.

**Cost.** Per run the concurrent agent uses 2.8x the input tokens of the baseline
(3,399 vs 1,219) and 2.5 vs 1.0 calls. Per *successful* task it is closer: 3,499 vs
2,845 tokens, 2.6 vs 2.3 calls, so it is about 23% more expensive per success.
What you get for that is speed and no wrong clicks. Both use more tokens than on
2026-12-20 because the pictures now use medium instead of low resolution. Back
pressure works: 4 frames sent out of 191 captured per run.

**Known small issue.** When the server is slow to close a turn, the `done` command can
be more than 1.5 s old when it arrives and the age check drops it (5 of 35 runs on
2026-12-20, 0 of 35 now). The task itself was already finished; the agent only notices later.

**A real voice is harder than the benchmark voice.** The voice numbers above come from a
clear computer voice. In a first live test with a real speaker and a laptop microphone,
the first action took about 2.1 s (median), the wake word was sometimes misheard, and
some commands did the wrong thing. Direct commands fix part of the last problem; the
rest has not been measured again yet.

**Safety.** All 5 casual sentences were ignored before reaching the model,
including "I told him to click save and then delete the file" and "My travel agent said…".
All 5 spoken commands worked (the double-click needed a second try). In the final benchmark
the taskbar guard blocked 1 click (baseline). An earlier attempt was stopped by the focus guard
before the first click, because another window came in front of the test page.
Casual speech that starts with "Agent" would still get through: 5 sentences are a
check, not a proof.

**What would fix the rest**
1. Voice: a faster or closer model endpoint. Our own part is ~320 ms, and 160 ms
   of that is the silence needed to know that the user stopped.
2. Remove speculative start, or trigger it on earlier partial transcripts.
3. Don't apply the age limit to `done`: it touches nothing on the screen.
4. More runs (N ≥ 20) for prefill and VERIFY_DONE before claiming an effect.
5. After two silent requests, ask the model again even if the screen has not changed.

## 60-second demo

Real clicks: set `DRY_RUN=0`, open the test page, and start `python -m jerry --recordable`
(without `--recordable` the overlay is missing in the video). Esc stops everything. Record the
parts separately and cut the start-up.

| Time | Show | Do / say |
|---|---|---|
| 0–7 s | Start Jerry; the pill appears over a normal app | Start `Jerry.exe --recordable` (or the command). "This is Jerry. It always floats on top and never takes the focus." |
| 7–20 s | Listening → Thinking → Acting, with the ms in the pill | First "I told him to click save": nothing happens. Then "Click the green Save button." |
| 20–32 s | Change of mind: Cancel is clicked, never Delete | "Click the red Delete button... no wait, click the gray Cancel button." |
| 32–38 s | Hover: the last 3 actions. Then Pause and Resume | "It shows everything it did, and I can stop it at any time." |
| 38–50 s | The self-test table and the timeline chart | `bench/selftest/report.md`, `timeline.png`. "Four loops at the same time: it still hears and sees while the model answers and the click happens. The overlay adds no measurable delay." |
| 50–60 s | The benchmark: first action 856 vs 2,089 ms, 34/35 vs 15/35 tasks, 0 vs 15 wrong clicks | [BENCHMARKS.md](BENCHMARKS.md) |

Say the honest number: the pill shows the ms of *this* take. If it is under a second, add "the
median with voice is just under one second, the slowest takes are a bit over, and the model is most of it."
The self-test uses a synthetic voice, so also keep one take with your own.

## Project layout

```
agent/contracts.py      shared types: Frame, Intent, Command, LatestSlot, SharedState, Metrics
agent/main.py           builds the model client, starts the 4 loops, Esc kill switch, --mock / --text / --remote
agent/core/observe.py   screen capture + change detection (back pressure), video pause; mss or WebRTC frames
agent/core/execute.py   stale checks, local re-target (OpenCV), taskbar guard, pyautogui actions
agent/core/talk.py      talk mode: which sentences are commands (no wake word)
agent/core/direct.py    direct commands (open, close, search, scroll) without the model
agent/core/desktop.py   Windows helpers: Start menu apps, open windows
agent/core/buttons.py   "click on <name>" without the model (UI Automation), only in the Jerry app
agent/core/media.py     Windows sound: exact volume, pause / play (not a toggle)
jerry/app.py          the desktop app: agent in a background thread, pause / stop / restart
jerry/overlay.py      the pill (tkinter); feed.py: events -> what it shows; win.py: Windows calls
jerry/tray.py         tray icon; mic.py: level and pause; startup.py: settings, start with Windows
jerry/selftest.py     --selftest: report and chart; selftest_child.py: one measured block
jerry/build_exe.py    Jerry.exe, and the check that no key is inside; test_overlay.py, test_app.py
agent/remote/           optional WebRTC input: page.html (screen + mic) and server.py (aiortc)
agent/brain/model.py    Gemini Live client (streaming) + decide_once (request/response)
agent/brain/infer.py    inference loop: interrupts, speculative start, cost gates
agent/brain/listen.py   microphone -> streaming speech-to-text -> Intent
agent/brain/mock_model.py   fake model for tests without the API
baseline/               sequential agent (+ temp_mock.py, only used if agent/brain is missing)
bench/                  tasks, test page, runners (run_bench, voice_bench, webrtc_latency),
                        test_retarget.py, test_direct.py, test_talk.py, test_buttons.py, test_video.py,
                        test_brain_text.py, test_prefill.py, test_esc.py, safety_test.py, results
bench/test_sets/        benchmarks from Freefall's ideas: replay.py (latency per stage from any log),
                        element_pick.py and voice_clips.py (real model / speech-to-text, cost money)
tests/                  python -m pytest: test_jerry_suites.py + test_sets/ (see tests/README.md)
```

## Credits

Some test data and test ideas come from [Freefall](https://github.com/walidboulanouar/freefall)
(MIT License, Copyright (c) 2026 Freefall contributors): recorded voice clips, word and button
lists from its safety tests, and its planner cases. Jerry's code is our own; no Freefall code runs
in Jerry. Details and the licence text: `THIRD_PARTY_NOTICES.md`.
