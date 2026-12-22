"""Offline test of the brain's sentence rules (agent/brain/_text.py) and leftover text (listen.py).

1. complete : which sentences are finished commands. An "unfinished" one gets no model call,
              and the listener waits 0.7 s longer for it, so a wrong "unfinished" loses a command.
2. leftover : speech-to-text repeats the previous sentence in front of the next one.

Run:  python -m bench.test_brain_text
"""
from __future__ import annotations

import asyncio
import sys
import tempfile

from agent.brain import listen
from agent.brain._text import looks_complete_instruction
from agent.contracts import Metrics, SharedState

COMPLETE = ["Accept all", "Subscribe", "Sign in", "Click on log in", "Show more", "Zoom in", "Select all",
            "Next", "Skip", "Click on more", "Click on all", "Click on Agent. Click on show all.", "Like the video.",
            "Open Chrome.", "Click Save", "Go back", "Scroll down", "Click the first video", "Turn it on",
            "Close this tab.", "Increase the system audio.", "Pause", "Click on full screen"]
UNFINISHED = ["Open", "Click on the", "Open the", "Click the green", "Type", "Search", "Click to", "Close the",
              "Click the next", "Click on some", "What's the", "Hey", "Varanasi close the"]


def leftovers() -> list[tuple[str, bool]]:
    """Feed the transcript coordinator what speech-to-text sent in two live cases."""
    async def case(previous: list[str], heard: str) -> str:
        state = SharedState(metrics=Metrics("test_brain_text", log_dir=tempfile.gettempdir()))
        coord = listen._TranscriptCoordinator(state=state, loop=asyncio.get_running_loop(), activation="always")
        for i, text in enumerate(previous, 1):
            coord.utterance_id = i
            coord._record_prev_utterance(i, text)
        coord.utterance_id = len(previous) + 1  # a new sentence is open
        coord.utterance_interim = heard
        state.metrics.close()
        return coord._clean_leftovers(heard)

    async def all_cases():
        return [("'Open' before 'Open Chrome.' keeps 'Open'", await case(["Open"], "Open Chrome.") == "Open Chrome."),
                ("'Open.' before 'Open YouTube.' keeps 'Open'", await case(["Open."], "Open YouTube.") == "Open YouTube."),
                ("'Open Chrome.' before 'Open Chrome. Close this' is removed",
                 await case(["Open Chrome."], "Open Chrome. Close this") == "Close this")]
    return asyncio.run(all_cases())


def main() -> None:
    results = [(f"complete:   {t!r}", looks_complete_instruction(t)) for t in COMPLETE]
    results += [(f"unfinished: {t!r}", not looks_complete_instruction(t)) for t in UNFINISHED]
    results += leftovers()
    for name, ok in results:
        print("ok  " if ok else "FAIL", name)
    failed = sum(not ok for _, ok in results)
    print(f"{len(results) - failed}/{len(results)} passed")
    sys.exit(failed > 0)


if __name__ == "__main__":
    main()
