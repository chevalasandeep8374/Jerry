"""Windows sound: exact volume, and pause / play for whatever is playing.

The media keys on a keyboard only toggle ("pause" would START a paused video). Windows
also keeps a list of media sessions (YouTube in a browser, Spotify, ...) that can be told
"pause" or "play" exactly. Same for the volume: set it to 60 instead of pressing a key.
"""
from __future__ import annotations

import sys
from concurrent.futures import ThreadPoolExecutor

from agent.core.desktop import DesktopError

VOLUME_STEP = 10  # "increase the volume" = +10 (of 100)

# Both Windows APIs want to be used from one thread, in "multi-threaded" COM mode.
_thread = ThreadPoolExecutor(1, thread_name_prefix="media")


def _call(fn, *args):
    """Run fn in the media thread. Any problem becomes a DesktopError."""
    try:
        return _thread.submit(fn, *args).result(timeout=3)
    except DesktopError:
        raise
    except Exception as exc:  # package missing, no sound device, timeout, ...
        raise DesktopError(f"{type(exc).__name__}: {exc}") from exc


# ---------- volume ----------

def _endpoint():
    sys.coinit_flags = 0  # read by comtypes when it is imported: multi-threaded mode
    from pycaw.pycaw import AudioUtilities
    return AudioUtilities.GetSpeakers().EndpointVolume


def _get_volume() -> tuple[int, bool]:
    speaker = _endpoint()
    return round(speaker.GetMasterVolumeLevelScalar() * 100), bool(speaker.GetMute())


def _set_volume(level: int | None, change: int, mute: bool | None) -> None:
    speaker = _endpoint()
    if mute is not None:
        speaker.SetMute(mute, None)
        return
    if level is None:
        level = round(speaker.GetMasterVolumeLevelScalar() * 100) + change
    speaker.SetMasterVolumeLevelScalar(min(max(level, 0), 100) / 100, None)
    speaker.SetMute(False, None)


def get_volume() -> tuple[int, bool]:
    """(volume 0-100, muted?)"""
    return _call(_get_volume)


def set_volume(level: int | None = None, change: int = 0, mute: bool | None = None) -> None:
    _call(_set_volume, level, change, mute)


# ---------- pause / play ----------

def _sessions() -> tuple[list, object]:
    """(all media sessions, the one Windows calls current)"""
    from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as Manager
    manager = Manager.request_async().get()
    return list(manager.get_sessions()), manager.get_current_session()


def _is_playing(session) -> bool:
    from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionPlaybackStatus as Status
    return session.get_playback_info().playback_status == Status.PLAYING


def _control(action: str) -> None:
    sessions, current = _sessions()
    if not sessions:
        raise DesktopError("nothing is playing")
    if action == "pause":  # everything that makes sound; already paused = nothing to do
        results = [s.try_pause_async().get() for s in sessions if _is_playing(s)]
    else:
        results = [(current or sessions[0]).try_play_async().get()]
    if not all(results):
        raise DesktopError(f"the player refused to {action}")


def has_media() -> bool:
    """Is there a player (playing or paused) that Windows can control?"""
    try:
        return bool(_call(lambda: _sessions()[0]))
    except DesktopError:
        return False


def control(action: str) -> None:
    """"pause" or "play"."""
    _call(_control, action)
