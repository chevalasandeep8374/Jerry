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
pass. Known open findings are listed in the branch's report. One test is marked `xfail` on
purpose ("type hello world" goes to the model by design).

Not run here (they need the cloud, real key presses or cost money):
`bench/test_esc.py`, `test_idle_stop.py`, `test_memory_tokens.py`, `test_plan_stt.py`,
`test_telugu_voice.py`, `test_wake_stt.py`, `bench/run_bench.py`,
`bench/freefall_adapted/element_pick.py` and `voice_clips.py`.

Run one file: `python -m pytest tests/freefall_adapted/test_safety_must_ask.py`
