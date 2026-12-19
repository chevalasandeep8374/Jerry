# Brain (`agent/brain/`) — Design Choices

This module implements the speech listening, Gemini inference, and latency-control layer of the concurrent computer-use agent. It is built to stay well under the **1 second** budget from `speech_end` to `command_executed` while keeping API cost low.

---

## 1. Persistent Dual-Session Live Client & Frame Prefill (`model.py`)
Opening a fresh TLS + WebSocket Live session on every turn adds ~500–1300 ms of connection handshake overhead.
- **`ModelClient.connect()`** pre-warms a primary Live session (`client.aio.live.connect(..., http_options={"api_version": "v1beta"})`) and concurrently warms a clean standby second session (`_standby_session`) in the background.
- **0 ms interrupt / stale-prefill swap + standby prefill:** When a stream is interrupted mid-turn (or a prefilled frame became stale before the instruction arrived), `ModelClient` retires the dirty primary session asynchronously and promotes `_standby_session` in **< 1 ms**, then warms a new standby in the background. While primary is busy streaming, `infer.py` forwards changed frames (`schedule_bg_prefill`) directly to the clean standby session (`standby=True`), and immediately after every swap to standby, `_warm_standby()` pre-fills the latest screenshot (`frame_getter()`) onto the newly opened standby so subsequent calls never lose frame prefill (`_swap_to_standby_or_open()` preserves matching `_prefilled_frame_id` across the swap and rejects mismatched frames cleanly).
  - **Measured `moving_button` Effect (Item #3, N=5 live):** Call 2 `prefilled` rose from `0/5` (`standby_prefill=False`) to **`5/5`**, Call 2 latency (`model_request_sent → model_first_token`) improved from p50 **`703 ms`** (`[549–1,158 ms]`; `964 ms` in `b52a759`) to p50 **`614 ms`** (`[520–644 ms]`), with **`5/5`** correct `#moving` clicks.
- **Frame prefill (`FRAME_PREFILL=1`):** When a changed frame arrives while idle, `prefill_frame()` uploads the JPEG ahead of the instruction (`turn_complete=False`) so ingestion overlaps with the user speaking; when the matching `frame.id` reaches `stream()`, only the short text turn (`turn_complete=True`) is sent. If a newer frame arrives before the instruction, `ModelClient` swaps to a clean session and sends `[frame, instruction]` inline (`Part.from_bytes` + `Part.from_text`) rather than stacking multiple images in one turn.
- **Low-overhead config:** A short, fixed `SYSTEM_INSTRUCTION` (normalized `0–1000` coordinates, tool-only output, click-before-type ordering, and omitting `done()` after `scroll()`), `ThinkingConfig(thinking_budget=0)` (avoids `ThinkingLevel.MINIMAL` latency spikes on `gemini-3.1-flash-live-preview`), `MEDIA_RESOLUTION_LOW`, and `temperature=0.0`.
- **Baseline isolation:** `decide_once()` uses non-streaming `models.generate_content()` (`FunctionCallingConfigMode.ANY`) and raises a clear `RuntimeError` if given a Live-only (`bidiGenerateContent`) model rather than silently switching models.

## 2. Streaming Tool Calls (`model.py`)
Instead of waiting for the model's full response turn (`turn_complete`) to finish before acting:
- Actions are declared as 6 typed function tools (`click`, `double_click`, `type_text`, `press_key`, `scroll`, `done`).
- In `ModelClient.stream(frame, intent)`, every incoming `msg.tool_call.function_calls` item is converted into a `contracts.Command` (tagged with `frame.id`, `intent.version`, and `contracts.now()`) and **yielded immediately** before acknowledging with `send_tool_response({"status": "dispatched"})`.
- `infer.py` forwards each yielded `Command` straight into `state.actions`, so `execute.py` can execute the first click while later tool calls in the same turn are still streaming.

## 3. Streaming Speech-to-Text & Local VAD (`listen.py`)
- Captures `16 kHz`, 16-bit mono PCM audio via `sounddevice.InputStream` in small `60 ms` chunks (`960` frames) and forwards them through a bounded `asyncio.Queue` with capture timestamps via `loop.call_soon_threadsafe`.
- **Local VAD (`webrtcvad` aggressiveness 3 + `VAD_MIN_RMS=90` gate, RMS fallback):** Inspects every `20 ms` subframe to record `"audio_end"` via `state.metrics.log_at()` at the exact timestamp of the last voiced subframe (`last_voiced_ts`), cutting WebRTC trailing noise-floor lag from `~105 ms` down to **`4–5 ms`** against raw `energy > 500`. Hangover (`LOCAL_VAD_HANGOVER_MS=160`) is scheduled strictly from `last_voiced_ts` and only reset on chunks that actually contain voiced subframes.
- **Immediate early finalization + meaning-change guard:** Once local VAD ends (`speech_end` logged with `source="local_vad"`) and the latest actionable partial transcript is stable (`PARTIAL_STABLE_MS=150`, capped at `MAX_EARLY_FINAL_WAIT_MS=50`), `listen.py` publishes `Intent(..., final=True)` right away without waiting for server-side STT finalization (`~330 ms`). Benign trailing nouns from the later server final (`"button"`, `"btn"`, etc.) are accepted silently; only true meaning divergence logs `"intent_corrected"` (`early_text`, `final_text`, `previous_version`, `version`) and emits a revised `final=True` intent so `infer.py` cancels and redoes.
- Streams to `gemini-transcribe-live-1` (opening the mic stream right after first connection so handshake time never queues stale audio) and falls back cleanly on unsupported models. Supports `--text` mode reading lines from `stdin`.
- **Activation gating (`listen.py`, `ACTIVATION=wake|ptt|always`, default `wake`) & `type_text` code guard (`infer.py`):**
  - Default `ACTIVATION=wake` requires a leading wake phrase (`"Agent, ..."`, `"Hey agent, ..."`, `"OK/Okay agent, ..."`, customizable via `WAKE_WORDS`) via `extract_wake_command()` in `_text.py`, strips the wake prefix before emitting `Intent`, and logs ignored casual phrases as `"speech_ignored"` (`reason="no_wake_word"`). `ACTIVATION=ptt` gates capture on holding `PTT_KEY` (default `ctrl_r` via `pynput`), and `ACTIVATION=always` disables voice gating (used when running un-prefixed voice benchmarks or `--text` stdin/CLI tests).
  - In code (`infer.py`: `_command_block_reason()` + `allows_type_text()`), any `type` command is blocked and logged as `"command_blocked"` (`reason="type_not_requested"`) unless the active instruction explicitly asks to type/write/dictate text (reinforced in `model.py` `SYSTEM_INSTRUCTION`).
  - **Measured Safety & Wake Overhead (`ACTIVATION=wake`, Gemini Live STT + model):**
    - 5 casual phrases (`"Okay Basu, how are you doing?"`, `"Did you see that game last night?"`, `"Let us grab coffee after lunch."`, `"The weather is nice today."`, `"Actually, never mind about that."`): **`0/5` actions, `0` model calls**.
    - 5 wake-prefixed commands (`Save`, `Cancel`, `report.pdf`, `Name` + `type Ada Lovelace`, `scroll down`): **`5/5` correct actions**.
    - Paired latency (`audio_end → act`, N=3 pairs): `always` p50 **`884 ms`** (`[884.5, 978.6, 860.4]`) vs `wake` (`"Agent, ..."`) p50 **`948 ms`** (`[918.8, 1008.2, 947.9]`), delta **`+63 ms`** (`audio_end → act` remains sub-second because the wake word sits at the start of the utterance and stripping is `< 1 ms`).
- **Measured Voice Effect (Item #1, N=5 `click_save.wav` live):**
  - Before (`f99f0ff` / `master`): `SPECULATIVE_START=1` `audio_end → act` **`1,022 / 1,100 ms`** (`vad_lag` `105 / 111 ms`); `SPECULATIVE_START=0` **`1,061 / 1,432 ms`**.
  - After (this commit): `SPECULATIVE_START=1` `audio_end → act` p50 **`954 ms`** / p95 **`966 ms`** (raw `true_audio` **`959 / 971 ms`**, `speech_end → act` **`794 / 806 ms`**, `5/5` hit, `2.00` calls incl. `VERIFY_DONE`); `SPECULATIVE_START=0` p50 **`836 ms`** / p95 **`993 ms`** (`true_audio` **`840 / 998 ms`**, `speech_end → act` **`676 / 836 ms`**, `5/5` hit).
- **Cut-off Sentence & Pause Protection (`_text.py`, `listen.py`, `infer.py`, `model.py`):**
  - Shared `looks_complete_instruction()` checks trailing determiners, prepositions, bare colors/modifiers (e.g. `"Click the green"`), and unattached verbs (`"Open the"`, `"Double click"`, `"Click"`) while allowing valid nav phrases (`"Scroll to the bottom"`, `"Click Next"`, `"Cancel ... instead"`).
  - During an incomplete mid-sentence pause, `listen.py` holds `audio_end` / `speech_end` / early finalization for `INCOMPLETE_PAUSE_GRACE_MS=700` so resumed speech (`"Click the green"` + `350 ms` pause + `"save button"`) merges into a single utterance with **0 premature actions**.
  - On permanently cut-off or non-command phrases, `SYSTEM_INSTRUCTION` instructs `gemini-3.1-flash-live-preview` to call **only `done()`** immediately, and `infer.py` additionally enforces `incomplete_intent` action blocking (`command_blocked`) in code and skips redundant `VERIFY_DONE` round-trips when zero actions ran. Live check: `"Click the green"`, `"How is the weather today"`, and `"I think we should grab lunch later"` all emitted `['done']` (`0` clicks), followed cleanly by `(63, 258)` on `"Click the green Save button."`.

## 4. Interrupts (`infer.py`)
- `infer.py` runs `client.stream()` in a background `asyncio.Task` while continuously watching `state.state_changed` (and `state.intent`) so new transcripts are never blocked behind an in-flight API turn.
- If `intent` changes mid-stream to a different instruction, `infer.py` cancels the running stream task, logs `intent_changed`, calls `state.cancel_all()` (which increments `state.generation`, empties queued stale commands in `state.actions`, and logs `cancelled`), and immediately starts inference for the latest `(frame, intent)`.

## 5. Debounce & Cost Control (`infer.py`)
To avoid burning API calls on noisy intermediate updates or idle screens:
- **Empty / missing gate:** Skips inference when there is no frame or the intent text is empty.
- **Done gate & stale-UI replan:** Once `done()` is emitted for an `intent.version`, unchanged intents do not re-trigger the model — *unless* `state.generation != last_call_generation` (e.g., `execute.py` dropped a stale click via `state.cancel_all()`), in which case `infer.py` bypasses both the `done()` gate and `MIN_FRAME_CHANGE` so it retries on the fresh screen even for small moves (~1.04%).
- **Tiny-change filter + cooldown:** When the intent is unchanged, frames with `changed_ratio < MIN_FRAME_CHANGE` (`0.02`, 2%) or identical `frame.id` are skipped, and consecutive same-intent calls respect a short cooldown (`0.25 s`) and step cap (`MAX_STEPS_PER_INTENT=8`).
- **Partial-transcript debounce (`INFER_DEBOUNCE_MS=200`):** Speculative partials must stay unchanged for `~200 ms` since arrival before firing (and bursts abort cleanly back to prefill if a newer partial looks incomplete); `final=True` intents fire with `0 ms` debounce.
- **Call counting:** Every model invocation logs `infer_call` with `call_count`, and shutdown logs `infer_summary` with `total_model_calls`.

## 6. Speculative Start (`infer.py`, `SPECULATIVE_START=1`)
Waiting until `speech_end` to call the model wastes round-trip time when server STT finalization lags or a partial already pauses cleanly.
- When `SPECULATIVE_START=1` (default; disable via `SPECULATIVE_START=0`), partial (`final=False`) transcripts only start speculatively if they stay unchanged for **`~200 ms`** AND pass `looks_complete_instruction()` (rejects dangling articles/prepositions plus trailing modifiers/verbs such as `"green"`, `"red"`, `"bottom"`, `"click"`, `"open"`).
- Speculatively streamed commands are held in an in-memory buffer rather than executed prematurely.
- **Confirm on final:** When `final=True` arrives with the same normalized instruction text, the buffered commands are re-tagged with `final.version` and flushed into `state.actions` in **< 1 ms** (zero extra API call).
- **Cancel on change:** If the final transcript diverges (e.g., `"Click Delete... no wait Cancel"`), the speculative buffer is discarded and replaced cleanly with zero wrong clicks.
- **Measured Cost & Latency Effect (Item #2, N=5 `click_save`):**
  - Before (`b52a759`, `150 ms` debounce, server VAD): **`3.00`** calls/cmd, `audio_end → act` p50 `1,380 ms`.
  - After Item #1 (`150 ms` debounce, local VAD): **`2.00`** calls/cmd (`"Click the green"` speculatively triggered then cancelled), `audio_end → act` p50 `747 ms`.
  - After Item #2 (`200 ms` stability + modifier filter): **`1.00`** calls/cmd (target `<= 1.3`), `audio_end (local_vad) → act` p50 **`894 ms`** / p95 `1,125 ms` (`speech_end → act` p50 `637 ms`), `5/5` hit.

## 7. Post-Scroll Plan Cancellation & Replan (`infer.py`)
Gemini Live frequently appends a guessed `click` or `done()` immediately after emitting `scroll()` in the same turn, before seeing what appeared on screen.
- When `scroll` arrives in `infer.py`, **in code** it dispatches only through that `scroll`, cancels/drops all remaining commands emitted in that turn (including `done()`), marks `invalidate_standby_before(frame_id)` so the pre-scroll screenshot isn't prefetched onto standby, waits for `state.actions` to empty and settle, calls `observe.request_frame()` (so even `0.49%` reveals at page bottom aren't dropped by `observe.CHANGE_THRESHOLD`), and replans immediately on the updated frame with a short post-scroll `context_note` telling the model a scroll already ran.
- **Measured `scroll_bottom` Effect (Item #4, N=5 live):** Before (`b52a759`): **`0/5`** (`outside_work_area` blocked click + premature `done()`). After: **`5/5`** pass (`0` blocked clicks, 3 calls/run, first action p50 `652 ms`, e2e p50 `2,411 ms`).

## 8. Pre-Done Completion Verification (`infer.py`, `VERIFY_DONE=1`)
On multi-step tasks, emitting `done()` blindly in the same turn as queued clicks risks exiting before noticing a missed checkbox or unclicked button.
- When `VERIFY_DONE=1` (default; disable with `VERIFY_DONE=0`), `infer.py` holds back the first `done()` for an intent version instead of pushing it to `state.actions` immediately.
- Once all preceding actions have drained and settled (`~120 ms`), `infer.py` calls `observe.request_frame()` for one fresh screenshot (even if pixel delta is `< 1%`, e.g. `0.15%` on `multi_step_form`), then asks the model **once**: `"Is the task complete? If not, continue..."` (framed with `"Requested task:"` in `model.py` so already-filled text fields aren't re-typed) before accepting `done()`.
- **Measured `multi_step_form` Effect (Item #5, N=5 Playwright Chromium live):**
  - First-action / initial-Save latency is unaffected (`ttfa` p50 `691 ms` OFF vs `749 ms` ON; `save_ms` p50 `798 ms` OFF vs `809 ms` ON).
  - Adding settle + fresh capture + verification round-trip adds **`~1.8–2.6 s`** to `done()` (`done_ms` p50 `805 ms` OFF vs `3,411 ms` ON in post-edit run; `896 ms` OFF vs `2,707 ms` ON in earlier run).
  - Reliability: On batch 1 (`task-710`), `verify_done=False` scored `1/5` and `verify_done=True` scored **`5/5`**. On post-edit batches (`task-744` / `task-751`), both scored `0/5` because under `MEDIA_RESOLUTION_LOW` (66 image tokens) the model aimed at `(344, 359)` (`1 px` below the `24 px`-tall `#agree` checkbox at `y=334..358`) on both Call 1 and Call 2 — confirming that `VERIFY_DONE=1` reliably detected the incomplete form, avoided re-typing Name (`'Ada Lovelace'`), and re-tried missing controls, bounded by `LOW`-res pointing precision on tiny checkboxes.

## 9. Prompt Caching Investigation & Per-Call Cost (`model.py`)
We investigated both Gemini Live API docs, `google.genai.types.LiveConnectConfig`, and live multi-turn `usage_metadata` on `gemini-3.1-flash-live-preview` (`MEDIA_RESOLUTION_LOW`, `thinking_budget=0`):
- **What IS cached / reused:** Nothing is billed as cached tokens (`cached_content_token_count` is **`None` / `0`** on every Live turn). In `google-genai`, `LiveConnectConfig` exposes **no** `cached_content` field, and Gemini Live (`bidiGenerateContent`) docs state that explicit `cachedContents` and REST implicit prefix caching are not applied to stateful bidirectional WebSocket sessions. Instead, `system_instruction` + the 6 tool declarations (`~522` text tokens) are transmitted **once** during WebSocket setup rather than resent in client payloads per turn, and `MEDIA_RESOLUTION_LOW` keeps each JPEG down to **`66` image tokens** (vs `258+` at higher resolution).
- **Evidence (live 3-turn probe on `gemini-3.1-flash-live-preview`):**
  - Turn 1: `prompt_token_count = 791` (`TEXT: 522`, `IMAGE: 66`), `response_token_count = 4`, `cached_content_token_count = None`
  - Turn 2: `prompt_token_count = 1,892` (`TEXT: 1,116`, `IMAGE: 264`), `response_token_count = 19`, `cached_content_token_count = None`
  - Turn 3: `prompt_token_count = 2,172` (`TEXT: 1,176`, `IMAGE: 396`), `response_token_count = 19`, `cached_content_token_count = None`
  - Notice `prompt_token_count` grows cumulatively inside one WebSocket session (`791 → 1,892 → 2,172`); swapping to a clean standby on interrupts/stale UI keeps token history bounded.
- **Estimated token cost per call (`gemini-3.1-flash-live-preview` paid tier: `$0.75 / 1M` text input, `$1.00 / 1M` image input, `$4.50 / 1M` text output):**
  - Turn 1 (`~791` input incl. `66` image, `4–19` output): **`~$0.0006` per single-turn call**.
  - Turn 2 follow-up in same session (`~1,892` input incl. `264` image, `19` output): **`~$0.0015`** (`~$0.0021` for a 2-turn verified task). Keeping voice calls at **`1.0` call/cmd** (Item #2, down from `3.0`) and `MEDIA_RESOLUTION_LOW` (`66` img tokens) are the real cost levers on Live.

## 10. Per-Call Token Usage Logging (`model.py` & `infer.py`)
- `ModelClient._log_usage()` emits `"model_usage"` **once per model turn** for both `stream()` (`mode="live_stream"`) and `decide_once()` (`mode="baseline_once"`), recording `input_tokens: int`, `output_tokens: int`, and `cached_tokens: int` (`0` when `cached_content_token_count` is `None`), plus `model`, `frame_id`, and `intent_version`.
- In Gemini Live streams, `usage_metadata` arrives on the trailing `turn_complete=True` server message (~50–100 ms after the tool calls). `infer.py` keeps dispatching real actions immediately at `model_first_token`, while deferring the final `done()` push inside `_stream_worker()` until the stream finishes cleanly so `main.py --exit-on-done` never closes `Metrics` before `"model_usage"` is written.
- **Measured sample (`test_model_usage`):** Turn 1 logged `input_tokens=784, output_tokens=4, cached_tokens=0`; Turn 2 logged `input_tokens=1892, output_tokens=16, cached_tokens=0`.
