# Tokens per model turn in a long session (bench/test_memory_tokens.py)

Real model, DRY_RUN=1. Each turn: instruction + Jerry's memory summary + the newest screenshot (768x432). Not the whole history.

| turn | instruction | memory (chars) | input tokens | output tokens |
|---|---|---|---|---|
| 1 | click Save | 0 | 1103 | 4 |
| 2 | click Cancel | 20 | 1111 | 4 |
| 3 | type Ravi in the name field | 27 | 1117 | 4 |
| 4 | click the search box | 152 | 1150 | 4 |
| 5 | type lo-fi music | 140 | 1146 | 4 |
| 6 | tick I agree to the terms | 41 | 1121 | 4 |
| 7 | click Delete | 41 | 1117 | 4 |
| 8 | double-click notes.txt | 41 | 1121 | 4 |
| 9 | open report.pdf | 48 | 1120 | 4 |
| 10 | click the Moving button | 55 | 1121 | 4 |
| 11 | click Save | 147 | 1143 | 4 |
| 12 | click Cancel | 125 | 1138 | 4 |
| 13 | type hello in the name field | 41 | 1121 | 4 |
| 14 | click it again | 41 | 1118 | 4 |
| 15 | click the Save button | 41 | 1119 | 4 |
| 16 | click Cancel | 41 | 1117 | 4 |

First third: [1103, 1111, 1117, 1150, 1146], last third: [1138, 1121, 1118, 1119, 1117]. Flat: they do not grow.
