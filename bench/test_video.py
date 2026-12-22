"""Offline test of the video pause (agent/core/observe.py, VIDEO_PAUSE=1). No real screen.

A fake screen shows: a still page, a short scroll, and a playing video. While the video plays,
observe must stop taking pictures; a command must bring back one fresh picture at once.

Run:  python -m bench.test_video
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile

import numpy as np

os.environ["VIDEO_PAUSE"] = "1"

from agent.contracts import Frame, Intent, Metrics, SharedState, now  # noqa: E402
from agent.core import observe  # noqa: E402

observe.VIDEO_PAUSE = True


class FakeScreen:
    """moving=True: every capture differs (a video). Counts the captures."""

    def __init__(self) -> None:
        self.moving, self.captures, self.n = False, 0, 0

    def capture(self):
        self.captures += 1
        if self.moving:
            self.n += 1
        thumb = np.full(observe.THUMB_SIZE[::-1], (self.n * 40) % 250, np.int16)
        return object(), thumb


def fake_frame(shot, frame_id: int, ts: float, ratio: float) -> Frame:
    return Frame(frame_id, ts, b"jpeg", 768, 432, 1920, 1080, ratio)


async def scenario() -> list[tuple[str, bool]]:
    screen, events = FakeScreen(), []
    observe._capture, observe.make_frame = screen.capture, fake_frame
    metrics = Metrics("test_video", log_dir=tempfile.gettempdir())
    metrics.subscribe(lambda t, event, fields: events.append(event) if event.startswith("video_") else None)
    state = SharedState(metrics=metrics)
    loop = asyncio.create_task(observe.run(state))

    await asyncio.sleep(1.0)  # still page
    still_ok = not observe.video_paused
    screen.moving = True
    await asyncio.sleep(0.5)  # a scroll: short movement
    scroll_ok = not observe.video_paused
    await asyncio.sleep(2.5)  # the movement goes on: a video
    paused = observe.video_paused
    before = screen.captures
    await asyncio.sleep(1.0)
    no_pictures = screen.captures == before

    seen, start = state.latest_frame.seq, now()
    await observe.fresh_frame(state)  # what direct.py does before a command goes to the model
    fresh_ms = (now() - start) * 1000
    got_fresh = state.latest_frame.seq > seen
    state.intent.put(Intent("click the like button", 1, True, now()))
    await asyncio.sleep(1.0)
    awake = not observe.video_paused and screen.captures > before + 10
    await asyncio.sleep(observe.AWAKE_S + observe.VIDEO_SECONDS + 0.5)  # video still plays, nobody speaks
    paused_again = observe.video_paused
    loop.cancel()
    metrics.close()
    print(f"fresh picture after {fresh_ms:.0f} ms; events: {events}")
    return [("a still page: pictures go on", still_ok),
            ("a short scroll is not a video", scroll_ok),
            ("a playing video: pictures stop", paused and no_pictures),
            ("a command gets a fresh picture within 0.2 s", got_fresh and fresh_ms < 200),
            ("after the command, pictures go on", awake),
            ("video still playing and nobody speaks: pictures stop again", paused_again)]


def main() -> None:
    results = asyncio.run(scenario())
    for name, ok in results:
        print("ok  " if ok else "FAIL", name)
    failed = sum(not ok for _, ok in results)
    print(f"{len(results) - failed}/{len(results)} passed")
    sys.exit(failed > 0)


if __name__ == "__main__":
    main()
