# Brain (`agent/brain/`) — Design Choices

This module implements the speech listening, Gemini inference, and latency-control layer of the concurrent computer-use agent. It is built to stay well under the **1 second** budget from `speech_end` to `command_executed` while keeping API cost low.

---

## 1. Persistent Gemini Live Session (`model.py`)
Opening a fresh TLS + WebSocket Live session on every turn adds ~500–1300 ms of connection handshake overhead.
- **`ModelClient.connect()`** pre-warms a single `client.aio.live.connect(..., http_options={"api_version": "v1beta"})` session in the background at startup and **reuses** it across turns.
- **Atomic frame + instruction pairing:** Each turn sends the downscaled JPEG frame (`Part.from_bytes`) and instruction text (`Part.from_text`) together inside one `session.send_client_content(..., turn_complete=True)` call rather than decoupled `send_realtime_input(video=...)`, guaranteeing the model always grounds coordinates on the exact latest `frame.id`.
- **Auto-reconnect:** If the WebSocket drops, hits a server `go_away`, or is cancelled mid-turn, `ModelClient` marks the session dirty and transparently reconnects on the next turn without crashing the agent loop.
- **Fixed cacheable prefix + low-overhead config:** A short, fixed `SYSTEM_INSTRUCTION` (explicitly specifying normalized `0–1000` coordinates and tool-only output), `ThinkingLevel.MINIMAL`, `MEDIA_RESOLUTION_LOW`, and `temperature=0.0` keep per-turn token and reasoning latency minimal.
- **Baseline isolation:** `decide_once()` uses a standard non-streaming `models.generate_content()` call (`FunctionCallingConfigMode.ANY`) exclusively for the sequential baseline comparison.

## 2. Streaming Tool Calls (`model.py`)
Instead of waiting for the model's full response turn (`turn_complete`) to finish before acting:
- Actions are declared as 6 typed function tools (`click`, `double_click`, `type_text`, `press_key`, `scroll`, `done`).
- In `ModelClient.stream(frame, intent)`, every incoming `msg.tool_call.function_calls` item is converted into a `contracts.Command` (tagged with `frame.id`, `intent.version`, and `contracts.now()`) and **yielded immediately** before acknowledging with `send_tool_response({"status": "dispatched"})`.
- `infer.py` forwards each yielded `Command` straight into `state.actions`, so `execute.py` can execute the first click while later tool calls in the same turn are still streaming.

## 3. Streaming Speech-to-Text (`listen.py`)
- Captures `16 kHz`, 16-bit mono PCM audio via `sounddevice.InputStream` in small `100 ms` chunks (`1600` frames) and forwards them through a bounded `asyncio.Queue` via `loop.call_soon_threadsafe`.
- Streams directly to a dedicated streaming STT Live model (`gemini-transcribe-live-1` by default, with automatic fallback) using `AutomaticActivityDetection` tuned for fast end-of-speech (`START_SENSITIVITY_HIGH`, `END_SENSITIVITY_HIGH`, `silence_duration_ms=300`).
- Emits both `interim_input_transcription` (`final=False`, while the user is still speaking) and `input_transcription` (`final=True`) into `state.intent` with incrementing `version`, sets `state.state_changed`, and logs `speech_end` when voice activity stops.
- Supports `--text` mode reading lines from `stdin` for deterministic benchmarks.

## 4. Interrupts (`infer.py`)
- `infer.py` runs `client.stream()` in a background `asyncio.Task` while continuously watching `state.state_changed` (and `state.intent`) so new transcripts are never blocked behind an in-flight API turn.
- If `intent` changes mid-stream to a different instruction, `infer.py` cancels the running stream task, logs `intent_changed`, calls `state.cancel_all()` (which increments `state.generation`, empties queued stale commands in `state.actions`, and logs `cancelled`), and immediately starts inference for the latest `(frame, intent)`.

## 5. Debounce & Cost Control (`infer.py`)
To avoid burning API calls on noisy intermediate updates or idle screens:
- **Empty / missing gate:** Skips inference when there is no frame or the intent text is empty.
- **Done gate:** Once `done()` is emitted for an `intent.version`, unchanged intents do not re-trigger the model even if the screen changes afterward.
- **Tiny-change filter + cooldown:** When the intent is unchanged, frames with `changed_ratio < MIN_FRAME_CHANGE` (`0.02`, 2%) or identical `frame.id` are skipped, and consecutive same-intent calls respect a short cooldown (`0.25 s`) and step cap (`MAX_STEPS_PER_INTENT=6`).
- **Partial-transcript debounce (`INFER_DEBOUNCE_MS=150`):** Coalesces rapid bursts of partial (`final=False`) transcripts into a single call; `final=True` intents fire with `0 ms` debounce.
- **Call counting:** Every model invocation logs `infer_call` with `call_count`, and shutdown logs `infer_summary` with `total_model_calls`.

## 6. Speculative Start (`infer.py`, `SPECULATIVE_START=1`)
Waiting until `speech_end` to call the model wastes the entire ~300–450 ms model round-trip after the user stops talking.
- When `SPECULATIVE_START=1` (default; disable via `SPECULATIVE_START=0`), partial (`final=False`) transcripts that already pass `looks_complete_instruction()` (≥ 2 words, not ending in dangling articles/prepositions like `"the"`, `"to"`, `"and"`, or known single-word commands) trigger `client.stream()` **while the user is still finishing speaking**.
- Speculatively streamed commands are held in an in-memory buffer rather than executed prematurely.
- **Confirm on final:** When `final=True` arrives with the same normalized instruction text, the buffered commands are re-tagged with `final.version` and flushed into `state.actions` in **< 1 ms** (zero extra API call).
- **Cancel on change:** If the final transcript diverges (e.g., `"Click Delete... no wait Cancel"`), the speculative buffer is discarded and replaced cleanly with zero wrong clicks.
