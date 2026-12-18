"""Optional WebRTC input (--remote): the screen and the microphone come from a browser page.

The page (page.html) captures the screen with getDisplayMedia() and the mic with
getUserMedia(), and streams both to this process over WebRTC (aiortc). After that,
nothing else changes:

  video -> RemoteScreen: each frame becomes an mss-like "shot", the same thing
           observe.py gets from mss. observe.use_remote(screen) switches it over, so
           change detection, LatestSlot, the stale check and re-targeting all run on
           the WebRTC frames.
  audio -> RemoteMicrophone: a stand-in for the sounddevice module that listen.py
           imports. WebRTC audio is resampled to 16 kHz mono int16 and handed to
           listen.py's callback in the same 100 ms chunks a real mic would give.

Actions are still executed on THIS machine with pyautogui, so the page must
share this machine's screen. Local mss capture stays the default; see the README
for when WebRTC is the right choice.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import types

import av
import numpy as np
from aiohttp import web
from aiortc import RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import MediaStreamError

from agent.contracts import Metrics, now

HERE = os.path.dirname(os.path.abspath(__file__))
SAMPLE_RATE = 16000  # what listen.py asks the microphone for


class Shot:
    """A WebRTC frame that looks like an mss screenshot (what observe.py expects)."""

    def __init__(self, bgra: np.ndarray, arrived: float) -> None:
        self.array = bgra
        self.height, self.width = bgra.shape[:2]
        self.size = (self.width, self.height)
        self.arrived = arrived  # perf_counter when it was decoded here

    @property
    def bgra(self) -> bytes:
        return self.array.tobytes()


class RemoteScreen:
    """Newest screen frame from WebRTC (older ones are simply replaced)."""

    def __init__(self, width: int, height: int) -> None:
        self.width, self.height = width, height  # real screen size: clicks are mapped to it
        self._shot: Shot | None = None
        self.frames = 0
        self.skipped = 0     # frames we never decoded because a newer one was waiting
        self.source_size: tuple[int, int] | None = None  # what the browser actually sends
        self.on_frame = None  # optional callback(shot), used by the latency benchmark

    def latest(self) -> Shot | None:
        return self._shot

    def put(self, bgra: np.ndarray) -> None:
        self._shot = Shot(bgra, now())
        self.frames += 1
        if self.on_frame is not None:
            self.on_frame(self._shot)


class RemoteMicrophone:
    """Stand-in for the sounddevice module, fed with WebRTC audio."""

    def __init__(self) -> None:
        self._streams: list = []

    def module(self) -> types.ModuleType:
        fake = types.ModuleType("sounddevice")
        mic = self

        class InputStream:
            def __init__(self, samplerate, channels, dtype, blocksize, device=None,
                         callback=None, **_):
                if samplerate != SAMPLE_RATE or channels != 1:
                    raise ValueError("remote microphone gives 16 kHz mono only")
                self.block, self.callback = blocksize, callback
                self.buffer = np.zeros(0, np.int16)

            def __enter__(self):
                mic._streams.append(self)
                return self

            def __exit__(self, *exc):
                mic._streams.remove(self)

        fake.InputStream = InputStream
        return fake

    def feed(self, samples: np.ndarray) -> None:
        """16 kHz mono int16 samples -> listen.py's callback, in its block size."""
        for stream in list(self._streams):
            stream.buffer = np.concatenate([stream.buffer, samples])
            while len(stream.buffer) >= stream.block:
                chunk, stream.buffer = stream.buffer[:stream.block], stream.buffer[stream.block:]
                stream.callback(chunk.reshape(-1, 1), stream.block, None, None)


def _to_bgra(frame: av.VideoFrame, width: int, height: int) -> np.ndarray:
    """Decode-side conversion (and scaling to the real screen size if needed)."""
    if frame.width != width or frame.height != height:
        frame = frame.reformat(width=width, height=height, format="bgra")
    else:
        frame = frame.reformat(format="bgra")
    return frame.to_ndarray()


async def _receive_video(track, screen: RemoteScreen) -> None:
    loop = asyncio.get_running_loop()
    while True:
        try:
            frame = await track.recv()
            # Back pressure: if more frames are already waiting, skip to the newest.
            queue = getattr(track, "_queue", None)
            while queue is not None and not queue.empty():
                newer = queue.get_nowait()
                if newer is None:
                    return
                frame = newer
                screen.skipped += 1
        except MediaStreamError:
            return
        screen.source_size = (frame.width, frame.height)
        screen.put(await loop.run_in_executor(None, _to_bgra, frame, screen.width, screen.height))


async def _receive_audio(track, mic: RemoteMicrophone, on_audio=None) -> None:
    resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
    while True:
        try:
            frame = await track.recv()
        except MediaStreamError:
            return
        for out in resampler.resample(frame):
            samples = out.to_ndarray().reshape(-1).astype(np.int16)
            mic.feed(samples)
            if on_audio is not None:
                on_audio(samples)


async def start(screen: RemoteScreen, mic: RemoteMicrophone | None = None,
                metrics: Metrics | None = None, host: str = "127.0.0.1", port: int = 8770,
                on_audio=None) -> web.AppRunner:
    """Serve the page and answer its WebRTC offer. Returns the runner (call .cleanup())."""
    peers: set[RTCPeerConnection] = set()
    def log(event: str, **fields) -> None:
        if metrics is not None:
            with contextlib.suppress(ValueError):  # the log is already closed at shutdown
                metrics.log(event, **fields)

    async def index(_request):
        return web.FileResponse(os.path.join(HERE, "page.html"))

    async def offer(request):
        params = await request.json()
        pc = RTCPeerConnection()
        peers.add(pc)

        @pc.on("track")
        def on_track(track):
            log("remote_track", kind=track.kind)
            if track.kind == "video":
                asyncio.ensure_future(_receive_video(track, screen))
            elif track.kind == "audio" and mic is not None:
                asyncio.ensure_future(_receive_audio(track, mic, on_audio))

        @pc.on("connectionstatechange")
        async def on_state():
            log("remote_connection", state=pc.connectionState)
            if pc.connectionState in ("failed", "closed"):
                await pc.close()
                peers.discard(pc)

        await pc.setRemoteDescription(RTCSessionDescription(sdp=params["sdp"], type=params["type"]))
        await pc.setLocalDescription(await pc.createAnswer())
        return web.json_response({"sdp": pc.localDescription.sdp, "type": pc.localDescription.type})

    async def on_shutdown(_app):
        await asyncio.gather(*(pc.close() for pc in peers), return_exceptions=True)

    app = web.Application()
    app.router.add_get("/", index)
    app.router.add_post("/offer", offer)
    app.on_shutdown.append(on_shutdown)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, host, port).start()
    log("remote_listening", url=f"http://{host}:{port}/")
    return runner
