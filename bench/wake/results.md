# Wake word: Vosk vs openWakeWord on the user's voice

Run 2026-12-23 20:37. Recordings: bench/wake/record.py (not in git).

| Detector | "Hey Jerry" found | one breath + command | stop found | "Stop the music" stopped it | sound-alikes that fired | false events in normal talk | CPU |
|---|---|---|---|---|---|---|---|
| Vosk, Indian English model | 13/16 (400 ms after the end, max 480) | 5/5 (-340 ms after the end, max -160) | 12/12 (330 ms after the end, max 520) | 0/5 | 0/3 | 0 in 3.0 min | 1.7% of one core |
| Vosk, US English model | 15/16 (240 ms after the end, max 400) | 5/5 (-400 ms after the end, max -340) | 11/12 (160 ms after the end, max 340) | 0/5 | 0/3 | 0 in 3.0 min | 1.9% of one core |
| Vosk, both models (either one) | 15/16 (240 ms after the end, max 340) | 5/5 (-400 ms after the end, max -340) | 12/12 (170 ms after the end, max 340) | 0/5 | 0/3 | 0 in 3.0 min | 3.7% of one core |
| openWakeWord + our classifier | 1/16 (220 ms after the end, max 220) | 0/5 | 8/12 (240 ms after the end, max 520) | 1/5 | 0/3 | 2 in 3.0 min | 2.8% of one core |

Skipped 19 takes with no speech or a cut-off start: hey_jerry_03.wav, hey_jerry_15.wav, hey_jerry_17.wav, hey_jerry_18.wav, near_01.wav, near_02.wav, near_03.wav, near_07.wav, near_08.wav, near_09.wav, near_10.wav, sleep_01.wav, sleep_02.wav, sleep_03.wav, sleep_05.wav, stop_02.wav, stop_10.wav, stop_now_02.wav, stop_now_03.wav
