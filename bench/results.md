# Benchmark results

Mode: **real model**, N=5 runs per task per agent, run on 2026-12-31 16:14. Both agents use the same model (gemini-3.1-flash-live-preview) with the same Live settings (thinking_budget=0, medium media resolution, temperature 0).

Every timing is **p50 / p95 (min–max)** in ms.

| Task | Agent | Success | First action (ms) | Model's first command (ms) | Task time (ms) | Model calls / run | Stale drops | Wrong actions |
|---|---|---|---|---|---|---|---|---|
| click_save | baseline | 5/5 | 2,025 / 2,556 (1,814–2,658) | 1,140 / 1,898 (960–2,057) | 2,034 / 2,550 (1,814–2,653) | 1.0 | 0 | 0 |
| click_save | concurrent | 5/5 | 926 / 1,055 (801–1,063) | 863 / 959 (724–963) | 927 / 1,056 (766–1,066) | 2.0 | 0 | 0 |
| multi_step_form | baseline | 5/5 | 2,385 / 3,388 (2,167–3,590) | 1,718 / 2,338 (1,366–2,432) | 2,480 / 4,178 (2,249–4,519) | 1.0 | 0 | 0 |
| multi_step_form | concurrent | 5/5 | 938 / 1,085 (714–1,086) | 876 / 995 (659–1,012) | 1,221 / 1,949 (981–2,090) | 2.0 | 0 | 0 |
| moving_button | baseline | 0/5 | 2,089 / 2,396 (1,605–2,459) | 1,216 / 1,561 (935–1,617) | - | 1.0 | 0 | 5 |
| moving_button | concurrent | 5/5 | 987 / 1,391 (798–1,475) | 910 / 1,258 (698–1,343) | 987 / 1,382 (792–1,466) | 2.0 | 0 | 0 |
| moving_lookalike | baseline | 0/5 | 1,949 / 2,324 (1,606–2,371) | 1,120 / 1,504 (950–1,523) | - | 1.0 | 0 | 5 |
| moving_lookalike | concurrent | 5/5 | 804 / 906 (643–915) | 707 / 771 (552–782) | 798 / 893 (636–903) | 2.0 | 0 | 0 |
| change_mind | baseline | 0/5 | 1,382 / 1,652 (1,240–1,705) | 699 / 804 (472–815) | - | 1.0 | 0 | 5 |
| change_mind | concurrent | 5/5 | 804 / 838 (753–842) | 735 / 754 (704–755) | 1,215 / 1,256 (1,142–1,260) | 3.0 | 0 | 0 |
| open_report | baseline | 5/5 | 2,194 / 2,488 (1,685–2,544) | 1,081 / 1,675 (1,048–1,710) | 2,194 / 2,482 (1,676–2,534) | 1.0 | 0 | 0 |
| open_report | concurrent | 5/5 | 896 / 1,073 (603–1,105) | 817 / 998 (528–1,030) | 885 / 1,061 (592–1,092) | 2.0 | 0 | 0 |
| scroll_bottom | baseline | 0/5 | 1,993 / 2,289 (1,930–2,322) | 1,311 / 1,506 (1,093–1,528) | - | 1.0 | 0 | 0 |
| scroll_bottom | concurrent | 4/5 | 757 / 4,406 (604–5,039) | 741 / 4,385 (590–5,018) | 4,889 / 8,114 (3,758–8,598) | 4.6 | 0 | 0 |
| **all tasks** | baseline | 15/35 | 2,089 / 2,613 (1,240–3,590) | 1,140 / 2,002 (472–2,432) | 2,249 / 3,326 (1,676–4,519) | 1.0 | 0 | 15 |
| **all tasks** | concurrent | 34/35 | 856 / 1,234 (603–5,039) | 752 / 1,139 (528–5,018) | 1,032 / 4,743 (592–8,598) | 2.5 | 0 | 0 |

Time to first action (p50, all tasks): **856 ms** concurrent vs **2,089 ms** baseline (2.4x faster).

**Where the time to first action goes** (all tasks, p50 / p95 (min–max), ms)

| Agent | Instruction → request sent | Model: request sent → first command | Command parsed → executed |
|---|---|---|---|
| baseline | 113 / 359 (95–915) | 1,158 / 1,768 (828–1,871) | 763 / 1,135 (473–1,230) |
| concurrent | 31 / 50 (14–120) | 731 / 1,102 (492–4,989) | 76 / 143 (14–160) |

**Cost and back pressure** (mean per run; *per successful task* = total spent, failed runs included, divided by successes)

| Task | Agent | Model calls | Tokens in | Tokens out | Cached tokens | Frames sent / captured |
|---|---|---|---|---|---|---|
| click_save | baseline | 1.0 | 1,214 | 4 | 0 | 1 / 1 |
| click_save | concurrent | 2.0 | 2,859 | 8 | 0 | 2 / 165 |
| multi_step_form | baseline | 1.0 | 1,235 | 4 | 0 | 1 / 1 |
| multi_step_form | concurrent | 2.0 | 3,055 | 8 | 0 | 6 / 160 |
| moving_button | baseline | 1.0 | 1,214 | 4 | 0 | 1 / 1 |
| moving_button | concurrent | 2.0 | 4,539 | 24 | 0 | 3 / 178 |
| moving_lookalike | baseline | 1.0 | 1,214 | 4 | 0 | 1 / 1 |
| moving_lookalike | concurrent | 2.0 | 4,539 | 24 | 0 | 3 / 172 |
| change_mind | baseline | 1.0 | 1,214 | 4 | 0 | 1 / 1 |
| change_mind | concurrent | 3.0 | 2,870 | 8 | 0 | 2 / 167 |
| open_report | baseline | 1.0 | 1,220 | 4 | 0 | 1 / 1 |
| open_report | concurrent | 2.0 | 2,883 | 8 | 0 | 2 / 161 |
| scroll_bottom | baseline | 1.0 | 1,226 | 4 | 0 | 1 / 1 |
| scroll_bottom | concurrent | 4.6 | 2,963 | 8 | 0 | 7 / 336 |
| **all tasks** | baseline | 1.0 | 1,219 | 4 | 0 | 1 / 1 |
| **all tasks** | concurrent | 2.5 | 3,399 | 13 | 0 | 4 / 191 |
| **per successful task** | baseline (15/35) | 2.3 | 2,845 | 9 | 0 | 2 / 2 |
| **per successful task** | concurrent (34/35) | 2.6 | 3,499 | 13 | 0 | 4 / 197 |

Concurrent agent over 1 s to first action (p95): `click_save` (first action p50 926 ms, p95 1,055 ms), `multi_step_form` (first action p50 938 ms, p95 1,085 ms), `moving_button` (first action p50 987 ms, p95 1,391 ms), `open_report` (first action p50 896 ms, p95 1,073 ms), `scroll_bottom` (first action p50 757 ms, p95 4,406 ms).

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
