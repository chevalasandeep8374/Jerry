# Wake word: Vosk vs openWakeWord on the user's voice

Run 2026-12-23 22:37. Recordings: bench/wake/record.py (not in git).

| Detector | "Hey Jerry" found | one breath + command | stop found | "Stop the music" stopped it | sound-alikes that fired | false events in normal talk |
|---|---|---|---|---|---|---|
| Vosk, Indian English model | 13/19 (420 ms after the end, max 480) | 5/5 (-340 ms after the end, max -160) | 16/20 (370 ms after the end, max 580) | 0/5 | 0/7 | 0 in 3.0 min |
| Vosk, US English model | 15/19 (240 ms after the end, max 400) | 5/5 (-400 ms after the end, max -340) | 16/20 (160 ms after the end, max 360) | 0/5 | 0/7 | 0 in 3.0 min |
| Vosk, both models (either one) | 15/19 (240 ms after the end, max 340) | 5/5 (-400 ms after the end, max -340) | 17/20 (160 ms after the end, max 360) | 0/5 | 0/7 | 0 in 3.0 min |
| openWakeWord + our classifier | 1/19 (220 ms after the end, max 220) | 0/5 | 11/20 (260 ms after the end, max 520) | 1/5 | 0/7 | 2 in 3.0 min |

Skipped 4 takes with no speech or a cut-off start: hey_jerry_03.wav, near_01.wav, near_02.wav, near_03.wav

Notes:
- Set 2 has no talk recording: its "normal talk" column uses set 1's 3 minutes.
- Vosk is not perfectly repeatable: on the same talk the US model sometimes hears one "stop"
  (a borderline "hey it ..."), sometimes none. A stop in IDLE does nothing.
- CPU, measured on the live microphone in a quiet room for 60 s (not in this script):
  one Vosk model 3.0% of one core, both models 5.7% of one core (0.4% of the whole CPU).
