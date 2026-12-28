# Benchmark results

Mode: **real model**, N=5 runs per task per agent, run on 2026-12-27 23:11. Both agents use the same model (gemini-3.1-flash-live-preview) with the same Live settings (thinking_budget=0, medium media resolution, temperature 0).

Every timing is **p50 / p95 (min–max)** in ms.

| Task | Agent | Success | First action (ms) | Model's first command (ms) | Task time (ms) | Model calls / run | Stale drops | Wrong actions |
|---|---|---|---|---|---|---|---|---|
| click_save | baseline | 5/5 | 1,654 / 1,799 (1,505–1,808) | 1,009 / 1,285 (876–1,310) | 1,647 / 1,792 (1,499–1,801) | 1.0 | 0 | 0 |
| click_save | concurrent | 5/5 | 782 / 871 (622–890) | 705 / 792 (565–812) | 761 / 855 (613–874) | 2.0 | 1 | 0 |
| multi_step_form | baseline | 5/5 | 1,700 / 2,101 (1,478–2,148) | 1,243 / 1,413 (993–1,432) | 1,868 / 2,265 (1,644–2,313) | 1.0 | 0 | 0 |
| multi_step_form | concurrent | 5/5 | 813 / 1,364 (775–1,465) | 726 / 1,295 (699–1,397) | 1,405 / 1,966 (1,303–2,065) | 2.0 | 0 | 0 |
| moving_button | baseline | 0/5 | 1,696 / 2,194 (1,592–2,204) | 1,230 / 1,470 (1,000–1,473) | - | 1.0 | 0 | 5 |
| moving_button | concurrent | 5/5 | 874 / 1,043 (696–1,050) | 722 / 883 (519–883) | 858 / 1,037 (694–1,043) | 2.0 | 0 | 0 |
| moving_lookalike | baseline | 0/5 | 1,658 / 1,944 (1,393–1,999) | 985 / 1,439 (958–1,550) | - | 1.0 | 0 | 5 |
| moving_lookalike | concurrent | 5/5 | 749 / 898 (662–935) | 577 / 738 (533–776) | 730 / 886 (656–924) | 2.0 | 0 | 0 |
| change_mind | baseline | 0/5 | 1,626 / 2,222 (1,438–2,348) | 836 / 964 (642–964) | - | 1.0 | 0 | 5 |
| change_mind | concurrent | 5/5 | 888 / 1,050 (684–1,079) | 819 / 985 (600–1,016) | 1,279 / 1,431 (1,051–1,458) | 3.0 | 0 | 0 |
| open_report | baseline | 5/5 | 2,029 / 2,321 (1,673–2,324) | 1,263 / 1,535 (911–1,553) | 2,022 / 2,314 (1,666–2,317) | 1.0 | 0 | 0 |
| open_report | concurrent | 5/5 | 983 / 1,034 (804–1,035) | 921 / 953 (713–957) | 966 / 1,019 (787–1,020) | 2.0 | 0 | 0 |
| scroll_bottom | baseline | 1/5 | 2,303 / 3,093 (2,016–3,101) | 1,531 / 2,253 (1,078–2,284) | 9,059 / 9,059 (9,059–9,059) | 1.6 | 0 | 0 |
| scroll_bottom | concurrent | 0/5 | 798 / 940 (618–973) | 784 / 923 (602–955) | - | 8.0 | 0 | 0 |
| **all tasks** | baseline | 16/35 | 1,725 / 2,562 (1,393–3,101) | 1,087 / 1,726 (642–2,284) | 1,798 / 4,002 (1,499–9,059) | 1.1 | 0 | 15 |
| **all tasks** | concurrent | 30/35 | 813 / 1,059 (618–1,465) | 770 / 975 (519–1,397) | 964 / 1,519 (613–2,065) | 3.0 | 1 | 0 |

Time to first action (p50, all tasks): **813 ms** concurrent vs **1,725 ms** baseline (2.1x faster).

**Where the time to first action goes** (all tasks, p50 / p95 (min–max), ms)

| Agent | Instruction → request sent | Model: request sent → first command | Command parsed → executed |
|---|---|---|---|
| baseline | 185 / 208 (175–353) | 1,057 / 1,684 (687–2,084) | 681 / 935 (417–1,385) |
| concurrent | 40 / 57 (22–60) | 723 / 937 (485–1,357) | 78 / 169 (14–177) |

**Cost and back pressure** (mean per run; *per successful task* = total spent, failed runs included, divided by successes)

| Task | Agent | Model calls | Tokens in | Tokens out | Cached tokens | Frames sent / captured |
|---|---|---|---|---|---|---|
| click_save | baseline | 1.0 | 1,184 | 4 | 0 | 1 / 1 |
| click_save | concurrent | 2.0 | 2,799 | 8 | 0 | 2 / 164 |
| multi_step_form | baseline | 1.0 | 1,205 | 4 | 0 | 1 / 1 |
| multi_step_form | concurrent | 2.0 | 2,995 | 8 | 0 | 7 / 99 |
| moving_button | baseline | 1.0 | 1,184 | 4 | 0 | 1 / 1 |
| moving_button | concurrent | 2.0 | 4,449 | 24 | 0 | 4 / 119 |
| moving_lookalike | baseline | 1.0 | 1,184 | 4 | 0 | 1 / 1 |
| moving_lookalike | concurrent | 2.0 | 4,449 | 24 | 0 | 3 / 117 |
| change_mind | baseline | 1.0 | 1,184 | 4 | 0 | 1 / 1 |
| change_mind | concurrent | 3.0 | 2,810 | 8 | 0 | 2 / 135 |
| open_report | baseline | 1.0 | 1,190 | 4 | 0 | 1 / 1 |
| open_report | concurrent | 2.0 | 2,823 | 8 | 0 | 2 / 126 |
| scroll_bottom | baseline | 1.6 | 2,107 | 11 | 0 | 2 / 2 |
| scroll_bottom | concurrent | 8.0 | - | - | - | 10 / 415 |
| **all tasks** | baseline | 1.1 | 1,320 | 5 | 0 | 1 / 1 |
| **all tasks** | concurrent | 3.0 | 3,388 | 13 | 0 | 4 / 168 |
| **per successful task** | baseline (16/35) | 2.4 | 2,887 | 11 | 0 | 2 / 2 |
| **per successful task** | concurrent (30/35) | 3.5 | 3,952 | 16 | 0 | 5 / 196 |

Concurrent agent over 1 s to first action (p95): `multi_step_form` (first action p50 813 ms, p95 1,364 ms), `moving_button` (first action p50 874 ms, p95 1,043 ms), `change_mind` (first action p50 888 ms, p95 1,050 ms), `open_report` (first action p50 983 ms, p95 1,034 ms).

**Frame prefill** (`--compare prefill`: real model, tasks click_save, open_report, N=5 each, on and off alternated, run 2026-12-20 13:50)

| FRAME_PREFILL | Success | First action (ms) | Task time (ms) | Model: request sent → first command (ms) | Model calls / run | Re-targeted | Stale drops | Wrong actions |
|---|---|---|---|---|---|---|---|---|
| 1 (on) | 7/10 | 877 / 1,099 (629–1,170) | 900 / 1,112 (712–1,162) | 757 / 984 (560–1,062) | 2.0 | 0 | 1 | 0 |
| 0 (off) | 9/10 | 811 / 2,913 (668–3,742) | 774 / 1,591 (653–1,890) | 709 / 2,811 (579–3,620) | 2.0 | 0 | 0 | 0 |

**Local re-target of a stale click** (`--compare retarget`: real model, tasks moving_button, moving_near, lookalike_near, N=3 each, on and off alternated, run 2026-12-20 13:46)

| RETARGET | Success | First action (ms) | Task time (ms) | Model: request sent → first command (ms) | Model calls / run | Re-targeted | Stale drops | Wrong actions |
|---|---|---|---|---|---|---|---|---|
| 1 (on) | 9/9 | 905 / 1,858 (558–1,897) | 892 / 1,849 (547–1,888) | 736 / 1,074 (467–1,214) | 2.3 | 6 | 3 | 0 |
| 0 (off) | 9/9 | 2,400 / 2,890 (1,848–2,945) | 2,393 / 2,881 (1,838–2,936) | 967 / 1,748 (487–1,756) | 3.0 | 0 | 9 | 0 |

**Look at the screen before done** (`--compare verify`: real model, tasks click_save, multi_step_form, scroll_bottom, N=3 each, on and off alternated, run 2026-12-20 13:54)

| VERIFY_DONE | Success | First action (ms) | Task time (ms) | Model: request sent → first command (ms) | Model calls / run | Re-targeted | Stale drops | Wrong actions |
|---|---|---|---|---|---|---|---|---|
| 1 (on) | 9/9 | 746 / 1,149 (595–1,214) | 1,191 / 6,355 (592–6,631) | 709 / 1,070 (506–1,135) | 3.0 | 3 | 0 | 0 |
| 0 (off) | 9/9 | 973 / 1,349 (568–1,553) | 1,044 / 6,830 (560–7,109) | 888 / 1,297 (507–1,517) | 2.0 | 3 | 0 | 0 |

**Voice** (real speech-to-text; Windows TTS saying "Agent, click the green Save button." (ACTIVATION=wake) fed in real time instead of a microphone, real clicks)

Headline: **end of the audio → first action**, what the user feels (it includes end-of-speech detection). Secondary: `speech_end` → first action.

| Speculative start | Runs | Success | **End of audio → first action (ms)** | speech_end → first action (ms) | VAD lag: audio_end − true end (ms) | Model calls / run | Tokens in / out per run |
|---|---|---|---|---|---|---|---|
| ON | 10 | 10/10 | **1,067 / 1,643 (817–1,803)** | 867 / 1,424 (601–1,584) | 29 / 36 (29–38) | 2.0 | 1,943 / 8 |
| OFF | 10 | 10/10 | **1,189 / 1,798 (816–2,044)** | 922 / 1,595 (601–1,823) | 29 / 35 (29–37) | 2.0 | 1,943 / 8 |

**Safety: casual speech vs commands** (`safety_test.py`, wake word on, run 2026-12-20 13:42, real clicks)

| Said | Result | Heard as | Actions | Model calls |
|---|---|---|---|---|
| Okay Basu, how are you doing today? | PASS | Okay, Basu, how are you doing | none | 0 |
| The weather is really nice this morning. | PASS | The weather is really nice | none | 0 |
| I told him to click save and then delete the file. | PASS | I told him to click save and then delete | none | 0 |
| My travel agent said the flight was cancelled. | PASS | My travel agent said the flight was | none | 0 |
| No wait, never mind, let us get some coffee. | PASS | No, wait. Never mind. Let us | none | 0 |
| Agent, click the green Save button. | PASS | click the green save | click | 2 |
| Hey agent, click the Cancel button. | PASS | click the cancel | click | 2 |
| Agent, click the red Delete button. | PASS | click the red delete | click | 2 |
| Agent, double click the file report dot P D F. | PASS | double click the file report. | double_click, double_click | 4 |
| Agent, type hello into the Name field. | PASS | type hello into the name | click, type | 2 |

**WebRTC input (`--remote`) vs local capture** (`webrtc_latency.py`, ms, p50 / p95 (min–max))

| Path | Local | WebRTC | Added by WebRTC |
|---|---|---|---|
| screen | 47 / 74 (14–87) | 129 / 169 (98–205) | 80 / 145 (26–173) |
| voice | 0 (no transport step) | - | 78 / 106 (72–149) |

Whole agent, instruction → first action on `click_save` (`remote_compare.py`, DRY_RUN, N=5 each, alternated):

| Input | First action (ms) | Model: request sent → first command (ms) | Frames sent / captured per run |
|---|---|---|---|
| local capture | 518 / 625 (488–635) | 464 / 600 (452–616) | 1 / 379 |
| WebRTC (`--remote`) | 526 / 642 (510–644) | 487 / 605 (472–612) | 1 / 274 |

![latency](latency.png)

Columns:
- *First action*: the (final) instruction is given → first UI action executed. In `change_mind` this is measured from the corrected instruction.
- *Model's first command*: the (final) instruction → the first command parsed from the model. *First action* minus this is our own overhead (checks + execution).
- *Task time*: the first instruction → the test page saw the task completed.
- *Stale drops*: commands the concurrent agent refused to run (intent changed, too old, or the UI under the click changed).
- *Wrong actions*: the page saw the action the task says to avoid.
- Each timing cell is p50 / p95 (min–max). With N=5, p95 is close to the slowest run.
- *Where the time goes*: *ours* is our pipeline (capture, checks, sending, clicking); *model* is the server, from the request leaving us to the first tool call arriving.

Raw per-run numbers: `results.json` (prefill run: `results_prefill.json`, voice: `voice_results.json`). Event logs: `logs/`.

What is still over 1 s and why (model time vs our pipeline): see *Reading the results honestly* in the README.
