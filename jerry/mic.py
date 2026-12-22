"""A thin layer around sounddevice: mic level for the overlay, and a real pause.

listen.py (agent/brain) imports `sounddevice` by itself. We put a stand-in module in its
place that opens the same microphone, but looks at every chunk first:
  - it measures how loud the chunk is (for the level bar);
  - while paused it passes on silence, so nothing you say leaves this computer.
"""
from __future__ import annotations

import math
import sys
import types

import numpy as np


def install(feed, is_paused) -> None:
    """Must run before listen.py opens the microphone. Safe to call again after a restart."""
    real = sys.modules.get("sounddevice")
    if real is None:
        import sounddevice as real
    real = getattr(real, "real", real)  # already our stand-in: take the original

    def open_stream(**options):
        agent_callback = options["callback"]

        def callback(data, frames, time_info, status):
            if is_paused():
                data = np.zeros_like(data)
            loudness = math.sqrt(float(np.mean(np.square(data, dtype=np.float32))))
            # 50 = quiet room -> 0, 5000 = loud voice -> 1 (logarithmic, like we hear)
            feed.mic_level = max(0.0, math.log10(max(loudness, 1.0) / 50) / 2)
            agent_callback(data, frames, time_info, status)

        return real.InputStream(**dict(options, callback=callback))

    stand_in = types.ModuleType("sounddevice")
    stand_in.real, stand_in.InputStream = real, open_stream
    sys.modules["sounddevice"] = stand_in
