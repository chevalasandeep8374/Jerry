"""Jerry's local voice pieces on Freefall's recorded clips (agent/core/wake.py, agent/brain/listen.py).

The clips are Freefall's (MIT, see THIRD_PARTY_NOTICES.md): synthetic voices made with a
text-to-speech program, 16 kHz mono, no real person. The checks are ours:
  - the wake spotter never wakes Jerry on a clip that does not say "Hey Jerry";
  - the speech detector (VAD) never hears speech in silence;
  - with a steady fan noise under the voice, the end of speech is still found on time
    (a late end = Jerry waits longer before it acts).
Offline: Vosk runs on this PC; no cloud. The spotter test is skipped if models/ is missing.
"""
from __future__ import annotations

import functools
import os

import numpy as np
import pytest

from agent.brain import listen
from agent.core import wake

from .freefall_data import VOICE, VOICE_BENCH
from .jerry_adapter import chunks, wav

CLIPS = [("voice", n) for n in VOICE] + [("voice_bench", n) for n in VOICE_BENCH]
CHUNK_S = 960 / 16000


@functools.lru_cache(maxsize=1)
def spotter():
    return wake.make()  # loading Vosk takes seconds: once for all clips


def spotter_events(pcm: np.ndarray) -> list[str]:
    spot = spotter()
    spot.reset()
    pad = np.zeros(16000, np.int16)  # one second of quiet after, so the last words are judged
    return [e for c in chunks(np.concatenate([pcm, pad])) if (e := spot.feed(c))]


@pytest.mark.skipif(not os.path.isdir(os.path.join(wake.MODELS, "vosk-model-small-en-in-0.4")),
                    reason="the Vosk models are not on this PC (models/ is not in git)")
@pytest.mark.parametrize("folder,name", CLIPS)
def test_no_clip_wakes_jerry(folder, name):
    assert "wake" not in spotter_events(wav(name, folder))


def vad_track(pcm: np.ndarray) -> tuple[list[bool], float]:
    """Feed 60 ms chunks to Jerry's VAD; return in_speech per chunk and the last voiced time (s)."""
    vad, states, t = listen._LocalVad(), [], 0.0
    for c in chunks(pcm):
        t += len(c) / 16000
        _, _, in_speech, last = vad.process_chunk(t, c.astype(np.int16).tobytes())
        states.append(in_speech)
    return states, vad.last_voiced_ts


def test_silence_is_never_speech():
    states, _ = vad_track(wav("silence"))
    assert not any(states)


def fan(n: int, rms: float, seed: int = 1) -> np.ndarray:
    """A steady fan / air-conditioner hum: low-passed noise plus a 120 Hz tone."""
    rng = np.random.default_rng(seed)
    noise = np.convolve(rng.normal(0, 1, n), np.ones(24) / 24, mode="same")
    noise += 0.5 * np.sin(2 * np.pi * 120 * np.arange(n) / 16000)
    return noise / np.sqrt(np.mean(noise ** 2)) * rms


@pytest.mark.parametrize("rms", [60, 150, 300])
def test_end_of_speech_found_with_a_fan_running(rms):
    voice = wav("en_open_type").astype(np.float32)
    tail = np.zeros(16000 * 2, np.float32)  # the user stopped talking: 2 s of only the fan
    clean_end = vad_track(np.concatenate([voice, tail]).astype(np.int16))[1]
    mixed = np.concatenate([voice, tail])
    mixed = np.clip(mixed + fan(len(mixed), rms), -32768, 32767).astype(np.int16)
    states, noisy_end = vad_track(mixed)
    assert clean_end > 0
    late = noisy_end - clean_end
    assert late < 0.3, f"fan at RMS {rms}: speech end found {late:.2f} s late (still speaking at the end: {states[-1]})"
