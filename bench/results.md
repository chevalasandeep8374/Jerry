# Benchmark results

Mode: **real model**, N=5 runs per task per agent, run on 2026-12-23 02:18. Both agents use the same model (gemini-3.1-flash-live-preview) with the same Live settings (thinking_budget=0, medium media resolution, temperature 0).

Every timing is **p50 / p95 (min–max)** in ms.

| Task | Agent | Success | First action (ms) | Model's first command (ms) | Task time (ms) | Model calls / run | Stale drops | Wrong actions |
|---|---|---|---|---|---|---|---|---|
| click_save | baseline | 5/5 | 1,357 / 1,840 (1,180–1,905) | 901 / 1,244 (754–1,326) | 1,352 / 1,835 (1,175–1,900) | 1.0 | 0 | 0 |
| click_save | concurrent | 5/5 | 566 / 711 (541–722) | 511 / 644 (485–655) | 554 / 705 (531–717) | 2.0 | 0 | 0 |
| multi_step_form | baseline | 5/5 | 1,413 / 1,540 (1,317–1,546) | 910 / 969 (886–972) | 1,523 / 1,646 (1,418–1,651) | 1.0 | 0 | 0 |
| multi_step_form | concurrent | 5/5 | 758 / 769 (720–769) | 681 / 709 (648–710) | 960 / 969 (918–971) | 2.0 | 0 | 0 |
| moving_button | baseline | 0/5 | 1,260 / 1,390 (1,164–1,410) | 750 / 969 (707–994) | - | 1.0 | 0 | 5 |
| moving_button | concurrent | 5/5 | 764 / 803 (619–805) | 647 / 683 (486–689) | 756 / 796 (610–799) | 2.0 | 0 | 0 |
| moving_lookalike | baseline | 0/5 | 1,244 / 1,609 (1,197–1,629) | 784 / 931 (729–936) | - | 1.0 | 0 | 5 |
| moving_lookalike | concurrent | 5/5 | 654 / 765 (624–790) | 528 / 638 (498–655) | 641 / 756 (614–780) | 2.0 | 0 | 0 |
| change_mind | baseline | 0/5 | 817 / 1,440 (597–1,579) | 301 / 993 (150–1,154) | - | 1.0 | 0 | 5 |
| change_mind | concurrent | 5/5 | 676 / 708 (588–714) | 591 / 643 (530–647) | 1,064 / 1,100 (970–1,104) | 3.0 | 0 | 0 |
| open_report | baseline | 5/5 | 1,225 / 1,495 (1,127–1,534) | 743 / 898 (694–908) | 1,219 / 1,489 (1,121–1,528) | 1.0 | 0 | 0 |
| open_report | concurrent | 5/5 | 680 / 1,256 (581–1,363) | 626 / 1,201 (518–1,309) | 670 / 1,255 (573–1,365) | 2.0 | 0 | 0 |
| scroll_bottom | baseline | 0/5 | 1,217 / 1,402 (1,149–1,409) | 754 / 765 (722–768) | - | 1.6 | 0 | 0 |
| scroll_bottom | concurrent | 5/5 | 553 / 635 (505–648) | 538 / 622 (492–635) | 5,716 / 6,804 (4,796–6,978) | 5.6 | 1 | 0 |
| **all tasks** | baseline | 15/35 | 1,307 / 1,595 (597–1,905) | 784 / 1,042 (150–1,326) | 1,418 / 1,725 (1,121–1,900) | 1.1 | 0 | 15 |
| **all tasks** | concurrent | 35/35 | 667 / 812 (505–1,363) | 600 / 728 (485–1,309) | 799 / 5,834 (531–6,978) | 2.7 | 1 | 0 |

Time to first action (p50, all tasks): **667 ms** concurrent vs **1,307 ms** baseline (2.0x faster).

**Where the time to first action goes** (all tasks, p50 / p95 (min–max), ms)

| Agent | Instruction → request sent | Model: request sent → first command | Command parsed → executed |
|---|---|---|---|
| baseline | 135 / 153 (114–157) | 685 / 832 (565–1,194) | 482 / 670 (407–693) |
| concurrent | 31 / 55 (17–58) | 561 / 690 (451–1,262) | 66 / 134 (13–145) |

**Cost and back pressure** (mean per run; *per successful task* = total spent, failed runs included, divided by successes)

| Task | Agent | Model calls | Tokens in | Tokens out | Cached tokens | Frames sent / captured |
|---|---|---|---|---|---|---|
| click_save | baseline | 1.0 | 1,107 | 4 | 0 | 1 / 1 |
| click_save | concurrent | 2.0 | 2,645 | 8 | 0 | 2 / 128 |
| multi_step_form | baseline | 1.0 | 1,128 | 4 | 0 | 1 / 1 |
| multi_step_form | concurrent | 2.0 | 2,841 | 8 | 0 | 6 / 130 |
| moving_button | baseline | 1.0 | 1,107 | 4 | 0 | 1 / 1 |
| moving_button | concurrent | 2.0 | 4,218 | 24 | 0 | 3 / 141 |
| moving_lookalike | baseline | 1.0 | 1,107 | 4 | 0 | 1 / 1 |
| moving_lookalike | concurrent | 2.0 | 4,218 | 24 | 0 | 3 / 140 |
| change_mind | baseline | 1.0 | 1,107 | 4 | 0 | 1 / 1 |
| change_mind | concurrent | 3.0 | 2,656 | 8 | 0 | 2 / 142 |
| open_report | baseline | 1.0 | 1,113 | 4 | 0 | 1 / 1 |
| open_report | concurrent | 2.0 | 2,669 | 8 | 0 | 2 / 142 |
| scroll_bottom | baseline | 1.6 | 1,984 | 11 | 0 | 2 / 2 |
| scroll_bottom | concurrent | 5.6 | 3,075 | 11 | 0 | 9 / 249 |
| **all tasks** | baseline | 1.1 | 1,236 | 5 | 0 | 1 / 1 |
| **all tasks** | concurrent | 2.7 | 3,189 | 13 | 0 | 4 / 153 |
| **per successful task** | baseline (15/35) | 2.5 | 2,884 | 12 | 0 | 3 / 3 |
| **per successful task** | concurrent (35/35) | 2.7 | 3,189 | 13 | 0 | 4 / 153 |

Concurrent agent over 1 s to first action (p95): `open_report` (first action p50 680 ms, p95 1,256 ms).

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
