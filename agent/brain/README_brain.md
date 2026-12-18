# Brain (`agent/brain/`) — Design Choices

This module implements the speech listening, Gemini inference, and latency-control layer of the concurrent computer-use agent. It is built to stay well under the **1 second** budget from `speech_end` to `command_executed` while keeping API cost low.

---

## 1. Persistent Dual-Session Live Client & Frame Prefill (`model.py`)
Opening a fresh TLS + WebSocket Live session on every turn adds ~500–1300 ms of connection handshake overhead.
- **`ModelClient.connect()`** pre-warms a primary Live session (`client.aio.live.connect(..., http_options={"api_version": "v1beta"})`) and concurrently warms a clean standby second session (`_standby_session`) in the background.
- **0 ms interrupt / stale-prefill swap:** When a stream is interrupted mid-turn (or a prefilled frame became stale before the instruction arrived), `ModelClient` retires the dirty primary session asynchronously and promotes `_standby_session` in **< 1 ms**, then warms a new standby in the background.
- **Frame prefill (`FRAME_PREFILL=1`):** When a changed frame arrives while idle, `prefill_frame()` uploads the JPEG ahead of the instruction (`turn_complete=False`) so ingestion overlaps with the user speaking; when the matching `frame.id` reaches `stream()`, only the short text turn (`turn_complete=True`) is sent. If a newer frame arrives before the instruction, `ModelClient` swaps to a clean session and sends `[frame, instruction]` inline (`Part.from_bytes` + `Part.from_text`) rather than stacking multiple images in one turn.
- **Low-overhead config:** A short, fixed `SYSTEM_INSTRUCTION` (normalized `0–1000` coordinates, tool-only output, click-before-type ordering, and omitting `done()` after `scroll()`), `ThinkingConfig(thinking_budget=0)` (avoids `ThinkingLevel.MINIMAL` latency spikes on `gemini-3.1-flash-live-preview`), `MEDIA_RESOLUTION_LOW`, and `temperature=0.0`.
- **Baseline isolation:** `decide_once()` uses non-streaming `models.generate_content()` (`FunctionCallingConfigMode.ANY`) and raises a clear `RuntimeError` if given a Live-only (`bidiGenerateContent`) model rather than silently switching models.

## 2. Streaming Tool Calls (`model.py`)
Instead of waiting for the model's full response turn (`turn_complete`) to finish before acting:
- Actions are declared as 6 typed function tools (`click`, `double_click`, `type_text`, `press_key`, `scroll`, `done`).
- In `ModelClient.stream(frame, intent)`, every incoming `msg.tool_call.function_calls` item is converted into a `contracts.Command` (tagged with `frame.id`, `intent.version`, and `contracts.now()`) and **yielded immediately** before acknowledging with `send_tool_response({"status": "dispatched"})`.
- `infer.py` forwards each yielded `Command` straight into `state.actions`, so `execute.py` can execute the first click while later tool calls in the same turn are still streaming.

## 3. Streaming Speech-to-Text & Local VAD (`listen.py`)
- Captures `16 kHz`, 16-bit mono PCM audio via `sounddevice.InputStream` in small `100 ms` chunks (`1600` frames) and forwards them through a bounded `asyncio.Queue` with capture timestamps via `loop.call_soon_threadsafe`.
- **Local VAD (`webrtcvad` aggressiveness 3, RMS fallback):** Inspects every `20 ms` subframe to record `"audio_end"` at the exact timestamp of the last voiced subframe (`last_voiced_ts`), and logs `"speech_end"` (`source="local_vad"`) after a short `220 ms` hangover (`LOCAL_VAD_HANGOVER_MS`) instead of waiting `~700 ms` for server-side end-of-speech.
- **Immediate early finalization + meaning-change guard:** Once local VAD ends and the latest partial transcript is actionable and stable (`120 ms` since change, capped at `180 ms`), `listen.py` publishes `Intent(..., final=True)` right away. Benign trailing nouns from the later server final (`"button"`, `"btn"`, etc.) are accepted silently; only true meaning divergence logs `stt_final_revised` and emits a revised `final=True` intent so `infer.py` cancels and redoes.
- Streams to `gemini-transcribe-live-1` (opening the mic stream right after first connection so handshake time never queues stale audio) and falls back cleanly on unsupported models. Supports `--text` mode reading lines from `stdin`.
- **Measured Voice Effect (Item #1, N=5 `click_save`):**
  - Before (`SPECULATIVE_START=0`): `audio_end → command_executed` p50 `1,453 ms` / p95 `2,151 ms` (`speech_end → act` p50 `731 ms`).
  - After local VAD (`SPECULATIVE_START=0`): `audio_end (local_vad) → command_executed` p50 **`780 ms`** / p95 **`889 ms`** (p50 **`886 ms`** / p95 `994 ms` from raw `energy>500`; `speech_end → act` p50 `561 ms`), `1.00` calls/cmd, `5/5` hit. With `SPECULATIVE_START=1` (before Item #2 tuning): p50 **`747 ms`** / p95 **`933 ms`**, `2.00` calls/cmd, `5/5` hit.

## 4. Interrupts (`infer.py`)
- `infer.py` runs `client.stream()` in a background `asyncio.Task` while continuously watching `state.state_changed` (and `state.intent`) so new transcripts are never blocked behind an in-flight API turn.
- If `intent` changes mid-stream to a different instruction, `infer.py` cancels the running stream task, logs `intent_changed`, calls `state.cancel_all()` (which increments `state.generation`, empties queued stale commands in `state.actions`, and logs `cancelled`), and immediately starts inference for the latest `(frame, intent)`.

## 5. Debounce & Cost Control (`infer.py`)
To avoid burning API calls on noisy intermediate updates or idle screens:
- **Empty / missing gate:** Skips inference when there is no frame or the intent text is empty.
- **Done gate & stale-UI replan:** Once `done()` is emitted for an `intent.version`, unchanged intents do not re-trigger the model — *unless* `state.generation != last_call_generation` (e.g., `execute.py` dropped a stale click via `state.cancel_all()`), in which case `infer.py` bypasses both the `done()` gate and `MIN_FRAME_CHANGE` so it retries on the fresh screen even for small moves (~1.04%).
- **Tiny-change filter + cooldown:** When the intent is unchanged, frames with `changed_ratio < MIN_FRAME_CHANGE` (`0.02`, 2%) or identical `frame.id` are skipped, and consecutive same-intent calls respect a short cooldown (`0.25 s`) and step cap (`MAX_STEPS_PER_INTENT=6`).
- **Partial-transcript debounce (`INFER_DEBOUNCE_MS=150`):** Coalesces rapid bursts of partial (`final=False`) transcripts into a single call; `final=True` intents fire with `0 ms` debounce.
- **Call counting:** Every model invocation logs `infer_call` with `call_count`, and shutdown logs `infer_summary` with `total_model_calls`.

## 6. Speculative Start (`infer.py`, `SPECULATIVE_START=1`)
Waiting until `speech_end` to call the model wastes the entire ~300–450 ms model round-trip after the user stops talking.
- When `SPECULATIVE_START=1` (default; disable via `SPECULATIVE_START=0`), partial (`final=False`) transcripts that already pass `looks_complete_instruction()` (≥ 2 words, not ending in dangling articles/prepositions like `"the"`, `"to"`, `"and"`, or known single-word commands) trigger `client.stream()` **while the user is still finishing speaking**.
- Speculatively streamed commands are held in an in-memory buffer rather than executed prematurely.
- **Confirm on final:** When `final=True` arrives with the same normalized instruction text, the buffered commands are re-tagged with `final.version` and flushed into `state.actions` in **< 1 ms** (zero extra API call).
- **Cancel on change:** If the final transcript diverges (e.g., `"Click Delete... no wait Cancel"`), the speculative buffer is discarded and replaced cleanly with zero wrong clicks.
