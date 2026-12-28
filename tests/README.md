# Tests: `python -m pytest`

One command, offline: no API key (a fake key is set, so any cloud call fails instead of
costing money), `DRY_RUN=1` (nothing is clicked or typed), Jerry does not speak.

| file | what |
|---|---|
| `test_jerry_suites.py` | runs Jerry's own offline scripts `bench/test_*.py` (16 of them) |
| `freefall_adapted/` | tests adapted from Freefall (MIT, see `THIRD_PARTY_NOTICES.md`) that call Jerry's real code |

`freefall_adapted/jerry_adapter.py` fakes only what Windows would answer (the element under a
click, the focused field, the window in front) and stands in for Gemini with a scripted model.
Every decision is made by Jerry's own code: `guard.py`, `approval.py`, `talk.py`, `direct.py`,
`observe.py`, `elements.py`, `execute.py`, `infer.py`, `listen.py`, `wake.py`.

A failing test here is a real finding about Jerry, not a broken test: tests are not weakened to
pass. Open findings (7 failing tests):
- `test_change_detection.py` (4): one typed letter, a changed button label or a ticked checkbox
  change Jerry's 64x36 change thumbnail by 0.0, so such a frame does not count as "changed".
  Not fixed yet: more sensitivity means more frames and model calls (a blinking caret); it
  needs a live test first.
- `test_instant_everyday.py` (3): "open downloads" (Jerry opens only Start menu apps and
  https:// sites), "open chrome and notepad" and "open calculator and add 2 and 2" are not split
  into steps (only "... and then ..." is); they go to the model, slower but not wrong.

Marked `xfail` on purpose (Jerry differs from Freefall by design): "type hello world" goes to
the model; a "Book" button asks; "Reply" / "Forward" do not ask (the Send click does).

Not run here (they need the cloud, real key presses or cost money):
`bench/test_esc.py`, `test_idle_stop.py`, `test_memory_tokens.py`, `test_plan_stt.py`,
`test_telugu_voice.py`, `test_wake_stt.py`, `bench/run_bench.py`,
`bench/freefall_adapted/element_pick.py` and `voice_clips.py`.

Run one file: `python -m pytest tests/freefall_adapted/test_safety_must_ask.py`
