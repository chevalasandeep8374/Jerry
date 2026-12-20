# SkyDive self-test

2026-12-20 21:37 · real clicks · blocks: ON, OFF, OFF, ON · synthetic voice (Windows text-to-speech) instead of a microphone · real model

**16 of 19 checks passed.**

|  | check | measured |
|---|---|---|
| PASS | a. All four loops alive in every command | observe 58.9, listen 17.5, infer 7.8, execute 0.6 turns per second |
| PASS | a. Within 60 ms of the click: new audio, a new capture, and the model is still streaming | 22 of 22 clicks |
| PASS | a. Listen keeps writing words while the model answers (user goes on talking) | 8 updates, 7 updates |
| PASS | b. Event-loop lag, overlay ON: p95 < 10 ms | p50 0.52 / p95 2.16 ms (15,046 timers) |
| **FAIL** | b. Event-loop lag, overlay OFF: p95 < 10 ms | p50 1.07 / p95 12.49 ms (12,503 timers) |
| PASS | b. The overlay adds no lag (p95 difference < 1 ms) | -10.33 ms (the two OFF blocks alone: 11.96 and 12.87 ms) |
| PASS | c. About 30 captures per second (27 or more) | 29.4 FPS |
| PASS | c. Only changed frames are sent | 4,697 captured, 26 sent (0.6%) |
| PASS | d. The overlay is not in captured frames | 0.0% of its area differs from the desktop behind (excluded by Windows; with the protection off: 95%) |
| PASS | e. The focus never changed | 4,684 overlay updates, 0 changes |
| PASS | e. Pause, Resume and Stop work and keep the focus (real mouse clicks) | 6 presses |
| PASS | f. user stops speaking → first action, p50 < 1,000 ms | 996 ms (N=10 of 10) |
| **FAIL** | f. user stops speaking → first action, p95 < 1,000 ms | 1,088 ms, slowest 1,118 ms |
| PASS | f. instruction typed → first action, p50 < 1,000 ms | 714 ms (N=10 of 10) |
| PASS | f. instruction typed → first action, p95 < 1,000 ms | 880 ms, slowest 882 ms |
| **FAIL** | f. The right button was clicked (all blocks) | 33 of 44 |
| PASS | g. voice: overlay ON − OFF is within noise | -84 ms (95% interval -244 to +37 ms) |
| PASS | g. typed: overlay ON − OFF is within noise | -92 ms (95% interval -388 to +82 ms) |
| PASS | Every model session and loop closed cleanly | 4 blocks |

### Heartbeats (overlay ON)

One turn = asyncio gave this loop the thread once.

| loop | turns | per second | p95 length (ms) | longest (ms) |
|---|---|---|---|---|
| observe | 9,074 | 58.9 | 0.50 | 2.2 |
| listen | 2,704 | 17.5 | 0.76 | 6.7 |
| infer | 1,204 | 7.8 | 1.06 | 22.0 |
| execute | 88 | 0.6 | 0.13 | 0.3 |

### Where the time goes

Median ms after the user stopped speaking (or after the typed text). The request can leave BEFORE the end of speech is certain: that is the speculative start.

| overlay | input | N | speech end noticed + transcript | request sent | first tool call parsed | action done (p50) | action done (p95) | range |
|---|---|---|---|---|---|---|---|---|
| ON | voice | 10 | 172 | 224 | 970 | 996 | 1,088 | 829 – 1,118 |
| ON | typed | 10 | 0 | 8 | 682 | 714 | 880 | 561 – 882 |
| OFF | voice | 10 | 168 | 245 | 1,026 | 1,080 | 1,301 | 715 – 1,328 |
| OFF | typed | 10 | 1 | 30 | 776 | 806 | 1,411 | 609 – 1,477 |

### One command, all four loops

![timeline](timeline.png)
