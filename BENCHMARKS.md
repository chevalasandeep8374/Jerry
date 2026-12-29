# Jerry: performance benchmarks and findings

All numbers come from logged runs in this repository. Timings are **p50 / p95 in milliseconds**
unless marked otherwise. Model for both agents: `gemini-3.1-flash-live-preview`
(`thinking_budget=0`, medium media resolution, temperature 0). How the system works:
[ARCHITECTURE.md](ARCHITECTURE.md).

## Summary

| Question | Answer |
|---|---|
| Faster than a traditional agent on the same model? | **Yes, about 2x.** First action 813 vs 1,725 ms (2026-12-27); 667 vs 1,307 ms (2026-12-23) |
| More reliable? | **Yes.** 30/35 vs 16/35 tasks, 0 vs 15 wrong clicks (2026-12-27). The 5 misses were one task, `scroll_bottom`, since fixed: 5/5 on 2026-12-28 |
| Under 1 s from instruction to first action? | **Typed: yes at p50** (813 ms), p95 1,059 ms. **Spoken: not reliably**: 1,067 / 1,643 ms with a clean synthetic voice; direct commands with a real voice usually yes (p50 704 ms) |
| Where does the time go? | Mostly the model: ~720 ms of Jerry's 813 ms. Jerry's own pipeline is ~40 ms before the request and ~80 ms after the first command |
| Cost? | 3.0 model calls and ~3,400 input tokens per task, vs 1.1 and ~1,300 for the baseline; per *successful* task 3,952 vs 2,887 tokens |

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

## 2. Main benchmark (real clicks, N=5, 2026-12-27)

| Task | Jerry: done | Jerry: first action | Baseline: done | Baseline: first action | Wrong clicks (Jerry / baseline) |
|---|---|---|---|---|---|
| click_save | 5/5 | 782 / 871 | 5/5 | 1,654 / 1,799 | 0 / 0 |
| multi_step_form | 5/5 | 813 / 1,364 | 5/5 | 1,700 / 2,101 | 0 / 0 |
| moving_button | 5/5 | 874 / 1,043 | 0/5 | 1,696 / 2,194 | 0 / 5 |
| moving_lookalike | 5/5 | 749 / 898 | 0/5 | 1,658 / 1,944 | 0 / 5 |
| change_mind | 5/5 | 888 / 1,050 | 0/5 | 1,626 / 2,222 | 0 / 5 |
| open_report | 5/5 | 983 / 1,034 | 5/5 | 2,029 / 2,321 | 0 / 0 |
| scroll_bottom | 0/5 | 798 / 940 | 1/5 | 2,303 / 3,093 | 0 / 0 |
| **all tasks** | **30/35** | **813 / 1,059** | **16/35** | **1,725 / 2,562** | **0 / 15** |

Task time (all tasks): Jerry 964 / 1,519, baseline 1,798 / 4,002.
Full tables with min-max and cost per task: [bench/results.md](bench/results.md).

**Where the time to first action goes** (all tasks):

| | Instruction -> request sent | Model: request -> first command | Command parsed -> executed |
|---|---|---|---|
| Jerry | 40 / 57 | 723 / 937 | 78 / 169 |
| Baseline | 185 / 208 | 1,057 / 1,684 | 681 / 935 |

Jerry sends the request sooner (the screen is already captured and usually already sent) and
clicks sooner (it executes while the model is still streaming; the baseline waits for the end of
the turn). The model itself is the largest part for both.

**Cost per run** (mean): Jerry 3.0 calls, 3,388 tokens in / 13 out, 4 frames sent of 168
captured; baseline 1.1 calls, 1,320 / 5. Per successful task: Jerry 3.5 calls and 3,952 tokens,
baseline 2.4 calls and 2,887 tokens. Cached tokens: 0 for both (the model has no context caching).

### 2.1 The `scroll_bottom` failure and its fix

On 2026-12-27 Jerry failed `scroll_bottom` 0/5 (it was 5/5 on 2026-12-23). The logs showed the
model asking for scrolls of -100 after its first one. On Windows that is less than one wheel notch
(120), so the page barely moved (screen change 0.09%) and the run timed out. Fix: the model is
told the unit, and a scroll under 360 is raised to 360. While checking it, a second problem
appeared: the Live model sometimes accepts a request and never answers (6 of 10 runs in one
re-check). Fix: re-send the request on a fresh session after 4 s without an answer.

Re-run of `scroll_bottom` with both fixes (real clicks, N=5, 2026-12-28):

| | Jerry | Baseline |
|---|---|---|
| Done | **5/5** (was 0/5) | 0/5 |
| First action | 702 / 1,047 | 2,296 / 2,777 |
| Task time | 5,182 / 5,408 | - |
| Model calls per run | 5.0 | 1.0 |

The baseline scrolls once and stops: it answers once per screenshot and never looks again.

### 2.2 The earlier full run (2026-12-23)

Same 7 tasks, N=5, real clicks, earlier code: Jerry **35/35**, first action **667 / 812**;
baseline 15/35, 1,307 / 1,595; wrong clicks 0 vs 15. The model answered faster that day for both
agents (model's first command p50: Jerry 600 vs 770 ms on 2026-12-27, baseline 784 vs 1,087 ms),
so day-to-day server speed moves all numbers.
Compare the two agents within one run, not across days.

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
- **Model silence check** (no clicks, N=10 each): the first request got no answer in 3 of 10 runs
  with either scroll description; with the re-send, 1 of 10, and Jerry recovered and acted at 9.1 s
  instead of timing out at ~22 s.

## 7. Findings

1. **The architecture is what makes Jerry faster, not a different model.** Both agents use the
   same model client; Jerry saves ~145 ms before the request and ~600 ms after the first command.
2. **The model dominates the remaining time.** About 720 ms of an 813 ms first action is the model
   server. Our own code is ~120 ms. Below 1 s with voice needs a faster model response or no model
   (direct commands already do this).
3. **Stale UI and mind changes are where the baseline fails.** It made 15 wrong clicks in 35 runs,
   all in `moving_button`, `moving_lookalike` and `change_mind`; Jerry made 0 in each run.
4. **A real voice is harder than a synthetic one.** Speech-to-text needs 0.4-0.7 s to deliver the
   final sentence with a real voice in a real room, vs ~0.2 s for the clean test voice.
5. **Server speed varies by day.** The same code measured 667 ms (2026-12-23) and 813 ms
   (2026-12-27) at p50; the baseline moved the same way. Comparisons are only fair within one run.
6. **The Live model sometimes does not answer.** Seen in up to 3 of 10 runs; Jerry now re-sends
   after 4 s instead of waiting for the task to time out.
7. **Jerry costs more per task** (3.0 vs 1.1 calls) because it looks again after actions; per
   successful task the gap is smaller (3,952 vs 2,887 tokens), and it buys speed and zero wrong clicks.

**Not met:** voice under 1 s at p95, and prompt caching (not supported by this model).

## 8. Reproduce

```bash
python -m pytest                       # offline tests, no API key used, nothing clicked (~3 min)
python -m bench.run_bench              # main benchmark; real clicks need DRY_RUN=0 (~30 min, don't touch the PC)
python -m bench.run_bench --tasks scroll_bottom --runs 5
python -m bench.voice_bench            # voice latency
python -m bench.run_bench --compare retarget   # or prefill | verify
python -m bench.run_bench --report-only        # rebuild bench/results.md from bench/results.json
```
