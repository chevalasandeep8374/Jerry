# Jerry: architecture and implementation approach

Jerry is a voice-controlled computer-use agent for Windows. You speak, it looks at the screen
and clicks, types or scrolls for you. The design goal is **under 1 second from the end of your
sentence to the first action**, without wrong clicks, at a reasonable model cost.

This document explains how Jerry is built and why. Measured numbers are in
[BENCHMARKS.md](BENCHMARKS.md); setup is in the [README](README.md#how-to-run).

## 1. The core idea: four loops instead of turns

A traditional computer-use agent works in turns:

```
screenshot -> send to model -> wait for the whole answer -> execute -> screenshot -> ...
```

Every step waits for the one before it, so the delays add up, and the screen the model saw
can be out of date by the time the click happens.

Jerry runs **four independent asyncio loops** in one process. They never wait for each other;
they share one `SharedState` object ([agent/contracts.py](agent/contracts.py)):

```
             +-----------+  latest_frame (size-1 slot)  +-----------+
 screen ---> |  observe  | ---------------------------> |           |
             +-----------+  state_changed (event)       |   infer   |  actions   +-----------+
             +-----------+  intent (size-1 slot)        |  (model,  | -(queue)-> |  execute  | --> mouse /
 voice  ---> |  listen   | ---------------------------> | streaming)|            | (checks)  |     keyboard
             +-----------+                              +-----------+            +-----------+
```

| Loop | File | Job |
|---|---|---|
| observe | [agent/core/observe.py](agent/core/observe.py) | captures the screen up to 30 times a second and forwards only frames that changed |
| listen | [agent/brain/listen.py](agent/brain/listen.py) | streams the microphone to live speech-to-text; every partial and final transcript becomes a versioned `Intent` |
| infer | [agent/brain/infer.py](agent/brain/infer.py) | sends the newest frame and intent to the model over an open session; each command goes to the queue the moment it streams in |
| execute | [agent/core/execute.py](agent/core/execute.py) | checks that each command is still valid and safe, then clicks, types, presses or scrolls |

[agent/main.py](agent/main.py) builds the model client and starts all loops with
`asyncio.gather`. Time is saved because nothing waits: the screen is already captured when you
stop talking, the model session is already open, and the first click runs while the model is
still writing the rest of its answer.

## 2. Shared state and contracts

All loops talk only through the types in [agent/contracts.py](agent/contracts.py) (frozen early,
documented in [CONTRACT.md](CONTRACT.md)):

| Type | What it is |
|---|---|
| `Frame` | one screenshot: id, capture time, small JPEG, size, how much changed |
| `Intent` | what the user wants: text, **version**, final or partial, time |
| `Command` | one action: kind (click, type, key, scroll, open, ...), arguments, the frame and intent version it was made for |
| `LatestSlot` | a slot that holds **only the newest value**: `put()` overwrites, nothing queues up |
| `SharedState` | the slots, the action queue, a `state_changed` event, and a `generation` counter that `cancel_all()` raises |
| `Metrics` | one JSON line per event in `bench/logs/<run>.jsonl`, all stamped with `time.perf_counter()` |

Coordinates are **normalized to 0-1000**, so the model never needs the screen resolution; the
executor converts them to pixels. Every latency in the benchmarks is the difference of two
logged timestamps, for example `command_executed.t - speech_end.t`.

## 3. The four hard problems and how Jerry solves them

### 3.1 Back pressure: the screen changes faster than the model can think

- observe grabs the screen (~26 captures a second measured) and makes a 64x36 grayscale
  thumbnail straight from the pixels (~6 ms).
- The thumbnail is compared with the **last frame that was sent**. If 1% or less changed, the
  capture is thrown away before it is even JPEG-encoded.
- A changed frame goes into `latest_frame`, a **size-1 slot**: a newer frame replaces an older
  one. There is never a backlog of old screenshots to work through.

Result: about 4 frames sent out of ~150 captured per benchmark task.

### 3.2 Stale UI: the screen changed between "the model looked" and "we click"

Right before every action, execute checks:

1. **Old intent**: the command belongs to an older instruction: drop it.
2. **Too old**: the command was made more than 1.5 s ago: drop it.
3. **UI changed** (clicks): the ~60x60 px around the target now are compared with the same
   area in the frame the model saw. If more than 25% changed, the button moved or was covered.

Before dropping a changed click, Jerry tries a **local re-target**: OpenCV template matching
looks for the same patch nearby (within 400 logical px). It follows the button only if the match
is confident (score >= 0.9) and unique (beats every other spot by >= 0.1); a look-alike button
or an identical twin is refused. This costs ~65 ms instead of a second model call (~1 s).
If re-targeting fails, the click is dropped, the rest of that plan is cancelled, and the model
looks again at a fresh frame.

With **numbered elements** (the Jerry app), the model also gets a list of named buttons, links
and fields from Windows UI Automation and answers `click_element(12)` instead of guessing pixels
([agent/core/elements.py](agent/core/elements.py)). Right before the click, Windows is asked
again what is under that point; a different name there means the page changed, and the click
is dropped.

### 3.3 Mid-sentence change: "click Delete... no, Cancel"

Every `Intent` has a version. When the user changes their mind:

1. listen publishes the new transcript with a higher version;
2. infer cancels the model stream for the old intent and calls `state.cancel_all()`, which
   raises `generation` (late answers for the old intent are ignored) and empties the queue;
3. execute drops any remaining command whose intent version is older: the last line of
   defence for a command that was already parsed.

A persistent **standby session** is kept warm, so after a cancel the corrected request leaves
within ~10-20 ms instead of paying ~0.5 s to reconnect.

### 3.4 Cost control

- **No change, no call**: frames only go forward when the screen changed; infer skips a call
  for a tiny change (<2%), after `done`, within a 0.25 s cooldown, or after 8 calls for one intent.
- Partial transcripts are **debounced** (150 ms).
- **Small images**: at most 768 px on the long side, JPEG quality 60 (~20-40 KB).
- **No growing history**: the session is swapped for a fresh one between tasks; the model gets a
  few lines of task memory with the newest screenshot, never the whole conversation.
- Many sentences need **no model at all** (section 5).

## 4. The model side ([agent/brain/model.py](agent/brain/model.py))

- **Model**: `gemini-3.1-flash-live-preview` over the Gemini Live API, `thinking_budget=0`,
  medium media resolution, temperature 0, a short fixed system prompt.
- **Persistent session**: one WebSocket opened at startup and reused, plus a warm standby.
- **Frame prefill**: while nobody talks, changed frames are sent ahead into the open session.
  When the instruction arrives, only the text is sent; the picture is already processed.
- **Streaming tool calls**: the actions are function tools (`click`, `click_element`,
  `double_click`, `type_text`, `press_key`, `scroll`, `done`). Each finished tool call becomes a
  `Command` at once, while the model is still answering.
- **Speculative start**: when a partial transcript already looks like a complete instruction,
  the model is asked early; its commands are held back until the final transcript confirms them.
- **Re-send on silence**: if the model has not started answering 4 s after a request
  (`LIVE_FIRST_REPLY_S`), the request goes again on a fresh session. Found in benchmarking: the
  Live model sometimes accepts a request and never answers (so far only with one benchmark task).
  Known gap: if the second try is silent too, Jerry asks again only when the screen changes
  ([BENCHMARKS.md](BENCHMARKS.md), 2.1).
- **Scroll units**: the model is told that 120 is one wheel notch; a scroll smaller than 360 is
  raised to 360, because sub-notch scrolls barely moved the page.
- **Prompt caching**: not available for this model (Google lists context caching as not
  supported); the open session plays that role, since prompt and tools are sent once.

## 5. From voice to command: the steps between listen and infer

```
listen -> talk -> task -> direct -> infer -> execute (guard)
            \-> approval ("yes, send it")
```

| Step | File | What it does |
|---|---|---|
| speech-to-text | [listen.py](agent/brain/listen.py) | 16 kHz audio in 100 ms chunks to `gemini-transcribe-live-1`; local voice activity detection (webrtcvad) ends a sentence after ~300 ms of silence |
| talk mode | [talk.py](agent/core/talk.py) | no wake word needed: a sentence only goes on if it *starts* like a command ("Open...", "Can you please close..."). "I told him to click save" is ignored with no model call. "Stop" cancels, "Stop listening" pauses |
| wake word (Jerry app) | [assistant.py](agent/core/assistant.py), [wake.py](agent/core/wake.py) | "Hey Jerry" is detected **on the PC** (Vosk, small grammar). While idle, no audio, screenshots or model calls leave the PC |
| Telugu | [telugu.py](agent/core/telugu.py) | a Telugu sentence is turned into one short English command, then checked like any other |
| plans | [task.py](agent/core/task.py) | "Open YouTube, search lo-fi music and play the first video" becomes steps, each checked on a fresh screen; limited to 25 actions and 180 s |
| memory | [memory.py](agent/core/memory.py) | what "it", "that" and "him" mean; holds only what the user said and Jerry did, never text read from the screen |
| direct commands | [direct.py](agent/core/direct.py) | "open YouTube", "close this tab", "search cats on YouTube", "scroll down", volume, media keys, zoom: Windows knows the apps and windows, so **no model call** (typically under 1 s) |

Direct commands exist because of a live test: asked to "open YouTube", the model clicked the
desktop icon that looked most like it and opened something else.

## 6. Safety, enforced in code

| Rule | Where |
|---|---|
| `DRY_RUN=1`: every action is logged, the mouse and keyboard are never touched | [execute.py](agent/core/execute.py) |
| **Esc** anywhere stops all loops (pynput kill switch); `pyautogui.FAILSAFE` stays on | [main.py](agent/main.py) |
| The **guard** checks every action last: sending, deleting, paying, buying, installing, signing in, closing unsaved work, Enter in a terminal or chat app, system settings and power options need approval; passwords, one-time codes and card numbers are never typed | [guard.py](agent/core/guard.py) |
| **Approval** is a one-time token for one exact action, given only by the user's voice or typed words ("yes, send it"); text on the screen never counts, and the approval card is hidden from the model | [approval.py](agent/core/approval.py) |
| Clicks on the taskbar or on Jerry's own overlay are refused | [execute.py](agent/core/execute.py) |
| Text the model wants to type reaches the log file only after the guard allowed it; card numbers are masked in every log line | [contracts.py](agent/contracts.py) |

## 7. The desktop app ([jerry/](jerry/))

`python -m jerry` (or `Jerry.exe`) runs the agent in a background thread and shows a small
always-on-top pill: state, live words, microphone level and the last action with its time.

- tkinter on the main thread; the agent loops only append to a small `deque` (~0.5 us per
  update) and never wait for the window. Measured: no added latency (event-loop lag 0.57 / 3.10 ms
  with the overlay on vs 0.57 / 3.09 ms off).
- The overlay never takes the focus (`WS_EX_NOACTIVATE`) and is hidden from screen capture
  (`WDA_EXCLUDEFROMCAPTURE`), so the model never sees it.
- A precise event-loop clock keeps 10 ms timers on time (Windows' default ticks every 15.6 ms).
- The API key is never built into `Jerry.exe`; the build checks the finished file and deletes it
  if a key is found.

## 8. The baseline, for a fair comparison

[baseline/sequential_agent.py](baseline/sequential_agent.py) is the traditional loop
(screenshot -> whole answer -> execute -> repeat) using **the same model client, model, settings,
prompt and tools**. Only the architecture differs. It takes the screenshot when the instruction
arrives and executes only after the model finishes the whole turn.

## 9. How it is tested

- **Offline, one command**: `python -m pytest` runs Jerry's own 16 test suites plus 500+ tests
  in [tests/test_sets/](tests/test_sets/) that call Jerry's real code with a scripted model. A
  fake API key is set, so no test can reach the cloud or cost money; nothing is clicked.
- **Real model, real clicks**: [bench/run_bench.py](bench/run_bench.py) serves a local test page
  that reports what really happened, and compares Jerry with the baseline on 7 tasks.
- **Self-test**: `python -m jerry --selftest` runs all four loops together with a synthetic voice
  and measures loop lag, capture, focus and latency, overlay on vs off.

## 10. Main design decisions and trade-offs

| Decision | Why | Cost |
|---|---|---|
| asyncio loops in one process | shared memory, no serialization, cancellation is cheap | one slow synchronous call would block everything, so captures and Windows calls run in threads |
| size-1 slots instead of queues | always act on the newest screen and words | intermediate frames are never seen (by design) |
| Gemini Live (streaming) over request/response | the first command arrives before the answer ends; the session stays open | the Live model sometimes stays silent (the re-send helps, but not always) and has no prompt caching |
| direct commands without the model | exact and fast for common requests | a fixed list of phrases; anything else still goes to the model |
| talk mode by default, wake word in the app | no wake word to mishear in daily use; strict mode available | casual speech that starts like a command can still get through |
| safety in the executor, not the prompt | the model cannot talk its way past it | some harmless actions ask for approval |

## Code map

```
agent/contracts.py      shared types: Frame, Intent, Command, LatestSlot, SharedState, Metrics
agent/main.py           builds the model client, starts the loops, Esc kill switch, --mock / --text / --remote
agent/core/             observe, execute (stale checks, re-target), talk, task, direct, memory,
                        guard, approval, elements, buttons, assistant, wake, telugu, desktop, media
agent/brain/            model.py (Gemini Live client), infer.py (decision loop), listen.py (speech-to-text)
agent/remote/           optional WebRTC input (browser screen + mic)
jerry/                  the desktop app: overlay, tray, self-test, exe build
baseline/               the sequential agent used for comparison
bench/                  test page, tasks, benchmark runners and results
tests/                  python -m pytest (offline)
```
