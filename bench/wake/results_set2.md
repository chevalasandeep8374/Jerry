# Wake word: Vosk vs openWakeWord on the user's voice

Run 2026-12-23 22:41. Recordings: bench/wake/record.py (not in git).

| Detector | "Hey Jerry" found | one breath + command | stop found | "Stop the music" stopped it | sound-alikes that fired | false events in normal talk |
|---|---|---|---|---|---|---|
| Vosk, Indian English model | 15/20 (300 ms after the end, max 520) | 2/5 (-230 ms after the end, max -200) | 20/20 (330 ms after the end, max 540) | 0/5 | 1/10 | 0 in 3.0 min |
| Vosk, US English model | 16/20 (240 ms after the end, max 340) | 5/5 (-200 ms after the end, max -120) | 19/20 (120 ms after the end, max 360) | 0/5 | 2/10 | 0 in 3.0 min |
| Vosk, both models (either one) | 18/20 (210 ms after the end, max 340) | 5/5 (-260 ms after the end, max -120) | 20/20 (110 ms after the end, max 360) | 0/5 | 2/10 | 0 in 3.0 min |
| openWakeWord + our classifier | 0/20 | 0/5 | 16/20 (250 ms after the end, max 460) | 1/5 | 0/10 | 2 in 3.0 min |

No takes skipped.

Notes:
- Set 2 has no talk recording: its "normal talk" column uses set 1's 3 minutes.
- Vosk is not perfectly repeatable: on the same talk the US model sometimes hears one "stop"
  (a borderline "hey it ..."), sometimes none. A stop in IDLE does nothing.
- CPU, measured on the live microphone in a quiet room for 60 s (not in this script):
  one Vosk model 3.0% of one core, both models 5.7% of one core (0.4% of the whole CPU).
