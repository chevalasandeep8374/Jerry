"""Jerry speaks: a short question or why it stopped, with a Windows voice on this PC (no cloud).

    say("To what level?")      returns at once; the sound plays in its own thread

While Jerry speaks, `speaking` is set and listen gets silence (agent/core/assistant.py), so
Jerry never hears its own words as a command. JERRY_SPEAK=0 turns the voice off (tests).
"""
from __future__ import annotations

import asyncio
import os
import threading
import time
from xml.sax.saxutils import escape

PREFERRED = ("Microsoft Heera", "Microsoft Ravi", "Microsoft Zira")  # Indian English first
speaking = threading.Event()


async def synthesize(text: str, voice: str = "", rate: float = 1.0, pitch: str = "+0%") -> bytes:
    """WAV bytes of the spoken text. voice="" takes the first PREFERRED voice installed."""
    import winrt.windows.media.speechsynthesis as ss
    from winrt.windows.storage.streams import DataReader

    installed = list(ss.SpeechSynthesizer.all_voices)
    names = [voice] if voice else list(PREFERRED)
    chosen = next((v for n in names for v in installed if v.display_name == n), None)
    synth = ss.SpeechSynthesizer()
    if chosen is not None:
        synth.voice = chosen
    language = (chosen or synth.voice).language
    ssml = (f'<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang="{language}">'
            f'<prosody rate="{rate}" pitch="{pitch}">{escape(text)}</prosody></speak>')
    stream = await synth.synthesize_ssml_to_stream_async(ssml)
    reader = DataReader(stream.get_input_stream_at(0))
    await reader.load_async(stream.size)
    data = bytearray(stream.size)
    reader.read_bytes(data)
    return bytes(data)


def say(text: str) -> None:
    """Speak text in a background thread. Never raises: no voice is better than a crash."""
    if os.getenv("JERRY_SPEAK", "1") != "1" or not text:
        return

    def run() -> None:
        import winsound
        try:
            wav = asyncio.run(synthesize(text))
            speaking.set()
            winsound.PlaySound(wav, winsound.SND_MEMORY)
        except Exception:
            pass
        finally:
            time.sleep(0.3)  # the room echo dies away
            speaking.clear()

    threading.Thread(target=run, name="voice", daemon=True).start()
