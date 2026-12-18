"""Listen loop: stream 16 kHz mono PCM microphone audio into Gemini Live STT.

Every partial or final transcript update puts a new Intent(version+1) into
state.intent and sets state.state_changed. Logs "speech_end" when VAD detects
end-of-speech (or when an instruction line is submitted in --text mode).

Standalone usage:
    python -m agent.brain.listen --text          # read instructions from stdin
    python -m agent.brain.listen                 # live microphone -> Gemini STT
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import sys
from typing import Optional, Union

from dotenv import load_dotenv
from google import genai
from google.genai import types

from agent.contracts import Intent, SharedState, now

SAMPLE_RATE = 16_000
CHANNELS = 1
DTYPE = "int16"
CHUNK_MS = 100
CHUNK_SAMPLES = SAMPLE_RATE * CHUNK_MS // 1000  # 1600 samples = 3200 bytes

# Dedicated streaming transcribe-live models emit interim_input_transcription while
# the user is still speaking (essential for speculative start) and final
# input_transcription on ACTIVITY_END without generating output audio.
DEFAULT_STT_MODELS = (
    "gemini-transcribe-live-1",
    "gemini-3.5-transcribe-live",
)


def _next_version(state: SharedState) -> int:
    current = state.intent.get()
    return (current.version if current is not None else 0) + 1


def _publish_intent(
    state: SharedState,
    text: str,
    final: bool,
    version: int,
) -> Intent:
    intent = Intent(text=text, version=version, final=final, ts=now())
    state.intent.put(intent)
    state.state_changed.set()
    return intent


def _build_stt_config(model: str, use_vad_tuning: bool = True) -> types.LiveConnectConfig:
    """Build LiveConnectConfig for lowest-latency streaming transcription."""
    # Dedicated transcribe models accept TEXT modality; native-audio models require AUDIO.
    modalities = ["TEXT"] if "transcribe" in model else ["AUDIO"]
    kwargs: dict = {
        "response_modalities": modalities,
        "input_audio_transcription": types.AudioTranscriptionConfig(),
    }
    if use_vad_tuning:
        kwargs["realtime_input_config"] = types.RealtimeInputConfig(
            automatic_activity_detection=types.AutomaticActivityDetection(
                start_of_speech_sensitivity=types.StartSensitivity.START_SENSITIVITY_HIGH,
                end_of_speech_sensitivity=types.EndSensitivity.END_SENSITIVITY_HIGH,
                prefix_padding_ms=100,
                silence_duration_ms=300,
            )
        )
    return types.LiveConnectConfig(**kwargs)


async def _run_text_mode(state: SharedState) -> None:
    """Read typed instructions line-by-line from stdin (for benchmarks/testing)."""
    loop = asyncio.get_running_loop()
    version = _next_version(state) - 1
    interactive = sys.stdin.isatty()
    if interactive:
        print("listen (--text mode): type an instruction and press Enter.", file=sys.stderr)

    while True:
        line = await loop.run_in_executor(None, sys.stdin.readline)
        if line == "":  # EOF
            break
        text = line.strip()
        if not text:
            continue
        version = max(version + 1, _next_version(state))
        state.metrics.log("speech_end", source="text", text=text, intent_version=version)
        _publish_intent(state, text=text, final=True, version=version)


def _enqueue_audio(audio_q: asyncio.Queue[bytes], pcm: bytes) -> None:
    """Push 100 ms PCM chunk, dropping the oldest chunk if backpressured."""
    if audio_q.full():
        with contextlib.suppress(asyncio.QueueEmpty):
            audio_q.get_nowait()
    with contextlib.suppress(asyncio.QueueFull):
        audio_q.put_nowait(pcm)


async def _send_audio_loop(
    session,
    audio_q: asyncio.Queue[bytes],
) -> None:
    """Drain mic PCM chunks from audio_q into the Gemini Live session."""
    mime = f"audio/pcm;rate={SAMPLE_RATE}"
    while True:
        pcm = await audio_q.get()
        await session.send_realtime_input(
            audio=types.Blob(data=pcm, mime_type=mime)
        )


async def _receive_transcripts_loop(
    session,
    state: SharedState,
) -> None:
    """Read VAD and transcription events from Gemini Live and update state.intent."""
    version = _next_version(state) - 1
    last_text = ""
    last_final = False
    utterance_interim = ""
    utterance_final_chunks: list[str] = []
    speech_end_logged = False

    def emit(text: str, final: bool) -> None:
        nonlocal version, last_text, last_final
        cleaned = text.strip()
        if not cleaned:
            return
        if cleaned == last_text and (not final or last_final):
            return
        version = max(version + 1, _next_version(state))
        _publish_intent(state, text=cleaned, final=final, version=version)
        last_text = cleaned
        last_final = final

    def mark_speech_end(text_hint: str) -> None:
        nonlocal speech_end_logged
        if not speech_end_logged:
            state.metrics.log(
                "speech_end",
                source="voice",
                text=text_hint.strip(),
                intent_version=max(version, 0),
            )
            speech_end_logged = True

    async for msg in session.receive():
        # 1. Voice activity detection signals (start / end of speech)
        vad_end = False
        vad_start = False
        if msg.voice_activity is not None:
            vtype = msg.voice_activity.voice_activity_type
            if vtype == types.VoiceActivityType.ACTIVITY_START:
                vad_start = True
            elif vtype == types.VoiceActivityType.ACTIVITY_END:
                vad_end = True
        if msg.voice_activity_detection_signal is not None:
            stype = msg.voice_activity_detection_signal.vad_signal_type
            if stype == types.VadSignalType.VAD_SIGNAL_TYPE_SOS:
                vad_start = True
            elif stype == types.VadSignalType.VAD_SIGNAL_TYPE_EOS:
                vad_end = True

        if vad_start:
            utterance_interim = ""
            utterance_final_chunks.clear()
            speech_end_logged = False

        sc = msg.server_content
        if sc is not None:
            # 2. Partial (while-speaking) transcription -> final=False
            if sc.interim_input_transcription and sc.interim_input_transcription.text:
                utterance_interim = sc.interim_input_transcription.text
                emit(utterance_interim, final=False)

            # 3. Completed utterance transcription -> final=True
            if sc.input_transcription and sc.input_transcription.text:
                chunk = sc.input_transcription.text.strip()
                if chunk:
                    utterance_final_chunks.append(chunk)
                    full_final = " ".join(utterance_final_chunks)
                    emit(full_final, final=True)
                    if vad_end or sc.input_transcription.finished is not False:
                        mark_speech_end(full_final)

        if vad_end:
            final_text = " ".join(utterance_final_chunks).strip() or utterance_interim.strip()
            if final_text and not last_final:
                emit(final_text, final=True)
            mark_speech_end(final_text)
            utterance_interim = ""
            utterance_final_chunks.clear()


def _candidate_stt_models(explicit_model: Optional[str]) -> list[str]:
    candidates: list[str] = []
    env_stt = explicit_model or os.getenv("STT_MODEL", "").strip()
    if env_stt and not env_stt.startswith("put-current-"):
        candidates.append(env_stt)
    for m in DEFAULT_STT_MODELS:
        if m not in candidates:
            candidates.append(m)
    env_live = os.getenv("LIVE_MODEL", "").strip()
    if env_live and not env_live.startswith("put-current-") and env_live not in candidates:
        candidates.append(env_live)
    return candidates


async def _run_voice_mode(
    state: SharedState,
    stt_model: Optional[str] = None,
    input_device: Optional[Union[int, str]] = None,
) -> None:
    """Capture 16 kHz mono PCM mic chunks and stream to Gemini Live STT."""
    import sounddevice as sd

    load_dotenv()
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or api_key == "your_key_here":
        raise RuntimeError("GEMINI_API_KEY is missing or placeholder in environment/.env")

    client = genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})
    loop = asyncio.get_running_loop()
    audio_q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=32)

    def audio_callback(indata, frames, time_info, status) -> None:  # noqa: ARG001
        pcm = bytes(indata)
        loop.call_soon_threadsafe(_enqueue_audio, audio_q, pcm)

    models = _candidate_stt_models(stt_model)
    model_idx = 0
    use_vad_tuning = True
    backoff = 0.25

    with sd.InputStream(
        samplerate=SAMPLE_RATE,
        channels=CHANNELS,
        dtype=DTYPE,
        blocksize=CHUNK_SAMPLES,
        device=input_device,
        callback=audio_callback,
    ):
        while True:
            model = models[model_idx]
            config = _build_stt_config(model, use_vad_tuning=use_vad_tuning)
            try:
                async with client.aio.live.connect(model=model, config=config) as session:
                    backoff = 0.25
                    state.metrics.log("stt_connected", model=model)
                    sender = asyncio.create_task(_send_audio_loop(session, audio_q))
                    receiver = asyncio.create_task(_receive_transcripts_loop(session, state))
                    try:
                        done, pending = await asyncio.wait(
                            [sender, receiver],
                            return_when=asyncio.FIRST_EXCEPTION,
                        )
                        for task in pending:
                            task.cancel()
                        for task in done:
                            exc = task.exception()
                            if exc is not None:
                                raise exc
                    finally:
                        sender.cancel()
                        receiver.cancel()
                        with contextlib.suppress(asyncio.CancelledError):
                            await asyncio.gather(sender, receiver, return_exceptions=True)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                msg = str(exc)
                with contextlib.suppress(ValueError):
                    state.metrics.log("stt_error", model=model, error=msg[:200])
                # Fall back cleanly if a model rejects VAD tuning or isn't supported
                if use_vad_tuning and ("1007" in msg or "INVALID_ARGUMENT" in msg):
                    use_vad_tuning = False
                    continue
                if model_idx + 1 < len(models) and ("1007" in msg or "1008" in msg or "NOT_FOUND" in msg):
                    model_idx += 1
                    use_vad_tuning = True
                    continue
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2.0, 4.0)


async def run(
    state: SharedState,
    *,
    text_mode: Optional[bool] = None,
    stt_model: Optional[str] = None,
    input_device: Optional[Union[int, str]] = None,
) -> None:
    """Entry point required by CONTRACT.md: capture voice (or --text stdin)."""
    if text_mode is None:
        text_mode = os.getenv("LISTEN_TEXT_MODE") == "1"
    if text_mode:
        await _run_text_mode(state)
    else:
        await _run_voice_mode(state, stt_model=stt_model, input_device=input_device)


async def _cli_main() -> None:
    parser = argparse.ArgumentParser(description="Streaming microphone listener (Gemini Live STT)")
    parser.add_argument("--text", action="store_true", help="read typed instructions from stdin")
    parser.add_argument("--model", help="override STT Live model name")
    parser.add_argument("--device", help="sounddevice input device index or name")
    parser.add_argument("--timeout", type=float, default=None, help="stop after N seconds")
    args = parser.parse_args()

    import tempfile
    from agent.contracts import Metrics

    load_dotenv()
    device: Optional[Union[int, str]] = args.device
    if device is not None and device.isdigit():
        device = int(device)

    state = SharedState(metrics=Metrics(run="listen_cli", log_dir=tempfile.gettempdir()))

    async def print_intents() -> None:
        seen = 0
        while True:
            intent = await state.intent.get_newer(seen)
            seen = state.intent.seq
            print(f"[intent v{intent.version} final={intent.final}] {intent.text}")

    printer = asyncio.create_task(print_intents())
    try:
        coro = run(state, text_mode=args.text, stt_model=args.model, input_device=device)
        if args.timeout is not None:
            await asyncio.wait_for(coro, timeout=args.timeout)
        else:
            await coro
    except (asyncio.TimeoutError, KeyboardInterrupt):
        pass
    finally:
        printer.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await printer
        state.metrics.close()


if __name__ == "__main__":
    asyncio.run(_cli_main())
