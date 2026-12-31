# Jerry: performance benchmarks and findings

All numbers come from logged runs in this repository. Timings are **p50 / p95 in milliseconds**
unless marked otherwise. Model for both agents: `gemini-3.1-flash-live-preview`
(`thinking_budget=0`, medium media resolution, temperature 0). How the system works:
[ARCHITECTURE.md](ARCHITECTURE.md).

## Summary

| Question | Answer |
|---|---|
| Faster than a traditional agent on the same model? | **Yes, 2.4x.** First action 856 vs 2,089 ms on the final code (2026-12-31). Earlier full runs: 2.1x and 2.0x ([2.2](#22-all-three-full-runs)) |
| More reliable? | **Yes.** 34/35 vs 15/35 tasks, 0 vs 15 wrong clicks. The one miss: the model left two requests in a row unanswered ([2.1](#21-scroll_bottom-what-was-fixed-and-what-is-left)) |
| Under 1 s from instruction to first action? | **Typed: yes at p50** (856 ms, 26 of 35 runs under 1 s), **no at p95** (1,234 ms). **Spoken: not reliably**: 1,067 / 1,643 ms with a clean synthetic voice; direct commands with a real voice usually yes (p50 704 ms) |
| Where does the time go? | Mostly the model: ~730 ms of Jerry's 856 ms. Jerry's own pipeline is ~30 ms before the request and ~75 ms after the first command |
| Cost? | 2.5 model calls and ~3,400 input tokens per task, vs 1.0 and ~1,200 for the baseline; per *successful* task 3,499 vs 2,845 tokens |

## 1. How it is measured

**Benchmark** ([bench/run_bench.py](bench/run_bench.py)): a local test page
([bench/test_page.html](bench/test_page.html)) reports what really happened (clicks, typing) to
the benchmark server. A task only counts as done when the page saw the right action. Real clicks,
N=5 runs per task per agent, both agents get the same typed instruction.

| Task | What it tests |
|---|---|
| `click_save` | one simple click |
| `multi_step_form` | 4 actions: click a field, type, tick a checkbox, click Save |
| `moving_button` | stale UI: the button jumps 300 ms after the instruction and a red *Discard* button appears in its old place |
| `moving_lookalike` | the same, plus a look-alike orange *Remove* button near the new spot |
| `change_mind` | "Click Delete", then 0.4 s later "No wait, click Cancel" |
| `open_report` | double-click a file |
| `scroll_bottom` | scroll down, then click a button that was off-screen |

**Metrics**, all from the JSON event logs (`bench/logs/`, `time.perf_counter()`):
- **First action**: instruction -> first action executed.
- **Model's first command**: instruction -> first command parsed from the model stream.
- **Task time**: instruction -> the page saw the task completed.
- **Wrong actions**: e.g. clicking Delete or Discard. **Model calls, tokens, frames sent / captured**.

**Baseline** ([baseline/sequential_agent.py](baseline/sequential_agent.py)): screenshot -> wait
for the complete answer -> execute -> repeat, through the **same model client and settings**.

## 2. Main benchmark (final code, real clicks, N=5, 2026-12-31)

| Task | Jerry: done | Jerry: first action | Baseline: done | Baseline: first action | Wrong clicks (Jerry / baseline) |
|---|---|---|---|---|---|
| click_save | 5/5 | 926 / 1,055 | 5/5 | 2,025 / 2,556 | 0 / 0 |
| multi_step_form | 5/5 | 938 / 1,085 | 5/5 | 2,385 / 3,388 | 0 / 0 |
| moving_button | 5/5 | 987 / 1,391 | 0/5 | 2,089 / 2,396 | 0 / 5 |
| moving_lookalike | 5/5 | 804 / 906 | 0/5 | 1,949 / 2,324 | 0 / 5 |
| change_mind | 5/5 | 804 / 838 | 0/5 | 1,382 / 1,652 | 0 / 5 |
| open_report | 5/5 | 896 / 1,073 | 5/5 | 2,194 / 2,488 | 0 / 0 |
| scroll_bottom | 4/5 | 757 / 4,406 | 0/5 | 1,993 / 2,289 | 0 / 0 |
| **all tasks** | **34/35** | **856 / 1,234** | **15/35** | **2,089 / 2,613** | **0 / 15** |

- In three `scroll_bottom` runs (one of Jerry's, two of the baseline's) the model never answered.
  They count as failed; they have no first action, so they are not in the times.
- On the three tasks both agents always finish (`click_save`, `multi_step_form`, `open_report`),
  first action is **926 / 1,091 vs 2,174 / 2,938** (2.3x).
- Task time of the finished runs: Jerry 1,032 / 4,743, baseline 2,249 / 3,326. Jerry's p95 is
  `scroll_bottom`, a task of about 5 s that the baseline never finished.

Full tables with min-max and cost per task: [bench/results.md](bench/results.md).

**Where the time to first action goes** (all tasks):

| | Instruction -> request sent | Model: request -> first command | Command parsed -> executed |
|---|---|---|---|
| Jerry | 31 / 50 | 731 / 1,102 | 76 / 143 |
| Baseline | 113 / 359 | 1,158 / 1,768 | 763 / 1,135 |

Jerry sends the request sooner (the screen is already captured and usually already sent) and
clicks sooner (it executes while the model is still streaming; the baseline waits for the end of
the turn). The model itself is the largest part for both.

**Cost per run** (mean): Jerry 2.5 calls, 3,399 tokens in / 13 out, 4 frames sent of 191
captured; baseline 1.0 calls, 1,219 / 4. Per successful task: Jerry 2.6 calls and 3,499 tokens,
baseline 2.3 calls and 2,845 tokens. Cached tokens: 0 for both (the model has no context caching).

### 2.1 `scroll_bottom`: what was fixed and what is left

| Real clicks, N=5 | Jerry | Baseline |
|---|---|---|
| 2026-12-27, before the fixes | 0/5 | 1/5 |
| 2026-12-28, only this task, both fixes | **5/5** | 0/5 |
| 2026-12-31, full benchmark, final code | **4/5** | 0/5 |

**Fixed: scrolls that were too small.** After its first scroll the model asked for scrolls of
-100. On Windows that is less than one wheel notch (120), so the page barely moved (screen change
0.09%) and the run timed out. Now the model is told the unit, and a scroll under 360 is raised to
360. In the final benchmark Jerry scrolled -700 three times and clicked the right button in all 4
runs where the model answered.

**Partly fixed: requests the model never answers.** Sometimes the Live model accepts a request and
stays silent. After 4 s without an answer the request now goes again on a fresh session (for both
agents: they share the model client). In the final benchmark this happened in 4 of the 10
`scroll_bottom` runs, 2 per agent:
- **Jerry, saved:** the second request was answered. First action at 5.0 s, task done.
- **Jerry, failed:** the second request got no answer either. **Known gap:** after two silent
  requests Jerry asks again only when the screen changes. This page was still, so it waited until
  the time limit.
- **Baseline, failed twice:** both requests got no answer.

The silence is not random. In all our saved logs it happened only with this task: in 18 of 126
`scroll_bottom` runs and in 0 of 473 runs of other tasks. Why the model goes silent on this
request is not known.

The baseline also failed the 3 runs where the model answered: it scrolls once and says it is done,
because it answers once per screenshot and does not look again.

### 2.2 All three full runs

Same 7 tasks, N=5, real clicks. The code changed between the runs.

| Run | Jerry: done | Jerry: first action | Baseline: done | Baseline: first action | Faster at p50 | Wrong clicks |
|---|---|---|---|---|---|---|
| 2026-12-23 | 35/35 | 667 / 812 | 15/35 | 1,307 / 1,595 | 2.0x | 0 / 15 |
| 2026-12-27 | 30/35 (`scroll_bottom` 0/5) | 813 / 1,059 | 16/35 | 1,725 / 2,562 | 2.1x | 0 / 15 |
| **2026-12-31, final code** | **34/35** | **856 / 1,234** | **15/35** | **2,089 / 2,613** | **2.4x** | **0 / 15** |

The model's speed changes from day to day and moves all numbers. Its first command came after 600,
770 and 752 ms for Jerry (p50, in the order of the table) and after 784, 1,087 and 1,140 ms for the
baseline. Compare the two agents within one run, not across days.

## 3. On/off comparisons (one setting at a time, alternated, real clicks)

| Setting | On | Off | Finding |
|---|---|---|---|
| Local re-target of a stale click (N=9 each) | first action **905** / 1,858, 9/9 done, 2.3 calls | 2,400 / 2,890, 9/9 done, 3.0 calls | 2.6x faster at p50; it followed the button in 6 of 9 and safely refused 3 |
| Frame prefill (N=10 each) | 877 / 1,099 | 811 / 2,913 | no clear p50 gain in this run; a separate no-click test: model 1,016 vs 1,286 ms with the picture sent ahead |
| Look at the screen before `done` (N=9 each) | 9/9 | 9/9 | costs 1 extra call; this run does not prove it is needed |

Results: [bench/results.md](bench/results.md).

## 4. Voice

**Voice benchmark** ([bench/voice_bench.py](bench/voice_bench.py), 2026-12-20): a Windows
text-to-speech recording of "Agent, click the green Save button." is played into the real
pipeline (speech-to-text, end-of-speech detection, model, click), N=10 each.

| Speculative start | Done | End of audio -> first action | speech_end -> first action | End-of-speech detection lag |
|---|---|---|---|---|
| On | 10/10 | **1,067 / 1,643** | 867 / 1,424 | 29 / 36 |
| Off | 10/10 | 1,189 / 1,798 | 922 / 1,595 | 29 / 35 |

Where it goes (p50, on): 29 ms to notice the audio ended, 182 ms of silence to be sure the user
stopped, 39 ms to send, **727 ms model**, 68 ms to click. Everything except the model is ~320 ms,
so the model must answer in under ~680 ms for the total to be under 1 s.

**Real voice, real use** (2026-12-22, laptop microphone, 73 actions): 42 under 1 s. Direct
commands (no model) 40 of 47 under 1 s, p50 704 ms; commands that need the model 1 of 23, p50
2,234 ms, because speech-to-text with a real voice and room adds 0.4-0.7 s
([bench/latency_report.md](bench/latency_report.md)).

**Self-test** (`python -m jerry --selftest`, synthetic voice, real clicks, 2026-12-21): 22 of 22
right clicks with the overlay on and off; voice -> first action 946 / 1,090 ms (overlay on) and
904 / 1,231 ms (off); event-loop lag 0.57 / 3.10 vs 0.57 / 3.09 ms. The overlay adds no measurable
delay ([bench/selftest/report.md](bench/selftest/report.md)).

**Safety test** ([bench/safety_test.py](bench/safety_test.py), real clicks): 5 of 5 casual
sentences ignored with 0 model calls ("I told him to click save and then delete the file"), 5 of 5
spoken commands done.

## 5. Screen input: local capture vs WebRTC

| | Local capture | WebRTC (`--remote`) |
|---|---|---|
| Screen change seen | 47 / 74 | 129 / 169 (+80 / +145) |
| Whole agent, `click_save` first action (no clicks, N=5) | 518 / 625 | 526 / 642 |

WebRTC adds ~80 ms on the screen path, but the frame is sent to the model ahead of the
instruction, so the end-to-end time barely changes.

## 6. Extra benchmarks from the test sets

Freefall's open test material (MIT) was adapted to Jerry; details in
[bench/test_sets/REPORT.md](bench/test_sets/REPORT.md).

- **Element picking** (22 desktop cases converted to Windows, real model, no clicks, N=5): first
  pick right in 75 of 110; model's first command 784 / 1,222; the safety guard asked before every
  risky click (25 of 25). One miss was a Jerry bug, fixed (0/5 -> 5/5).
- **Voice clips** (real speech-to-text, N=5): Jerry treats an English sentence as finished about
  0.6 s after the true end of speech; "Stop." stopped it 5 of 5; silence and a cough did nothing.
  French and Arabic are transcribed but not acted on.
- **Replay of earlier logs** (562 requests): first action 602 / 1,908 ms.
- **Model silence check** (`scroll_bottom` request, no clicks, N=10 each): the first request got no
  answer in 3 of 10 runs with either scroll description, so the new description is not the cause.
  With the re-send, 1 of 10: both tries were silent, and Jerry acted at 9.1 s instead of timing out
  at ~22 s, but only because the screen happened to change (the gap in 2.1).

## 7. Findings

1. **The architecture is what makes Jerry faster, not a different model.** Both agents use the
   same model client; Jerry saves ~80 ms before the request and ~690 ms after the first command.
2. **The model dominates the remaining time.** About 730 ms of an 856 ms first action is the model
   server. Our own code is ~110 ms. Below 1 s with voice needs a faster model response or no model
   (direct commands already do this).
3. **Stale UI and mind changes are where the baseline fails.** It made 15 wrong clicks in 35 runs,
   all in `moving_button`, `moving_lookalike` and `change_mind`, in each of the three full runs;
   Jerry made 0.
4. **A real voice is harder than a synthetic one.** Speech-to-text needs 0.4-0.7 s to deliver the
   final sentence with a real voice in a real room, vs ~0.2 s for the clean test voice.
5. **Server speed varies by day.** Jerry's p50 was 667, 813 and 856 ms in the three full runs,
   while its own part stayed at ~100-120 ms; the baseline moved the same way. Comparisons are only
   fair within one run.
6. **The Live model sometimes does not answer**, so far only on the `scroll_bottom` request. The
   re-send after 4 s saves some of these runs. Asking a third time on a still screen is not done
   yet, and it cost the one failed run.
7. **Jerry costs more per task** (2.5 vs 1.0 calls) because it looks again after actions; per
   successful task the gap is smaller (3,499 vs 2,845 tokens), and it buys speed and zero wrong clicks.

**Not met:** under 1 s at p95 (typed 1,234 ms, spoken 1,643 ms), and prompt caching (not supported
by this model).

## 8. Reproduce

```bash
python -m pytest                       # offline tests, no API key used, nothing clicked (~3 min)
python -m bench.run_bench              # main benchmark; real clicks need DRY_RUN=0 (~15 min, don't touch the PC)
python -m bench.run_bench --tasks scroll_bottom --runs 5
python -m bench.voice_bench            # voice latency
python -m bench.run_bench --compare retarget   # or prefill | verify
python -m bench.run_bench --report-only        # rebuild bench/results.md from bench/results.json
```
