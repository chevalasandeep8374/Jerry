"""Synthetic speech with the Windows voices (no cloud): training clips for the wake-word model.

    say("Hey Jerry", voice="Microsoft Ravi", rate=1.1, pitch="+5%") -> int16 numpy array, 16 kHz

The voices installed on this PC include two Indian-English ones (Heera, Ravi).
"""
from __future__ import annotations

import asyncio
import io
import wave
from xml.sax.saxutils import escape

import numpy as np
from scipy.signal import resample_poly

RATE = 16000


def voices() -> list[str]:
    import winrt.windows.media.speechsynthesis as ss
    return [v.display_name for v in ss.SpeechSynthesizer.all_voices]


async def _say(text: str, voice: str, rate: float, pitch: str) -> bytes:
    import winrt.windows.media.speechsynthesis as ss
    from winrt.windows.storage.streams import DataReader

    synth = ss.SpeechSynthesizer()
    chosen = next(v for v in ss.SpeechSynthesizer.all_voices if v.display_name == voice)
    synth.voice = chosen
    ssml = (f'<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang="{chosen.language}">'
            f'<prosody rate="{rate}" pitch="{pitch}">{escape(text)}</prosody></speak>')
    stream = await synth.synthesize_ssml_to_stream_async(ssml)
    reader = DataReader(stream.get_input_stream_at(0))
    await reader.load_async(stream.size)
    data = bytearray(stream.size)
    reader.read_bytes(data)
    return bytes(data)


def say(text: str, voice: str, rate: float = 1.0, pitch: str = "+0%") -> np.ndarray:
    """The spoken text as 16 kHz mono int16, silence at both ends trimmed to ~0.1 s."""
    wav_bytes = asyncio.run(_say(text, voice, rate, pitch))
    with wave.open(io.BytesIO(wav_bytes)) as f:
        rate_in, channels = f.getframerate(), f.getnchannels()
        audio = np.frombuffer(f.readframes(f.getnframes()), dtype=np.int16).reshape(-1, channels)[:, 0]
    if rate_in != RATE:
        audio = resample_poly(audio.astype(np.float32), RATE, rate_in).clip(-32768, 32767).astype(np.int16)
    loud = np.flatnonzero(np.abs(audio) > 500)
    if loud.size:
        audio = audio[max(0, loud[0] - 1600): loud[-1] + 1600]
    return audio


def save(path: str, audio: np.ndarray) -> None:
    with wave.open(path, "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(RATE)
        f.writeframes(audio.astype(np.int16).tobytes())


def load(path: str) -> np.ndarray:
    with wave.open(path) as f:
        assert f.getframerate() == RATE and f.getnchannels() == 1, path
        return np.frombuffer(f.readframes(f.getnframes()), dtype=np.int16)


if __name__ == "__main__":
    print(voices())
    a = say("Hey Jerry, open YouTube", "Microsoft Ravi")
    print(len(a) / RATE, "s")
