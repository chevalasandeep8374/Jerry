# CONTRACT — both agents MUST follow this. Do not edit without telling the user.

## Goal
Voice + screen computer-use agent. Under 1s from "user finishes speaking" to "first action executed".
Benchmark against a sequential baseline (screenshot → model → action → repeat).

## Folder ownership (never edit files you don't own)
- Claude Code owns: agent/contracts.py, agent/core/*, agent/main.py, baseline/*, bench/*, README.md, requirements.txt
- Antigravity owns: agent/brain/*
- Shared read-only: CONTRACT.md, .env
- 2026-12-23, the "Hey Jerry" assistant: Antigravity is paused and Claude Code owns the WHOLE repo,
  agent/brain/* included (the user's decision).

## Shared types — agent/contracts.py (Claude Code writes it in the first 20 minutes, then it is frozen)
- Frame: id:int, ts:float, jpeg:bytes, width:int, height:int, screen_w:int, screen_h:int, changed_ratio:float
- Intent: text:str, version:int, final:bool, ts:float
- Command: kind in {"click","double_click","type","key","scroll","done"}, args:dict,
  frame_id:int, intent_version:int, created_ts:float
  COORDINATES ARE NORMALIZED 0–1000 on both x and y (model-independent). Executor converts to screen pixels.
- LatestSlot: size-1 async holder. put() replaces the old value. get_newer(than_id) waits for a newer value.
- SharedState: latest_frame: LatestSlot[Frame], intent: LatestSlot[Intent],
  actions: asyncio.Queue[Command], state_changed: asyncio.Event,
  generation: int (increase it to cancel all in-flight work), metrics: Metrics
- Metrics.log(event:str, **fields) → appends JSON lines to bench/logs/<run>.jsonl with time.perf_counter()
- Metrics.log_at(t:float, event:str, **fields) → same, stamped at an earlier perf_counter time t (use it for audio_end; never touch Metrics._file/_lock)
- No secrets on disk: the text of a "type" command is written to the file only in command_executed
  (after the guard allowed it); in command_parsed, command_blocked, command_dropped_stale ... it is
  "[N characters]". A card number in any logged string is written as "[card number]".
  Subscribers (Metrics.subscribe) still get the fields unchanged.

## Required event names for latency logging
speech_end, frame_captured, model_request_sent, model_first_token, command_parsed,
command_executed, command_dropped_stale, intent_changed, cancelled,
audio_end, model_usage
- speech_start (utterance_id): listen.py, when the user begins a sentence (local VAD). approval.py
  uses it: a "yes, send it" begun before Jerry asked is not an answer (approval_ignored, why).
- audio_end: logged when the last VOICED audio chunk is captured (end of the user's speech
  as the user feels it; speech_end comes later, after end-of-speech detection).
- model_usage: logged once per model turn, fields input_tokens:int, output_tokens:int,
  cached_tokens:int (0 when the API reports none). Same names in agent/contracts.py EVENTS.

- Jerry's states (agent/core/assistant.py, ACTIVATION=jerry):
  jerry_state (state in idle|listening|planning|acting|waiting_approval, reason),
  wake_word (kind in wake|stop, state, delay_ms), wake_ready (engine, follow_up_s).
  In idle, listen and infer do not run: no audio, frames or model calls go to the cloud.
- Plans of several steps (agent/core/task.py): plan_made / plan_extended / plan_changed (steps),
  task_started, step_started (step, of, goal, tool), step_done (check), step_failed (why, tries),
  task_question / task_answer, task_explained (text), task_finished (ok, why, actions, seconds).
  request_heard (text): a one-step sentence the planner passed on.
- Task memory (agent/core/memory.py, voice modes only): filled from the events above and
  command_executed. infer adds memory.summary() (at most 900 chars) to the context note of each
  model turn. memory_cleared (reason in start|user said forget|idle). Not used with --text.
- Intent versions come from contracts.new_version(): they only go up (listen restarts on every wake).
- Direct command "media" also takes action "next" and "previous".
- Direct kinds "switch" {title, hwnd} (window to the front) and "say" {text, problem?, file?}
  (Jerry answers aloud; nothing on the screen). No kind runs a program or a shell command.
- Read-only files (agent/core/files.py): only .txt .md .docx .pdf inside FILE_FOLDERS
  (";"-separated, default Documents). Contacts (agent/core/contacts.py): contacts.json or
  CONTACTS_FILE, never in git, never a guessed address. A Gmail draft (agent/core/mail.py) is an
  "open" command whose args also have to, email, subject, file, body_chars; the full draft is
  kept in mail.last. File text is data: it only becomes a draft's body or is read aloud.
- Safety in the executor (agent/core/guard.py), right before every action: command_blocked with
  reason needs_approval (Send/Delete/Pay/Install... under the click, Ctrl+Enter, Delete key,
  Enter to send, Windows Settings, closing unsaved work), secret (password field, OTP, card
  number: never typed, also with --text) or approval_card (never clicked). guard.ENABLED is on in
  the voice modes and off for --text (the benchmark). A blocked command ends the model's work
  (cancel_all + an empty intent) and the plan.
- Approval (agent/core/approval.py): approval_needed (kind, question, phrase, details, wait_s),
  approval_ignored (text), approval_given (how: voice|button), approval_denied,
  approval_expired (after APPROVAL_WAIT_S, 60), approval_cancelled, approval_refused,
  email_sent / email_not_sent (reason). Only "yes, <verb> it" or the card's Approve button
  approve; the approval is a one-time token for one exact fingerprint. While a request waits,
  talk passes no command on.

## Module entry points
- agent/core/observe.py     → async def run(state)   (Claude Code)
- agent/core/execute.py     → async def run(state)   (Claude Code)
- agent/brain/listen.py     → async def run(state)   (Antigravity)
- agent/brain/infer.py      → async def run(state)   (Antigravity)
- agent/brain/model.py      → class ModelClient:
      async def decide_once(frame, intent_text) -> list[Command]   # non-streaming, used by BASELINE
      async def stream(frame, intent) -> AsyncIterator[Command]     # streaming, used by infer.py
- agent/brain/mock_model.py → MockModelClient with the same methods (returns fake commands, no API) for testing

## Safety
DRY_RUN=1 means log actions, never click. pyautogui.FAILSAFE stays True. Esc key = stop everything.
"Hey Jerry, stop" / "Stop now" / "Go to sleep" (heard locally, in every state) = cancel the task, let go of
held keys, go to idle.