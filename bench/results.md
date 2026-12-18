# Benchmark results

Mode: **real model**, N=5 runs per task per agent, run on 2026-12-18 23:09. Both agents use the same model (gemini-3.1-flash-live-preview) with the same Live settings (thinking_budget=0, low media resolution, temperature 0).

Every timing is **p50 / p95 (min–max)** in ms.

| Task | Agent | Success | First action (ms) | Model's first command (ms) | Task time (ms) | Model calls / run | Stale drops | Wrong actions |
|---|---|---|---|---|---|---|---|---|
| click_save | baseline | 5/5 | 1,576 / 2,488 (1,453–2,507) | 1,018 / 1,964 (746–2,091) | 1,569 / 2,484 (1,445–2,504) | 1.0 | 0 | 0 |
| click_save | concurrent | 5/5 | 650 / 781 (600–787) | 594 / 719 (507–726) | 643 / 766 (596–771) | 1.0 | 0 | 0 |
| multi_step_form | baseline | 1/5 | 1,835 / 2,903 (1,458–2,996) | 1,198 / 2,165 (993–2,374) | 3,085 / 3,085 (3,085–3,085) | 1.0 | 0 | 0 |
| multi_step_form | concurrent | 2/5 | 803 / 1,519 (775–1,691) | 727 / 1,439 (700–1,613) | 1,036 / 1,039 (1,034–1,039) | 1.0 | 0 | 0 |
| moving_button | baseline | 0/5 | 1,538 / 1,825 (1,225–1,863) | 964 / 1,106 (812–1,111) | - | 1.0 | 0 | 5 |
| moving_button | concurrent | 5/5 | 1,792 / 2,244 (1,361–2,356) | 728 / 895 (662–932) | 1,784 / 2,233 (1,354–2,342) | 2.0 | 5 | 0 |
| change_mind | baseline | 0/5 | 1,097 / 1,539 (829–1,619) | 306 / 827 (222–929) | - | 1.0 | 0 | 5 |
| change_mind | concurrent | 5/5 | 753 / 830 (618–834) | 695 / 770 (562–773) | 1,149 / 1,218 (1,007–1,225) | 2.0 | 0 | 0 |
| open_report | baseline | 3/5 | 1,769 / 2,079 (1,594–2,150) | 1,096 / 1,199 (866–1,210) | 1,762 / 1,786 (1,594–1,788) | 1.0 | 0 | 0 |
| open_report | concurrent | 5/5 | 689 / 917 (521–970) | 614 / 852 (472–908) | 674 / 905 (509–958) | 1.0 | 0 | 0 |
| scroll_bottom | baseline | 0/5 | 2,081 / 2,272 (1,788–2,302) | 1,343 / 1,441 (1,048–1,451) | - | 1.0 | 0 | 0 |
| scroll_bottom | concurrent | 0/5 | 736 / 1,539 (574–1,727) | 719 / 1,505 (551–1,690) | - | 1.0 | 0 | 0 |
| **all tasks** | baseline | 9/30 | 1,671 / 2,521 (829–2,996) | 1,047 / 1,838 (222–2,374) | 1,762 / 2,852 (1,445–3,085) | 1.0 | 0 | 10 |
| **all tasks** | concurrent | 22/30 | 781 / 1,795 (521–2,356) | 697 / 1,307 (472–1,690) | 1,020 / 1,797 (509–2,342) | 1.3 | 5 | 0 |

Time to first action (p50, all tasks): **781 ms** concurrent vs **1,671 ms** baseline (2.1x faster).

**Where the time to first action goes** (all tasks, p50 / p95 (min–max), ms)

| Agent | Instruction → request sent | Model: request sent → first command | Command parsed → executed |
|---|---|---|---|
| baseline | 163 / 228 (131–423) | 924 / 1,767 (541–2,206) | 679 / 979 (413–1,486) |
| concurrent | 2 / 7 (1–10) | 695 / 1,305 (471–1,686) | 62 / 90 (17–103) |

**Cost and back pressure** (mean per run)

| Task | Agent | Model calls | Tokens in | Tokens out | Cached tokens | Frames sent / captured |
|---|---|---|---|---|---|---|
| click_save | baseline | 1.0 | - | - | - | - / - |
| click_save | concurrent | 1.0 | - | - | - | - / - |
| multi_step_form | baseline | 1.0 | - | - | - | - / - |
| multi_step_form | concurrent | 1.0 | - | - | - | - / - |
| moving_button | baseline | 1.0 | - | - | - | - / - |
| moving_button | concurrent | 2.0 | - | - | - | - / - |
| change_mind | baseline | 1.0 | - | - | - | - / - |
| change_mind | concurrent | 2.0 | - | - | - | - / - |
| open_report | baseline | 1.0 | - | - | - | - / - |
| open_report | concurrent | 1.0 | - | - | - | - / - |
| scroll_bottom | baseline | 1.0 | - | - | - | - / - |
| scroll_bottom | concurrent | 1.0 | - | - | - | - / - |
| **all tasks** | baseline | 1.0 | - | - | - | - / - |
| **all tasks** | concurrent | 1.3 | - | - | - | - / - |

Tokens: `-` = the model client did not log `model_usage` in these runs.

Concurrent agent over 1 s to first action (p95): `multi_step_form` (first action p50 803 ms, p95 1,519 ms), `moving_button` (first action p50 1,792 ms, p95 2,244 ms), `scroll_bottom` (first action p50 736 ms, p95 1,539 ms).

**Frame prefill** (`--compare prefill`: real model, tasks click_save, open_report, N=5 each, on and off alternated)

| FRAME_PREFILL | Success | First action (ms) | Task time (ms) | Model: request sent → first command (ms) | Model calls / run | Re-targeted | Stale drops | Wrong actions |
|---|---|---|---|---|---|---|---|---|
| 1 (on) | 9/10 | 736 / 1,505 (605–1,976) | 713 / 1,560 (601–1,967) | 658 / 1,409 (540–1,916) | 1.0 | 0 | 0 | 0 |
| 0 (off) | 7/10 | 916 / 1,275 (641–1,349) | 903 / 1,216 (633–1,342) | 842 / 1,145 (586–1,184) | 1.0 | 0 | 0 | 0 |

**Voice** (real speech-to-text; Windows TTS saying "Click the green Save button." fed in real time instead of a microphone, real clicks)

Headline: **end of the audio → first action**, what the user feels (it includes end-of-speech detection). Secondary: `speech_end` → first action.

| Speculative start | Runs | Success | **End of audio → first action (ms)** | speech_end → first action (ms) | VAD lag: audio_end − true end (ms) | Model calls / run | Tokens in / out per run |
|---|---|---|---|---|---|---|---|
| ON | 5 | 5/5 | **1,380 / 1,954 (1,256–2,060)** | 635 / 1,241 (571–1,341) | - | 3.0 | - / - |
| OFF | 5 | 5/5 | **1,453 / 2,151 (1,186–2,265)** | 731 / 932 (516–979) | - | 1.0 | - / - |

**WebRTC input (`--remote`) vs local capture** (`webrtc_latency.py`, ms, p50 / p95 (min–max))

| Path | Local | WebRTC | Added by WebRTC |
|---|---|---|---|
| screen | 48 / 82 (16–91) | 129 / 297 (77–434) | 80 / 252 (5–366) |
| voice | 0 (no transport step) | - | 79 / 89 (71–93) |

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
