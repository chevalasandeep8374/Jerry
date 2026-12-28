"""Listen loop: stream 16 kHz mono PCM mic audio into Gemini Live STT + local VAD.

Local VAD (webrtcvad with RMS fallback) detects the last voiced audio chunk
("audio_end") and triggers "speech_end" after a short 220 ms hangover instead of
waiting ~700 ms for server STT end-of-speech. Once the partial transcript is
stable, listen.py marks the Intent final=True immediately and only cancels/redoes
if the server's later final transcript differs in meaning.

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
from dataclasses import dataclass, field
from typing import Callable, Optional, Union

import numpy as np
from dotenv import load_dotenv
from google import genai
from google.genai import types

from agent.brain._text import (
    DEFAULT_WAKE_PHRASES,
    differs_in_meaning as _differs_in_meaning,
    extract_wake_command,
    looks_complete_instruction as _looks_actionable_partial,
    normalize_words as _normalize_words,
    split_sentences as _split_sentences,
    strip_finished_sentences as _strip_finished_sentences,
    strip_leftover_prefix as _strip_leftover_prefix,
)
from agent.contracts import Intent, SharedState, new_version, now

SAMPLE_RATE = 16_000
CHANNELS = 1
DTYPE = "int16"
CHUNK_MS = 60
CHUNK_SAMPLES = SAMPLE_RATE * CHUNK_MS // 1000  # 960 samples = 1920 bytes
# Chunks waiting to be sent (60 ms each). agent/core/assistant.py raises it: after "Hey Jerry"
# listen first gets the audio recorded while it was connecting.
AUDIO_QUEUE_CHUNKS = 32
VAD_FRAME_MS = 20
VAD_FRAME_BYTES = (SAMPLE_RATE * VAD_FRAME_MS // 1000) * 2  # 640 bytes

VAD_AGGRESSIVENESS = int(os.getenv("VAD_AGGRESSIVENESS", "3"))
LOCAL_VAD_HANGOVER_MS = float(os.getenv("LOCAL_VAD_HANGOVER_MS", "160"))
PARTIAL_STABLE_MS = float(os.getenv("PARTIAL_STABLE_MS", "150"))
MAX_EARLY_FINAL_WAIT_MS = float(os.getenv("MAX_EARLY_FINAL_WAIT_MS", "50"))
INCOMPLETE_PAUSE_GRACE_MS = float(os.getenv("INCOMPLETE_PAUSE_GRACE_MS", "700"))
WAKE_ARM_WINDOW_S = float(os.getenv("WAKE_ARM_WINDOW_S", "5.0"))
RMS_SPEECH_THRESHOLD = float(os.getenv("RMS_SPEECH_THRESHOLD", "500"))
VAD_MIN_RMS = float(os.getenv("VAD_MIN_RMS", "90"))
ACTIVATION = os.getenv("ACTIVATION", "wake").strip().lower() or "wake"
PTT_KEY = os.getenv("PTT_KEY", "ctrl_r").strip().lower() or "ctrl_r"
STT_LANGUAGE_CODES = [c.strip() for c in os.getenv("STT_LANGUAGE_CODES", "en-IN,en-US").split(",") if c.strip()]
if os.getenv("TELUGU", "1") == "1" and "te-IN" not in STT_LANGUAGE_CODES:
    STT_LANGUAGE_CODES.append("te-IN")  # Telugu commands too (agent/core/telugu.py translates them)
STT_CUSTOM_VOCABULARY = [
    w.strip()
    for w in os.getenv("STT_CUSTOM_VOCABULARY", "Agent,Hey Agent,OK Agent,Okay Agent").split(",")
    if w.strip()
]
STT_CONNECT_TIMEOUT_S = float(os.getenv("STT_CONNECT_TIMEOUT_S", "5.0"))
STT_SEND_TIMEOUT_S = float(os.getenv("STT_SEND_TIMEOUT_S", "3.0"))


def _normalize_activation(mode: Optional[str]) -> str:
    chosen = (ACTIVATION if mode is None else mode).strip().lower() or "wake"
    if chosen not in ("wake", "ptt", "always"):
        raise ValueError(f"Unsupported ACTIVATION={chosen!r}; expected wake, ptt, or always")
    return chosen


def _parse_wake_phrases() -> tuple[str, ...]:
    raw = os.getenv("WAKE_WORDS", "").strip()
    if not raw:
        return DEFAULT_WAKE_PHRASES
    phrases = tuple(p.strip().lower() for p in raw.split(",") if p.strip())
    return phrases or DEFAULT_WAKE_PHRASES

DEFAULT_STT_MODELS = (
    "gemini-transcribe-live-1",
    "gemini-3.5-transcribe-live",
)


def _next_version(state: SharedState) -> int:
    current = state.intent.get()
    return new_version((current.version if current is not None else 0) + 1)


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


class _LocalVad:
    """Lightweight frame-level speech detector using webrtcvad (with RMS fallback)."""

    def __init__(self, aggressiveness: int = VAD_AGGRESSIVENESS) -> None:
        self._vad = None
        try:
            import webrtcvad
            self._vad = webrtcvad.Vad(min(max(aggressiveness, 0), 3))
        except Exception:
            self._vad = None
        self._voiced_run = 0
        self.in_speech = False
        self.last_voiced_ts: float = 0.0

    def _is_frame_voiced(self, frame_bytes: bytes) -> bool:
        samples = np.frombuffer(frame_bytes, dtype=np.int16).astype(np.float32)
        if samples.size == 0:
            return False
        rms = float(np.sqrt(np.mean(samples * samples)))
        if self._vad is not None and len(frame_bytes) == VAD_FRAME_BYTES:
            return bool(self._vad.is_speech(frame_bytes, SAMPLE_RATE)) and rms >= VAD_MIN_RMS
        return rms > RMS_SPEECH_THRESHOLD

    def process_chunk(self, chunk_ts: float, pcm: bytes) -> tuple[bool, bool, bool, float]:
        """Inspect 20 ms subframes; return (started_now, chunk_voiced, in_speech, last_voiced_ts)."""
        started_now = False
        chunk_voiced = False
        n_frames = max(1, len(pcm) // VAD_FRAME_BYTES)
        for i in range(n_frames):
            sub = pcm[i * VAD_FRAME_BYTES : (i + 1) * VAD_FRAME_BYTES]
            if len(sub) < VAD_FRAME_BYTES:
                break
            # Audio chunk timestamp is when the chunk finished capturing.
            frame_ts = chunk_ts - (n_frames - 1 - i) * (VAD_FRAME_MS / 1000.0)
            if self._is_frame_voiced(sub):
                chunk_voiced = True
                self._voiced_run += 1
                self.last_voiced_ts = max(self.last_voiced_ts, frame_ts)
                if not self.in_speech and self._voiced_run >= 2:  # >= 40 ms speech filters clicks
                    self.in_speech = True
                    started_now = True
            else:
                self._voiced_run = 0
        return started_now, chunk_voiced, self.in_speech, self.last_voiced_ts

    def end_speech(self) -> None:
        self.in_speech = False
        self._voiced_run = 0


@dataclass
class _TranscriptCoordinator:
    """Coordinates local VAD hangover, activation gating, early finalization, and STT checks."""

    state: SharedState
    loop: asyncio.AbstractEventLoop
    hangover_s: float = LOCAL_VAD_HANGOVER_MS / 1000.0
    stable_s: float = PARTIAL_STABLE_MS / 1000.0
    max_wait_s: float = MAX_EARLY_FINAL_WAIT_MS / 1000.0
    pause_grace_s: float = INCOMPLETE_PAUSE_GRACE_MS / 1000.0
    wake_arm_window_s: float = WAKE_ARM_WINDOW_S
    activation: str = field(default_factory=lambda: _normalize_activation(None))
    wake_phrases: tuple[str, ...] = field(default_factory=_parse_wake_phrases)
    ptt_active: Optional[Callable[[], bool]] = None

    version: int = 0
    utterance_id: int = 0
    last_text: str = ""
    last_final: bool = False
    last_emitted_utt: int = -1
    utterance_interim: str = ""
    last_interim_ts: float = 0.0
    utterance_final_chunks: list[str] = field(default_factory=list)

    last_voiced_ts: float = 0.0
    local_vad_ended_utt: int = -1
    local_vad_ended_ts: float = 0.0
    audio_end_logged_utt: int = -1
    speech_end_logged_utt: int = -1
    utterance_closed_utt: int = -1
    server_vad_ended_utt: int = -1
    ignored_logged_utt: int = -1
    early_final_utt: int = -1
    early_final_text: str = ""
    vad_in_speech: bool = False
    ptt_used_in_utt: bool = False
    wake_armed_until: float = 0.0
    utterance_wake_armed: bool = False
    prev_utterance_texts: list[tuple[int, str, float]] = field(default_factory=list)
    unfinalized_closed: Optional[tuple[int, str, float]] = None

    hangover_handle: Optional[asyncio.TimerHandle] = None
    stability_handle: Optional[asyncio.TimerHandle] = None
    pause_grace_handle: Optional[asyncio.TimerHandle] = None
    disarm_handle: Optional[asyncio.TimerHandle] = None

    def __post_init__(self) -> None:
        self.activation = _normalize_activation(self.activation)
        self.version = _next_version(self.state) - 1

    def cancel_timers(self) -> None:
        for h in (self.hangover_handle, self.stability_handle, self.pause_grace_handle, self.disarm_handle):
            if h is not None:
                h.cancel()
        self.hangover_handle = None
        self.stability_handle = None
        self.pause_grace_handle = None
        self.disarm_handle = None

    def _record_prev_utterance(self, utt_id: int, raw_text: str, cmd_text: Optional[str] = None) -> None:
        """Remember recent finished/ignored sentences so cumulative STT starts fresh afterwards."""
        ts = now()
        parts: list[str] = []
        for txt in (raw_text, cmd_text or ""):
            t = txt.strip()
            if not t:
                continue
            parts.append(t)
            for s in _split_sentences(t):
                if s != t:
                    parts.append(s)
        for t in parts:
            if _normalize_words(t):
                self.prev_utterance_texts = [
                    (uid, s, prev_ts) for uid, s, prev_ts in self.prev_utterance_texts if s != t
                ]
                self.prev_utterance_texts.append((utt_id, t, ts))
        if len(self.prev_utterance_texts) > 16:
            self.prev_utterance_texts = self.prev_utterance_texts[-16:]

    def _clean_leftovers(self, raw_text: str, now_ts: Optional[float] = None) -> str:
        ts = now() if now_ts is None else now_ts
        # Once the active utterance has closed (utterance_closed_utt == utterance_id),
        # its finished sentence(s) must also be stripped before starting the next text.
        cutoff_uid = (
            self.utterance_id
            if self.utterance_closed_utt == self.utterance_id
            else self.utterance_id - 1
        )
        # Never let an older recorded FRAGMENT strip words the open utterance already began with
        # (e.g. prior utterance "Open" eating the start of "Open" -> "Open Chrome."). A complete
        # earlier command ("Open Chrome.") is a real leftover and must still be stripped.
        active_w = (
            _normalize_words(self.utterance_interim)
            if self.utterance_closed_utt != self.utterance_id and self.utterance_interim
            else []
        )
        prevs: list[tuple[str, float]] = []
        for uid, s, prev_ts in self.prev_utterance_texts:
            if uid > cutoff_uid:
                continue
            if active_w:
                sw = _normalize_words(s)
                if (
                    sw
                    and len(active_w) >= len(sw)
                    and active_w[: len(sw)] == sw
                    and not _looks_actionable_partial(s)
                ):
                    continue
            prevs.append((s, prev_ts))
        return _strip_finished_sentences(raw_text, prevs, ts)

    def reset_on_reconnect(self) -> None:
        """Close any half-open utterance state when STT reconnects so speech starts fresh."""
        self.cancel_timers()
        self.vad_in_speech = False
        self.ptt_used_in_utt = False
        if self.utterance_id > 0:
            partial = self.utterance_interim.strip() or " ".join(self.utterance_final_chunks).strip()
            if partial and self.utterance_closed_utt != self.utterance_id:
                self._record_prev_utterance(self.utterance_id, partial)
            self.utterance_closed_utt = self.utterance_id
            self.server_vad_ended_utt = self.utterance_id
        self.utterance_interim = ""
        self.last_interim_ts = 0.0
        self.utterance_final_chunks.clear()

    def _disarm_wake(self, utt_id: Optional[int] = None, *, keep_current_utterance: bool = False) -> None:
        if utt_id is not None and now() < self.wake_armed_until - 0.01:
            return
        self.wake_armed_until = 0.0
        if not keep_current_utterance:
            self.utterance_wake_armed = False
        if self.disarm_handle is not None:
            self.disarm_handle.cancel()
            self.disarm_handle = None

    def _arm_wake(self, utt_id: int, raw_text: str, ended_ts: float) -> None:
        """Keep wake listening armed for ~5 s after standalone 'Agent'."""
        self.utterance_closed_utt = utt_id
        self._record_prev_utterance(utt_id, raw_text)
        base = ended_ts if ended_ts > 0 else now()
        self.wake_armed_until = max(self.wake_armed_until, base + self.wake_arm_window_s)
        delay = max(0.05, self.wake_armed_until - now())
        if self.disarm_handle is not None:
            self.disarm_handle.cancel()
        self.disarm_handle = self.loop.call_later(delay, self._on_wake_window_expired, utt_id)
        if self.speech_end_logged_utt != utt_id:
            self.unfinalized_closed = (utt_id, raw_text, now())
        with contextlib.suppress(ValueError):
            self.state.metrics.log(
                "wake_armed",
                window_s=round(self.wake_arm_window_s, 2),
                text=raw_text,
                utterance_id=utt_id,
            )

    def _on_wake_window_expired(self, utt_id: int) -> None:
        self.disarm_handle = None
        if now() < self.wake_armed_until - 0.01:
            return
        # Disarm only future utterances; keep utterance_wake_armed intact if a command
        # already began speaking before the 5 s window expired.
        self.wake_armed_until = 0.0
        with contextlib.suppress(ValueError):
            self.state.metrics.log("wake_disarmed", utterance_id=utt_id)

    def _apply_activation(
        self, raw_text: str, *, clean_leftovers: bool = True
    ) -> tuple[Optional[str], Optional[str], str]:
        """Strip leftover previous text, gate/strip by ACTIVATION -> (cmd, reason, cleaned_raw)."""
        cleaned = self._clean_leftovers(raw_text) if clean_leftovers else raw_text.strip()
        if not cleaned:
            return None, "empty", ""
        if self.activation == "always":
            return cleaned, None, cleaned
        if self.activation == "ptt":
            held = self.ptt_used_in_utt or (self.ptt_active is not None and bool(self.ptt_active()))
            if not held:
                return None, "ptt_not_held", cleaned
            return cleaned, None, cleaned
        stripped = extract_wake_command(cleaned, self.wake_phrases)
        if stripped is not None:
            return stripped, None, cleaned
        # If multiple sentences arrived in one chunk after a skipped/casual lead sentence,
        # start at the first sentence that explicitly opens with a wake phrase.
        sents = _split_sentences(cleaned)
        if len(sents) >= 2:
            for idx, sent in enumerate(sents[1:], start=1):
                sub = extract_wake_command(sent, self.wake_phrases)
                if sub is not None:
                    rem = " ".join([sub, *sents[idx + 1 :]]).strip() if sub else ""
                    tail = " ".join(sents[idx:]).strip()
                    return rem, None, tail
        if self.utterance_wake_armed or now() <= self.wake_armed_until:
            self.utterance_wake_armed = True
            return cleaned, None, cleaned
        return None, "no_wake_word", cleaned

    def _finish_ignored(self, utt_id: int, raw_text: str, reason: str) -> None:
        self.utterance_closed_utt = utt_id
        self._record_prev_utterance(utt_id, raw_text)
        if self.early_final_utt != utt_id and raw_text:
            self.unfinalized_closed = (utt_id, raw_text, now())
        if self.ignored_logged_utt != utt_id and raw_text:
            with contextlib.suppress(ValueError):
                self.state.metrics.log(
                    "speech_ignored",
                    reason=reason,
                    activation=self.activation,
                    text=raw_text,
                    utterance_id=utt_id,
                )
            self.ignored_logged_utt = utt_id

    def _emit_end_events(self, utt_id: int, source: str, text: str) -> None:
        self.utterance_closed_utt = utt_id
        # Clear global arm window for future utterances while keeping utterance_wake_armed
        # intact so _try_early_finalize and on_server_final can still finalize utt_id cleanly.
        self._disarm_wake(keep_current_utterance=True)
        self._record_prev_utterance(utt_id, self.utterance_interim.strip() or text, text)
        if source == "local_vad":
            self.unfinalized_closed = (utt_id, self.utterance_interim.strip() or text, now())
        if self.audio_end_logged_utt != utt_id and (self.last_voiced_ts > 0 or source == "server_vad"):
            ts = self.last_voiced_ts if self.last_voiced_ts > 0 else now()
            with contextlib.suppress(ValueError):
                self.state.metrics.log_at(ts, "audio_end", source=source, utterance_id=utt_id)
            self.audio_end_logged_utt = utt_id
        if self.speech_end_logged_utt != utt_id:
            with contextlib.suppress(ValueError):
                self.state.metrics.log(
                    "speech_end",
                    source=source,
                    text=text,
                    intent_version=max(self.version, 0),
                )
            self.speech_end_logged_utt = utt_id

    def _emit(self, text: str, final: bool) -> None:
        cleaned = text.strip()
        if not cleaned:
            return
        if (
            cleaned == self.last_text
            and self.last_emitted_utt == self.utterance_id
            and (not final or self.last_final)
        ):
            return
        self.version = max(self.version + 1, _next_version(self.state))
        _publish_intent(self.state, text=cleaned, final=final, version=self.version)
        self.last_text = cleaned
        self.last_final = final
        self.last_emitted_utt = self.utterance_id

    def _begin_utterance(self) -> None:
        # Cancel any pending incomplete-pause timers so resumed speech merges seamlessly.
        if self.pause_grace_handle is not None:
            self.pause_grace_handle.cancel()
            self.pause_grace_handle = None
        if self.stability_handle is not None and self.utterance_closed_utt != self.utterance_id:
            self.stability_handle.cancel()
            self.stability_handle = None
        if self.local_vad_ended_utt == self.utterance_id and self.utterance_closed_utt != self.utterance_id:
            self.local_vad_ended_utt = -1
            # If user paused right after saying only "Agent," and resumed within grace, keep armed.
            if self.activation == "wake" and extract_wake_command(self._clean_leftovers(self.utterance_interim), self.wake_phrases) == "":
                self.utterance_wake_armed = True

        if self.utterance_id == 0 or self.utterance_closed_utt == self.utterance_id:
            if self.stability_handle is not None:
                self.stability_handle.cancel()
                self.stability_handle = None
            self.utterance_id += 1
            with contextlib.suppress(ValueError):  # approval.py: an answer begun before its question is none
                self.state.metrics.log("speech_start", utterance_id=self.utterance_id)
            self.utterance_interim = ""
            self.last_interim_ts = 0.0
            self.utterance_final_chunks.clear()
            self.early_final_text = ""
            self.ptt_used_in_utt = bool(self.ptt_active and self.ptt_active())
            self.utterance_wake_armed = (self.activation == "wake" and now() <= self.wake_armed_until)

    def on_vad_activity(
        self,
        started_now: bool,
        chunk_voiced: bool,
        in_speech: bool,
        last_voiced_ts: float,
        vad: _LocalVad,
    ) -> None:
        self.vad_in_speech = in_speech
        if started_now or (
            chunk_voiced
            and (
                self.utterance_id == 0
                or self.utterance_closed_utt == self.utterance_id
                or self.pause_grace_handle is not None
            )
        ):
            self._begin_utterance()
        if in_speech and self.ptt_active is not None and self.ptt_active():
            self.ptt_used_in_utt = True
        if not in_speech or not chunk_voiced:
            return
        self.last_voiced_ts = last_voiced_ts
        if self.hangover_handle is not None:
            self.hangover_handle.cancel()
        # Measure hangover strictly from last_voiced_ts; never reset on silent chunks.
        elapsed = max(0.0, min(self.hangover_s, now() - last_voiced_ts))
        remaining = max(0.02, self.hangover_s - elapsed)
        utt = self.utterance_id
        self.hangover_handle = self.loop.call_later(remaining, self._on_local_vad_end, utt, vad)

    def _on_local_vad_end(self, utt_id: int, vad: _LocalVad) -> None:
        if utt_id != self.utterance_id or self.utterance_closed_utt == utt_id:
            return
        vad.end_speech()
        self.vad_in_speech = False
        self.local_vad_ended_utt = utt_id
        self.local_vad_ended_ts = now()

        raw_text = self.utterance_interim.strip()
        if raw_text:
            cmd_text, ignore_reason, cleaned_raw = self._apply_activation(raw_text)
            if ignore_reason is not None:
                self._finish_ignored(utt_id, cleaned_raw, ignore_reason)
                return
            if cmd_text and _looks_actionable_partial(cmd_text):
                self._emit_end_events(utt_id, "local_vad", cmd_text)
                self._try_early_finalize(utt_id)
                return

        # Empty STT, wake-only ("Agent,"), or half-sentence ("click the green"):
        # hold pause_grace_s for continuation or completion before arming wake / closing.
        if self.pause_grace_handle is not None:
            self.pause_grace_handle.cancel()
        self.pause_grace_handle = self.loop.call_later(
            self.pause_grace_s, self._on_pause_grace_expired, utt_id
        )

    def _on_pause_grace_expired(self, utt_id: int) -> None:
        self.pause_grace_handle = None
        if utt_id != self.utterance_id or self.utterance_closed_utt == utt_id:
            return
        raw_text = self.utterance_interim.strip() or " ".join(self.utterance_final_chunks).strip()
        if not raw_text:
            self._finish_ignored(utt_id, "", "empty")
            return
        cmd_text, ignore_reason, cleaned_raw = self._apply_activation(raw_text)
        if ignore_reason is not None:
            self._finish_ignored(utt_id, cleaned_raw, ignore_reason)
            return
        if cmd_text == "":
            # Standalone wake word ("Agent"): arm ~5 s window for the next sentence!
            self._arm_wake(utt_id, cleaned_raw, self.local_vad_ended_ts)
            return
        self._emit_end_events(utt_id, "local_vad", cmd_text)
        if self.early_final_utt != utt_id:
            self._emit(cmd_text, final=True)
            self.early_final_utt = utt_id
            self.early_final_text = cmd_text

    def _try_early_finalize(self, utt_id: int) -> None:
        if utt_id != self.utterance_id or self.early_final_utt == utt_id:
            return
        if self.stability_handle is not None:
            self.stability_handle.cancel()
            self.stability_handle = None

        raw_text = self.utterance_interim.strip()
        cmd_text, ignore_reason, _ = self._apply_activation(raw_text, clean_leftovers=False)
        if ignore_reason is not None or not cmd_text or not _looks_actionable_partial(cmd_text):
            return
        elapsed_since_end = now() - self.local_vad_ended_ts
        since_interim = now() - self.last_interim_ts
        if since_interim >= self.stable_s or elapsed_since_end >= self.max_wait_s:
            self._emit_end_events(utt_id, "local_vad", cmd_text)
            self._emit(cmd_text, final=True)
            self.early_final_utt = utt_id
            self.early_final_text = cmd_text
            return

        wait = min(self.stable_s - since_interim, max(0.0, self.max_wait_s - elapsed_since_end))
        self.stability_handle = self.loop.call_later(wait, self._try_early_finalize, utt_id)

    def on_server_vad_start(self) -> None:
        # Ignore delayed server ACTIVITY_START belonging to the utterance we just local-VAD-ended,
        # but advance to a new utterance once the previous server-VAD turn has ended.
        if self.utterance_id == 0 or self.server_vad_ended_utt == self.utterance_id:
            self._begin_utterance()

    def on_interim(self, text: str) -> None:
        cur_ts = now()
        cleaned = self._clean_leftovers(text, cur_ts)
        if not cleaned:
            return
        if self.utterance_id == 0 or self.utterance_closed_utt == self.utterance_id:
            if (
                self.early_final_utt == self.utterance_id
                and not _differs_in_meaning(self.early_final_text, cleaned)
                and (cur_ts - self.local_vad_ended_ts) <= 1.2
            ):
                return
            self._begin_utterance()
        if self.utterance_final_chunks:
            prefix = " ".join(self.utterance_final_chunks).strip()
            if prefix and not cleaned.lower().startswith(prefix.lower()):
                cleaned = f"{prefix} {cleaned}".strip()
        if cleaned != self.utterance_interim:
            self.utterance_interim = cleaned
            self.last_interim_ts = now()

        cmd_text, ignore_reason, _ = self._apply_activation(cleaned)
        if ignore_reason is not None or not cmd_text:
            return

        utt = self.utterance_id
        if self.local_vad_ended_utt == utt and self.early_final_utt != utt:
            if _looks_actionable_partial(cmd_text):
                if self.pause_grace_handle is not None:
                    self.pause_grace_handle.cancel()
                    self.pause_grace_handle = None
                self._emit_end_events(utt, "local_vad", cmd_text)
                self._try_early_finalize(utt)
            else:
                self._emit(cmd_text, final=False)
        elif self.early_final_utt != utt:
            self._emit(cmd_text, final=False)

    def on_server_final(self, chunk_text: str) -> None:
        raw_chunk = chunk_text.strip()
        if not raw_chunk:
            return
        if self.utterance_id == 0:
            self._begin_utterance()

        cur_ts = now()
        resolving_early_utt = False
        # Catch delayed final chunk belonging to the just-closed previous utterance so it
        # never prepends leftover words onto a new utterance's check, while preserving
        # intent_corrected when server meaning differs or splitting multi-sentence continuations.
        if self.unfinalized_closed is not None:
            closed_id, closed_raw, closed_ts = self.unfinalized_closed
            sents = _split_sentences(raw_chunk)
            if self.utterance_id == closed_id:
                self.unfinalized_closed = None
                if len(sents) >= 2:
                    self._record_prev_utterance(closed_id, sents[0])
                    raw_chunk = " ".join(sents[1:]).strip()
                    if not raw_chunk:
                        return
                else:
                    resolving_early_utt = True
            elif (
                self.utterance_id > closed_id
                and not self.utterance_interim
                and (cur_ts - closed_ts) < 1.2
            ):
                cw = _normalize_words(closed_raw)
                nw = _normalize_words(raw_chunk)
                if len(sents) >= 2 and cw and nw[: len(cw)] == cw:
                    self.unfinalized_closed = None
                    self._record_prev_utterance(closed_id, sents[0])
                    raw_chunk = " ".join(sents[1:]).strip()
                    if not raw_chunk:
                        return
                elif nw and cw and (nw[: len(cw)] == cw or cw[: len(nw)] == nw or len(nw) <= len(cw) + 2):
                    self.unfinalized_closed = None
                    self._record_prev_utterance(closed_id, raw_chunk)
                    return

        if resolving_early_utt:
            chunk = raw_chunk
            self.utterance_final_chunks.clear()
        else:
            chunk = self._clean_leftovers(raw_chunk, cur_ts)
            if not chunk:
                return
            if self.utterance_closed_utt == self.utterance_id:
                self._begin_utterance()
        self.utterance_final_chunks.append(chunk)
        full_final = " ".join(self.utterance_final_chunks).strip()
        utt = self.utterance_id

        cmd_text, ignore_reason, cleaned_final = self._apply_activation(
            full_final, clean_leftovers=False
        )
        if ignore_reason is not None:
            if self.early_final_utt != utt:
                if self.pause_grace_handle is not None:
                    self.pause_grace_handle.cancel()
                    self.pause_grace_handle = None
                if self.stability_handle is not None:
                    self.stability_handle.cancel()
                    self.stability_handle = None
                self._finish_ignored(utt, cleaned_final, ignore_reason)
            return

        if cmd_text == "":
            # Standalone wake word ("Agent") in server final: arm ~5 s window if pause already
            # finished or if we aren't actively speaking inside pause grace.
            if self.pause_grace_handle is not None and not self.vad_in_speech:
                self.pause_grace_handle.cancel()
                self.pause_grace_handle = None
                self._arm_wake(utt, cleaned_final, self.local_vad_ended_ts or now())
            elif not self.vad_in_speech and self.pause_grace_handle is None:
                self._arm_wake(utt, cleaned_final, self.last_voiced_ts or now())
            else:
                if not self.utterance_interim or len(cleaned_final) >= len(self.utterance_interim):
                    self.utterance_interim = cleaned_final
                    self.last_interim_ts = now()
            return

        # If this server chunk arrived mid-pause on an incomplete phrase while the user is still
        # speaking or within the incomplete pause window, hold it so resumption merges cleanly.
        if (
            self.speech_end_logged_utt != utt
            and not _looks_actionable_partial(cmd_text)
            and (self.vad_in_speech or self.pause_grace_handle is not None)
        ):
            self.utterance_interim = cleaned_final
            self.last_interim_ts = now()
            self._emit(cmd_text, final=False)
            return

        if self.pause_grace_handle is not None:
            self.pause_grace_handle.cancel()
            self.pause_grace_handle = None
        if self.stability_handle is not None:
            self.stability_handle.cancel()
            self.stability_handle = None

        self._emit_end_events(utt, "server_vad", cmd_text)

        if self.early_final_utt == utt:
            self._record_prev_utterance(utt, cleaned_final, cmd_text)
            if _differs_in_meaning(self.early_final_text, cmd_text):
                prev_version = self.version
                self._emit(cmd_text, final=True)
                with contextlib.suppress(ValueError):
                    self.state.metrics.log(
                        "intent_corrected",
                        early_text=self.early_final_text,
                        final_text=cmd_text,
                        previous_version=prev_version,
                        version=self.version,
                    )
            else:
                self.last_text = cmd_text
                self.last_final = True
            return

        self._emit(cmd_text, final=True)

    def on_server_vad_end(self) -> None:
        utt = self.utterance_id
        self.server_vad_ended_utt = utt
        if self.utterance_closed_utt == utt:
            return
        raw_final = " ".join(self.utterance_final_chunks).strip() or self.utterance_interim.strip()
        cmd_text, ignore_reason, cleaned_raw = self._apply_activation(raw_final)
        if ignore_reason is not None:
            if self.vad_in_speech or self.pause_grace_handle is not None:
                return
            self._finish_ignored(utt, cleaned_raw, ignore_reason)
            return
        if cmd_text == "":
            if self.vad_in_speech or self.pause_grace_handle is not None:
                return
            self._arm_wake(utt, cleaned_raw, self.last_voiced_ts or now())
            return
        if (
            not _looks_actionable_partial(cmd_text)
            and (self.vad_in_speech or self.pause_grace_handle is not None)
        ):
            return
        if not self.last_final:
            self._emit(cmd_text, final=True)
        self._emit_end_events(utt, "server_vad", cmd_text)


def _build_stt_config(
    model: str,
    use_vad_tuning: bool = True,
    vocab_mode: str = "custom_vocabulary",
    use_language: bool = True,
) -> types.LiveConnectConfig:
    """Build LiveConnectConfig for lowest-latency English streaming transcription."""
    modalities = ["TEXT"] if "transcribe" in model else ["AUDIO"]
    tx_kwargs: dict = {}
    if use_language and STT_LANGUAGE_CODES:
        tx_kwargs["language_codes"] = STT_LANGUAGE_CODES
    if STT_CUSTOM_VOCABULARY:
        if vocab_mode == "custom_vocabulary":
            tx_kwargs["custom_vocabulary"] = STT_CUSTOM_VOCABULARY
        elif vocab_mode == "adaptation_phrases":
            tx_kwargs["adaptation_phrases"] = STT_CUSTOM_VOCABULARY
    kwargs: dict = {
        "response_modalities": modalities,
        "input_audio_transcription": types.AudioTranscriptionConfig(**tx_kwargs),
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
        if line == "":
            break
        text = line.strip()
        if not text:
            continue
        version = max(version + 1, _next_version(state))
        state.metrics.log("speech_end", source="text", text=text, intent_version=version)
        _publish_intent(state, text=text, final=True, version=version)


def _enqueue_audio(audio_q: asyncio.Queue[tuple[float, bytes]], item: tuple[float, bytes]) -> None:
    """Push (capture_ts, pcm_bytes) chunk, dropping oldest if backpressured."""
    if audio_q.full():
        with contextlib.suppress(asyncio.QueueEmpty):
            audio_q.get_nowait()
    with contextlib.suppress(asyncio.QueueFull):
        audio_q.put_nowait(item)


async def _send_audio_loop(
    session,
    audio_q: asyncio.Queue[tuple[float, bytes]],
    vad: Optional[_LocalVad] = None,
    coord: Optional[_TranscriptCoordinator] = None,
) -> None:
    """Run local VAD on captured chunks and stream PCM into Gemini Live STT."""
    mime = f"audio/pcm;rate={SAMPLE_RATE}"
    while True:
        item = await audio_q.get()
        chunk_ts, pcm = item if isinstance(item, tuple) else (now(), item)
        if vad is not None and coord is not None:
            started_now, chunk_voiced, in_speech, last_voiced_ts = vad.process_chunk(chunk_ts, pcm)
            coord.on_vad_activity(started_now, chunk_voiced, in_speech, last_voiced_ts, vad)
        await asyncio.wait_for(
            session.send_realtime_input(
                audio=types.Blob(data=pcm, mime_type=mime)
            ),
            timeout=STT_SEND_TIMEOUT_S,
        )


async def _receive_transcripts_loop(
    session,
    state: SharedState,
    coord: Optional[_TranscriptCoordinator] = None,
) -> None:
    """Read Gemini Live STT events and feed them into the transcript coordinator."""
    if coord is None:
        coord = _TranscriptCoordinator(state=state, loop=asyncio.get_running_loop())

    while True:
        got_any = False
        async for msg in session.receive():
            got_any = True
            vad_start = False
            vad_end = False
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
                coord.on_server_vad_start()

            sc = msg.server_content
            if sc is not None:
                if sc.interim_input_transcription and sc.interim_input_transcription.text:
                    coord.on_interim(sc.interim_input_transcription.text)
                if sc.input_transcription and sc.input_transcription.text:
                    coord.on_server_final(sc.input_transcription.text)

            if vad_end:
                coord.on_server_vad_end()
            if getattr(msg, "go_away", None) is not None:
                with contextlib.suppress(ValueError):
                    state.metrics.log("stt_go_away")
                return
        if not got_any:
            return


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


def _start_ptt_listener(key_name: str, state: SharedState) -> tuple[Callable[[], bool], Callable[[], None]]:
    """Monitor PTT key hold via pynput; returns (is_held_fn, stop_fn)."""
    held = False
    listener = None
    target = key_name.strip().lower()

    def matches(key) -> bool:
        kname = getattr(key, "name", None)
        if kname and kname.lower() == target:
            return True
        kchar = getattr(key, "char", None)
        return bool(kchar and kchar.lower() == target)

    try:
        from pynput import keyboard

        def on_press(key) -> None:
            nonlocal held
            if matches(key):
                held = True

        def on_release(key) -> None:
            nonlocal held
            if matches(key):
                held = False

        listener = keyboard.Listener(on_press=on_press, on_release=on_release)
        listener.daemon = True
        listener.start()
    except Exception as exc:
        with contextlib.suppress(ValueError):
            state.metrics.log("ptt_unavailable", key=target, error=str(exc)[:160])

    def stop() -> None:
        if listener is not None:
            with contextlib.suppress(Exception):
                listener.stop()

    return (lambda: held), stop


async def _run_voice_mode(
    state: SharedState,
    stt_model: Optional[str] = None,
    input_device: Optional[Union[int, str]] = None,
    activation: Optional[str] = None,
    ptt_active: Optional[Callable[[], bool]] = None,
) -> None:
    """Capture 16 kHz mono PCM mic chunks, run local VAD, and stream to Gemini Live STT."""
    import sounddevice as sd

    load_dotenv()
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or api_key == "your_key_here":
        raise RuntimeError("GEMINI_API_KEY is missing or placeholder in environment/.env")

    mode = _normalize_activation(activation)
    stop_ptt = lambda: None
    if mode == "ptt" and ptt_active is None:
        ptt_active, stop_ptt = _start_ptt_listener(PTT_KEY, state)

    def make_client():
        return _new_client(api_key)

    # Making a client takes ~2.5 s: never in the agent's loop. Made ahead (prepare), in a thread.
    client = await _take_client(api_key)
    loop = asyncio.get_running_loop()
    audio_q: asyncio.Queue[tuple[float, bytes]] = asyncio.Queue(maxsize=AUDIO_QUEUE_CHUNKS)
    vad = _LocalVad()
    coord = _TranscriptCoordinator(
        state=state,
        loop=loop,
        activation=mode,
        ptt_active=ptt_active,
    )

    def audio_callback(indata, frames, time_info, status) -> None:  # noqa: ARG001
        chunk_ts = now()
        pcm = bytes(indata)
        loop.call_soon_threadsafe(_enqueue_audio, audio_q, (chunk_ts, pcm))

    models = _candidate_stt_models(stt_model)
    model_idx = 0
    use_vad_tuning = True
    vocab_mode = "custom_vocabulary"
    use_language = True
    backoff = 0.25
    consecutive_errors = 0
    stream_cm = None

    def ensure_mic_open() -> None:
        nonlocal stream_cm
        if stream_cm is not None and not getattr(stream_cm, "active", True):
            with contextlib.suppress(Exception):
                stream_cm.__exit__(None, None, None)
            stream_cm = None
        if stream_cm is None:
            stream_cm = sd.InputStream(
                samplerate=SAMPLE_RATE,
                channels=CHANNELS,
                dtype=DTYPE,
                blocksize=CHUNK_SAMPLES,
                device=input_device,
                callback=audio_callback,
            )
            stream_cm.__enter__()

    try:
        while True:
            model = models[model_idx]
            config = _build_stt_config(
                model,
                use_vad_tuning=use_vad_tuning,
                vocab_mode=vocab_mode,
                use_language=use_language,
            )
            cm = client.aio.live.connect(model=model, config=config)
            entered = False
            try:
                session = await asyncio.wait_for(cm.__aenter__(), timeout=STT_CONNECT_TIMEOUT_S)
                entered = True
                backoff = 0.25
                consecutive_errors = 0
                state.metrics.log(
                    "stt_connected",
                    model=model,
                    language_codes=STT_LANGUAGE_CODES if use_language else [],
                    vocab_mode=vocab_mode,
                )
                # Flush any stale audio chunks and reset half-open utterance state
                # so speech always starts fresh after an STT reconnect.
                while not audio_q.empty():
                    with contextlib.suppress(asyncio.QueueEmpty):
                        audio_q.get_nowait()
                vad.end_speech()
                coord.reset_on_reconnect()
                # Open mic AFTER the first STT connection is ready so startup
                # handshake time never fills audio_q with pre-speech backlog.
                ensure_mic_open()
                sender = asyncio.create_task(_send_audio_loop(session, audio_q, vad=vad, coord=coord))
                receiver = asyncio.create_task(_receive_transcripts_loop(session, state, coord=coord))
                try:
                    done, pending = await asyncio.wait(
                        [sender, receiver],
                        return_when=asyncio.FIRST_COMPLETED,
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
                with contextlib.suppress(ValueError):
                    state.metrics.log("stt_reconnect", model=model, reason="stream_ended")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                msg = str(exc) or type(exc).__name__
                consecutive_errors += 1
                with contextlib.suppress(ValueError):
                    state.metrics.log(
                        "stt_error",
                        model=model,
                        error=msg[:200],
                        attempt=consecutive_errors,
                    )
                if use_vad_tuning and ("1007" in msg or "INVALID_ARGUMENT" in msg):
                    use_vad_tuning = False
                    continue
                if "1007" in msg or "INVALID_ARGUMENT" in msg:
                    if vocab_mode == "custom_vocabulary":
                        vocab_mode = "adaptation_phrases"
                        continue
                    if vocab_mode == "adaptation_phrases":
                        vocab_mode = "none"
                        continue
                    if use_language:
                        use_language = False
                        continue
                # Refresh the GenAI client after transport/timeout failures so stale
                # sockets or pools cannot strand subsequent reconnect attempts.
                with contextlib.suppress(Exception):
                    client = make_client()
                if len(models) > 1 and (
                    consecutive_errors >= 2
                    or "1007" in msg
                    or "1008" in msg
                    or "NOT_FOUND" in msg
                ):
                    model_idx = (model_idx + 1) % len(models)
                    use_vad_tuning = True
                    vocab_mode = "custom_vocabulary"
                    use_language = True
                    await asyncio.sleep(0.15)
                    continue
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2.0, 2.0)
            finally:
                if entered:
                    with contextlib.suppress(Exception, asyncio.TimeoutError):
                        await asyncio.wait_for(cm.__aexit__(None, None, None), timeout=2.0)
    finally:
        coord.cancel_timers()
        stop_ptt()
        if stream_cm is not None:
            with contextlib.suppress(Exception):
                stream_cm.__exit__(None, None, None)


_spare: Optional[asyncio.Future] = None  # a client made ahead, for the next listen run


def _new_client(api_key: str):
    return genai.Client(api_key=api_key, http_options={"api_version": "v1beta"})


def prepare(api_key: Optional[str] = None) -> None:
    """Make the next speech-to-text client now, in a thread (ACTIVATION=jerry starts listen on
    every wake; genai.Client() takes ~2.5 s). Call it inside the agent's loop."""
    global _spare
    load_dotenv()
    api_key = api_key or os.getenv("GEMINI_API_KEY", "").strip()
    _spare = asyncio.ensure_future(asyncio.to_thread(_new_client, api_key))


async def _take_client(api_key: str):
    """A fresh client for this run (a used one gave no transcripts in its second session)."""
    global _spare
    spare, _spare = _spare, None
    client = await spare if spare is not None else await asyncio.to_thread(_new_client, api_key)
    prepare(api_key)  # the next wake's
    return client


async def run(
    state: SharedState,
    *,
    text_mode: Optional[bool] = None,
    stt_model: Optional[str] = None,
    input_device: Optional[Union[int, str]] = None,
    activation: Optional[str] = None,
    ptt_active: Optional[Callable[[], bool]] = None,
) -> None:
    """Entry point required by CONTRACT.md: capture voice (or --text stdin)."""
    if text_mode is None:
        text_mode = os.getenv("LISTEN_TEXT_MODE") == "1"
    if text_mode:
        await _run_text_mode(state)
    else:
        await _run_voice_mode(
            state,
            stt_model=stt_model,
            input_device=input_device,
            activation=activation,
            ptt_active=ptt_active,
        )


async def _cli_main() -> None:
    parser = argparse.ArgumentParser(description="Streaming microphone listener (Gemini Live STT)")
    parser.add_argument("--text", action="store_true", help="read typed instructions from stdin")
    parser.add_argument("--model", help="override STT Live model name")
    parser.add_argument("--device", help="sounddevice input device index or name")
    parser.add_argument("--activation", choices=["wake", "ptt", "always"], help="override ACTIVATION mode")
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
        coro = run(
            state,
            text_mode=args.text,
            stt_model=args.model,
            input_device=device,
            activation=args.activation,
        )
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
