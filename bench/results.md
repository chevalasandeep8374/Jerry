# Benchmark results

Mode: **real model**, N=5 runs per task per agent, run on 2026-12-19 00:52. Both agents use the same model (gemini-3.1-flash-live-preview) with the same Live settings (thinking_budget=0, low media resolution, temperature 0).

Every timing is **p50 / p95 (min–max)** in ms.

| Task | Agent | Success | First action (ms) | Model's first command (ms) | Task time (ms) | Model calls / run | Stale drops | Wrong actions |
|---|---|---|---|---|---|---|---|---|
| click_save | baseline | 5/5 | 1,507 / 2,011 (1,309–2,119) | 924 / 1,372 (731–1,472) | 1,500 / 2,005 (1,303–2,112) | 1.0 | 0 | 0 |
| click_save | concurrent | 5/5 | 680 / 704 (542–704) | 598 / 651 (474–655) | 669 / 692 (522–693) | 2.0 | 0 | 0 |
| multi_step_form | baseline | 2/5 | 1,459 / 1,770 (1,369–1,791) | 969 / 1,329 (962–1,377) | 1,518 / 1,552 (1,481–1,556) | 1.0 | 0 | 0 |
| multi_step_form | concurrent | 4/5 | 743 / 796 (693–808) | 671 / 735 (625–748) | 921 / 943 (858–945) | 2.0 | 0 | 0 |
| moving_button | baseline | 0/5 | 1,912 / 2,202 (1,160–2,217) | 1,469 / 1,698 (739–1,712) | - | 1.0 | 0 | 5 |
| moving_button | concurrent | 5/5 | 1,279 / 1,583 (1,169–1,628) | 514 / 565 (488–569) | 1,274 / 1,576 (1,150–1,621) | 3.0 | 5 | 0 |
| moving_lookalike | baseline | 0/5 | 1,566 / 1,984 (1,243–2,084) | 989 / 1,553 (742–1,664) | - | 1.0 | 0 | 5 |
| moving_lookalike | concurrent | 5/5 | 1,372 / 2,610 (1,181–2,778) | 508 / 663 (453–681) | 1,363 / 2,603 (1,173–2,771) | 3.0 | 5 | 0 |
| change_mind | baseline | 0/5 | 931 / 1,062 (606–1,089) | 437 / 515 (208–523) | - | 1.0 | 0 | 5 |
| change_mind | concurrent | 5/5 | 631 / 696 (578–701) | 566 / 642 (494–647) | 1,041 / 1,093 (970–1,099) | 3.0 | 0 | 0 |
| open_report | baseline | 4/5 | 2,099 / 2,690 (1,280–2,800) | 1,498 / 2,034 (721–2,128) | 2,167 / 2,708 (1,419–2,791) | 1.0 | 0 | 0 |
| open_report | concurrent | 5/5 | 614 / 765 (545–802) | 544 / 687 (489–722) | 606 / 756 (536–794) | 2.0 | 0 | 0 |
| scroll_bottom | baseline | 0/5 | 1,431 / 2,229 (1,313–2,364) | 921 / 1,655 (772–1,764) | - | 1.0 | 0 | 0 |
| scroll_bottom | concurrent | 2/5 | 543 / 720 (532–720) | 523 / 693 (516–693) | 5,813 / 6,734 (4,790–6,837) | 4.6 | 0 | 0 |
| **all tasks** | baseline | 11/35 | 1,459 / 2,282 (606–2,800) | 962 / 1,728 (208–2,128) | 1,556 / 2,516 (1,303–2,791) | 1.0 | 0 | 15 |
| **all tasks** | concurrent | 31/35 | 704 / 1,721 (532–2,778) | 551 / 702 (453–748) | 1,002 / 3,780 (522–6,837) | 2.8 | 10 | 0 |

Time to first action (p50, all tasks): **704 ms** concurrent vs **1,459 ms** baseline (2.1x faster).

**Where the time to first action goes** (all tasks, p50 / p95 (min–max), ms)

| Agent | Instruction → request sent | Model: request sent → first command | Command parsed → executed |
|---|---|---|---|
| baseline | 140 / 172 (107–186) | 821 / 1,621 (574–2,008) | 492 / 706 (397–722) |
| concurrent | 4 / 6 (1–16) | 544 / 698 (449–744) | 59 / 81 (13–84) |

**Cost and back pressure** (mean per run; *per successful task* = total spent, failed runs included, divided by successes)

| Task | Agent | Model calls | Tokens in | Tokens out | Cached tokens | Frames sent / captured |
|---|---|---|---|---|---|---|
| click_save | baseline | 1.0 | 786 | 4 | 0 | 1 / 1 |
| click_save | concurrent | 2.0 | 1,783 | 8 | 0 | 2 / 118 |
| multi_step_form | baseline | 1.0 | 807 | 4 | 0 | 1 / 1 |
| multi_step_form | concurrent | 2.0 | 1,939 | 8 | 0 | 6 / 127 |
| moving_button | baseline | 1.0 | 786 | 4 | 0 | 1 / 1 |
| moving_button | concurrent | 3.0 | 1,784 | 8 | 0 | 4 / 130 |
| moving_lookalike | baseline | 1.0 | 786 | 4 | 0 | 1 / 1 |
| moving_lookalike | concurrent | 3.0 | 1,990 | 11 | 0 | 4 / 143 |
| change_mind | baseline | 1.0 | 786 | 4 | 0 | 1 / 1 |
| change_mind | concurrent | 3.0 | 1,793 | 8 | 0 | 2 / 138 |
| open_report | baseline | 1.0 | 792 | 4 | 0 | 1 / 1 |
| open_report | concurrent | 2.0 | 1,806 | 8 | 0 | 2 / 123 |
| scroll_bottom | baseline | 1.0 | 798 | 4 | 0 | 1 / 1 |
| scroll_bottom | concurrent | 4.6 | 2,105 | 11 | 0 | 7 / 205 |
| **all tasks** | baseline | 1.0 | 792 | 4 | 0 | 1 / 1 |
| **all tasks** | concurrent | 2.8 | 1,886 | 9 | 0 | 4 / 140 |
| **per successful task** | baseline (11/35) | 3.2 | 2,519 | 13 | 0 | 3 / 3 |
| **per successful task** | concurrent (31/35) | 3.2 | 2,129 | 10 | 0 | 4 / 159 |

Concurrent agent over 1 s to first action (p95): `moving_button` (first action p50 1,279 ms, p95 1,583 ms), `moving_lookalike` (first action p50 1,372 ms, p95 2,610 ms).

**Frame prefill** (`--compare prefill`: real model, tasks click_save, open_report, N=5 each, on and off alternated, run 2026-12-18 23:15)

| FRAME_PREFILL | Success | First action (ms) | Task time (ms) | Model: request sent → first command (ms) | Model calls / run | Re-targeted | Stale drops | Wrong actions |
|---|---|---|---|---|---|---|---|---|
| 1 (on) | 9/10 | 736 / 1,505 (605–1,976) | 713 / 1,560 (601–1,967) | 658 / 1,409 (540–1,916) | 1.0 | 0 | 0 | 0 |
| 0 (off) | 7/10 | 916 / 1,275 (641–1,349) | 903 / 1,216 (633–1,342) | 842 / 1,145 (586–1,184) | 1.0 | 0 | 0 | 0 |

**Local re-target of a stale click** (`--compare retarget`: real model, tasks moving_button, moving_lookalike, N=3 each, on and off alternated, run 2026-12-19 01:04)

| RETARGET | Success | First action (ms) | Task time (ms) | Model: request sent → first command (ms) | Model calls / run | Re-targeted | Stale drops | Wrong actions |
|---|---|---|---|---|---|---|---|---|
| 1 (on) | 6/6 | 1,275 / 1,394 (1,202–1,409) | 1,262 / 1,382 (1,187–1,397) | 543 / 577 (446–582) | 3.0 | 0 | 6 | 0 |
| 0 (off) | 6/6 | 1,322 / 1,858 (1,092–2,003) | 1,308 / 1,850 (1,084–1,992) | 532 / 602 (465–609) | 3.0 | 0 | 6 | 0 |

**Look at the screen before done** (`--compare verify`: real model, tasks click_save, multi_step_form, scroll_bottom, N=3 each, on and off alternated, run 2026-12-19 01:08)

| VERIFY_DONE | Success | First action (ms) | Task time (ms) | Model: request sent → first command (ms) | Model calls / run | Re-targeted | Stale drops | Wrong actions |
|---|---|---|---|---|---|---|---|---|
| 1 (on) | 7/8 | 662 / 781 (538–784) | 947 / 8,044 (528–8,434) | 638 / 705 (475–708) | 2.9 | 1 | 1 | 0 |
| 0 (off) | 3/7 | 729 / 790 (603–792) | 655 / 714 (589–720) | 658 / 695 (529–699) | 1.4 | 0 | 0 | 0 |

**Voice** (real speech-to-text; Windows TTS saying "Click the green Save button." fed in real time instead of a microphone, real clicks)

Headline: **end of the audio → first action**, what the user feels (it includes end-of-speech detection). Secondary: `speech_end` → first action.

| Speculative start | Runs | Success | **End of audio → first action (ms)** | speech_end → first action (ms) | VAD lag: audio_end − true end (ms) | Model calls / run | Tokens in / out per run |
|---|---|---|---|---|---|---|---|
| ON | 10 | 10/10 | **1,022 / 1,100 (938–1,112)** | 584 / 666 (487–700) | 105 / 111 (104–112) | 2.2 | 1,778 / 8 |
| OFF | 10 | 10/10 | **1,061 / 1,432 (861–1,524)** | 712 / 945 (534–988) | 108 / 118 (104–118) | 2.0 | 1,778 / 8 |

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
