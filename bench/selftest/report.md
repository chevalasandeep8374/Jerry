# SkyDive self-test

2026-12-21 09:37 · real clicks · blocks: ON, OFF, OFF, ON · synthetic voice (Windows text-to-speech) instead of a microphone · real model

**18 of 20 checks passed.**

|  | check | measured |
|---|---|---|
| PASS | a. All four loops alive in every command | observe 59.0, listen 17.6, infer 8.0, execute 0.6 turns per second |
| PASS | a. Within 60 ms of the click: new audio, a new capture, and the model is still streaming | 22 of 22 clicks |
| PASS | a. Listen keeps writing words while the model answers (user goes on talking) | 9 updates, 5 updates |
| PASS | b. Event-loop lag, overlay ON: p95 < 10 ms | p50 0.57 / p95 3.10 ms (14,264 timers) |
| PASS | b. Event-loop lag, overlay OFF: p95 < 10 ms | p50 0.57 / p95 3.09 ms (14,394 timers) |
| PASS | b. The overlay adds no lag (p95 difference < 1 ms) | +0.01 ms (the two OFF blocks alone: 2.99 and 3.19 ms) |
| PASS | c. About 30 captures per second (27 or more) | 29.4 FPS |
| PASS | c. Only changed frames are sent | 4,536 captured, 24 sent (0.5%) |
| PASS | d. The overlay is not in captured frames | 0.0% of its area differs from the desktop behind (excluded by Windows; with the protection off: 94%) |
| PASS | e. The focus never changed | 4,518 overlay updates, 0 changes |
| PASS | e. Pause, Resume and Stop work and keep the focus (real mouse clicks) | 6 presses |
| PASS | f. user stops speaking → first action, p50 < 1,000 ms | 946 ms (N=10 of 10) |
| **FAIL** | f. user stops speaking → first action, p95 < 1,000 ms | 1,090 ms, slowest 1,107 ms |
| PASS | f. instruction typed → first action, p50 < 1,000 ms | 680 ms (N=10 of 10) |
| PASS | f. instruction typed → first action, p95 < 1,000 ms | 886 ms, slowest 901 ms |
| **FAIL** | f. user goes on talking right after the command → first action < 1,000 ms (all blocks) | 2,162, 699, 697, 837 ms |
| PASS | f. The right button was clicked (all blocks) | 44 of 44 |
| PASS | g. voice: overlay ON − OFF is within noise | +42 ms (95% interval -67 to +154 ms) |
| PASS | g. typed: overlay ON − OFF is within noise | +64 ms (95% interval -136 to +180 ms) |
| PASS | Every model session and loop closed cleanly | 4 blocks |

### Heartbeats (overlay ON)

One turn = asyncio gave this loop the thread once.

| loop | turns | per second | p95 length (ms) | longest (ms) |
|---|---|---|---|---|
| observe | 8,773 | 59.0 | 0.59 | 7.5 |
| listen | 2,613 | 17.6 | 0.92 | 7.0 |
| infer | 1,196 | 8.0 | 3.23 | 26.1 |
| execute | 88 | 0.6 | 0.12 | 1.0 |

### Where the time goes

Median ms after the user stopped speaking (or after the typed text). The request can leave BEFORE the end of speech is certain: that is the speculative start.

| overlay | input | N | speech end noticed + transcript | request sent | first tool call parsed | action done (p50) | action done (p95) | range |
|---|---|---|---|---|---|---|---|---|
| ON | voice | 10 | 177 | 228 | 912 | 946 | 1,090 | 708 – 1,107 |
| ON | typed | 10 | 0 | 9 | 640 | 680 | 886 | 552 – 901 |
| OFF | voice | 10 | 174 | 229 | 872 | 904 | 1,231 | 726 – 1,432 |
| OFF | typed | 10 | 0 | 9 | 586 | 616 | 928 | 515 – 931 |

### One command, all four loops

![timeline](timeline.png)
