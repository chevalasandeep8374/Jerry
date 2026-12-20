# Benchmark results

Mode: **real model**, N=5 runs per task per agent, run on 2026-12-20 13:33. Both agents use the same model (gemini-3.1-flash-live-preview) with the same Live settings (thinking_budget=0, low media resolution, temperature 0).

Every timing is **p50 / p95 (min–max)** in ms.

| Task | Agent | Success | First action (ms) | Model's first command (ms) | Task time (ms) | Model calls / run | Stale drops | Wrong actions |
|---|---|---|---|---|---|---|---|---|
| click_save | baseline | 5/5 | 2,115 / 2,137 (1,491–2,140) | 1,096 / 1,531 (828–1,624) | 2,114 / 2,139 (1,481–2,144) | 1.0 | 0 | 0 |
| click_save | concurrent | 5/5 | 892 / 1,337 (746–1,428) | 824 / 1,163 (706–1,228) | 877 / 1,326 (745–1,415) | 2.0 | 0 | 0 |
| multi_step_form | baseline | 5/5 | 2,027 / 2,380 (1,788–2,428) | 1,306 / 1,482 (983–1,493) | 2,104 / 2,458 (1,855–2,506) | 1.0 | 0 | 0 |
| multi_step_form | concurrent | 5/5 | 994 / 2,382 (840–2,725) | 912 / 2,311 (726–2,652) | 1,139 / 2,529 (1,075–2,874) | 2.0 | 1 | 0 |
| moving_button | baseline | 0/5 | 2,178 / 2,798 (1,995–2,943) | 1,310 / 1,722 (1,015–1,771) | - | 1.0 | 0 | 5 |
| moving_button | concurrent | 5/5 | 1,095 / 1,615 (951–1,656) | 988 / 1,504 (799–1,545) | 1,085 / 1,603 (941–1,643) | 2.0 | 1 | 0 |
| moving_lookalike | baseline | 0/5 | 1,614 / 2,131 (1,438–2,183) | 1,013 / 1,369 (846–1,411) | - | 1.0 | 0 | 4 |
| moving_lookalike | concurrent | 5/5 | 897 / 1,223 (770–1,281) | 786 / 1,107 (651–1,174) | 889 / 1,219 (761–1,278) | 2.0 | 1 | 0 |
| change_mind | baseline | 0/5 | 1,212 / 1,686 (1,042–1,793) | 534 / 837 (490–890) | - | 1.0 | 0 | 5 |
| change_mind | concurrent | 5/5 | 748 / 814 (691–828) | 690 / 745 (642–759) | 1,162 / 1,223 (1,083–1,238) | 3.0 | 1 | 0 |
| open_report | baseline | 4/5 | 2,060 / 2,909 (1,545–3,022) | 1,376 / 1,770 (869–1,775) | 2,254 / 2,926 (1,535–3,010) | 1.0 | 0 | 0 |
| open_report | concurrent | 5/5 | 801 / 866 (761–870) | 725 / 804 (705–812) | 841 / 1,947 (785–2,218) | 2.0 | 0 | 0 |
| scroll_bottom | baseline | 0/5 | 1,767 / 2,449 (1,657–2,537) | 1,136 / 1,780 (957–1,841) | - | 1.0 | 0 | 0 |
| scroll_bottom | concurrent | 4/5 | 906 / 1,369 (578–1,376) | 893 / 1,357 (566–1,364) | 7,547 / 11,625 (5,723–12,088) | 5.4 | 2 | 0 |
| **all tasks** | baseline | 14/35 | 1,995 / 2,659 (1,042–3,022) | 1,160 / 1,772 (490–1,841) | 2,109 / 2,683 (1,481–3,010) | 1.0 | 0 | 14 |
| **all tasks** | concurrent | 34/35 | 892 / 1,513 (578–2,725) | 799 / 1,419 (566–2,652) | 1,087 / 7,110 (745–12,088) | 2.6 | 6 | 0 |

Time to first action (p50, all tasks): **892 ms** concurrent vs **1,995 ms** baseline (2.2x faster).

**Where the time to first action goes** (all tasks, p50 / p95 (min–max), ms)

| Agent | Instruction → request sent | Model: request sent → first command | Command parsed → executed |
|---|---|---|---|
| baseline | 107 / 114 (91–123) | 1,126 / 1,668 (722–1,734) | 699 / 1,176 (482–1,247) |
| concurrent | 15 / 29 (8–53) | 777 / 1,411 (550–2,636) | 69 / 153 (12–200) |

**Cost and back pressure** (mean per run; *per successful task* = total spent, failed runs included, divided by successes)

| Task | Agent | Model calls | Tokens in | Tokens out | Cached tokens | Frames sent / captured |
|---|---|---|---|---|---|---|
| click_save | baseline | 1.0 | 869 | 4 | 0 | 1 / 1 |
| click_save | concurrent | 2.0 | 1,949 | 8 | 0 | 2 / 177 |
| multi_step_form | baseline | 1.0 | 890 | 4 | 0 | 1 / 1 |
| multi_step_form | concurrent | 2.0 | 2,105 | 8 | 0 | 3 / 287 |
| moving_button | baseline | 1.0 | 869 | 4 | 0 | 1 / 1 |
| moving_button | concurrent | 2.0 | 3,062 | 24 | 0 | 3 / 298 |
| moving_lookalike | baseline | 1.0 | 869 | 4 | 0 | 1 / 1 |
| moving_lookalike | concurrent | 2.0 | 3,062 | 24 | 0 | 3 / 277 |
| change_mind | baseline | 1.0 | 869 | 4 | 0 | 1 / 1 |
| change_mind | concurrent | 3.0 | 1,959 | 8 | 0 | 2 / 259 |
| open_report | baseline | 1.0 | 875 | 4 | 0 | 1 / 1 |
| open_report | concurrent | 2.0 | 2,198 | 12 | 0 | 2 / 163 |
| scroll_bottom | baseline | 1.0 | 881 | 4 | 0 | 1 / 1 |
| scroll_bottom | concurrent | 5.4 | 2,009 | 8 | 0 | 9 / 387 |
| **all tasks** | baseline | 1.0 | 875 | 4 | 0 | 1 / 1 |
| **all tasks** | concurrent | 2.6 | 2,335 | 13 | 0 | 3 / 264 |
| **per successful task** | baseline (14/35) | 2.5 | 2,186 | 10 | 0 | 2 / 2 |
| **per successful task** | concurrent (34/35) | 2.7 | 2,404 | 13 | 0 | 4 / 272 |

Concurrent agent over 1 s to first action (p95): `click_save` (first action p50 892 ms, p95 1,337 ms), `multi_step_form` (first action p50 994 ms, p95 2,382 ms), `moving_button` (first action p50 1,095 ms, p95 1,615 ms), `moving_lookalike` (first action p50 897 ms, p95 1,223 ms), `scroll_bottom` (first action p50 906 ms, p95 1,369 ms).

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
