# Testing Jerry with Freefall's tests: final report

Branch `freefall-tests`, 2026-12-28. Freefall 0.3.1 (MIT, Copyright (c) 2026 Freefall contributors)
was read as test material only. Jerry's code was not replaced by Freefall's code: the adapted tests
call Jerry's own functions through a small adapter (`tests/test_sets/jerry_adapter.py`).
Freefall's code was never run or installed. Its published numbers are not compared here.

Run everything offline (no API key used, nothing clicked, about 3 minutes):

```
python -m pytest
```

## 1. What was taken from Freefall

Freefall has 291 test files. Every file is listed with its decision and the reason in
[INVENTORY.md](INVENTORY.md).

| Decision | Files | What it means |
|---|---:|---|
| Adapted | 12 | Freefall's cases and data, run against Jerry's real code |
| Rewritten | 23 | Freefall's idea, written again for Jerry's design and Windows |
| Skipped | 256 | macOS-only (Accessibility, AppleScript, Mac app), or a Freefall feature Jerry does not have (its providers, CLI, installer, MCP, routines, ...) |

What came out of it:
- **14 test files** in `tests/test_sets/`: safety (what must ask and what must not), the
  approval flow, repeated clicks, stale elements, links, coordinates, change detection, everyday
  instant commands, local voice, secrets in logs, log replay, element picking, benchmark findings.
- **Data copied** (MIT notice kept): 16 synthetic voice clips, the word and button lists from its
  safety tests, and 22 of its planner cases converted to Windows (`data/element_cases.json`).
- **3 benchmarks** in `bench/test_sets/`: `element_pick.py` (real model picks the element),
  `voice_clips.py` (real speech-to-text on the clips), `replay.py` (latency per stage from any log).
- **Credit**: `THIRD_PARTY_NOTICES.md` and the Credits section of the README.

## 2. Test results

| | Passed | Failed | Expected to fail (xfail) |
|---|---:|---:|---:|
| First run, before any fix | 342 | 157 | 1 |
| Now | **530** | **7** | **4** |

Jerry's own 16 offline test suites run inside the same command and all pass.

The 4 expected failures are places where Jerry differs from Freefall **on purpose**:
"type hello world" goes to the model, a "Book" button asks first, and the "Reply" and "Forward"
buttons do not ask (the Send click does).

No test was weakened or deleted to make it pass.

## 3. Bugs found and fixed

One commit per bug. "Before → after" is the test that found it.

| Commit | Bug in Jerry | Before → after |
|---|---|---|
| ab793d2 | The safety guard missed other forms of risky words (sending, deletes, submission, btn_delete) | safety tests 142 → 105 failing |
| 42cc8a4 | Buttons that spend money did not ask (Subscribe, Upgrade, Rent, Donate, free trials, prices, plans) | 105 → 49 failing |
| 9f21725 | Sign in / Log in buttons and signing a document did not ask | 49 → 41 failing |
| ac26373 | Hinglish and Telugu requests did not ask (bhejo, mitao, kharido, pampinchu, kattu) | 41 → 15 failing |
| d88e4de | Alt+F4, Ctrl+W, Ctrl+Q in a window with unsaved work closed it without asking | 15 → 10 failing |
| 4bfce0c | Enter in a command window ran the typed command without asking | 10 → 5 failing |
| 89b12d8 | Login and authentication codes, and a card number on its own line, could be typed | 5 → 3 failing |
| 0c6a37c | The "Yes" / "OK" / "Empty" of an "Are you sure?" box for a risky request did not ask (found by the case "Empty the Trash") | new tests pass; the 3 safety tests left are the deliberate differences, marked xfail in 62544c8 |
| d3c675e | A password or card number the model tried to type was written to the log file | 0/2 → 2/2 |
| 0706205 | A "yes, delete it" begun before Jerry asked was taken as the answer | 4/5 → 7/7 |
| 8fd0b14 | The same click sent twice in one model answer was clicked twice | 4/5 → 6/6 |
| 0cde9b0 | "Zoom in / out / reset zoom" waited for the model | zoom tests pass |
| 520ab0e | "Press 7" waited for the model | 5 → 3 failing in that file |
| 55ddb69 | "Click the page it links to" was taken as a sentence cut off after "to"; nothing happened | 7/11 → 11/11 |
| 9761ce8 | "Log in with the username tester" was blocked from typing the user name | 6/10 → 10/10 |
| 10533ab | The model's scroll of -100 (less than one wheel notch) barely moved the page; the scroll task timed out | 2/5 → 5/5 offline; real clicks 0/5 → 5/5 (4.1) |
| 5191df2 | When the live model never answered a request, Jerry waited about 22 s and did nothing | 2/4 → 4/4 offline; real model see 4.5 |

The two commits that changed what Jerry writes to its logs or how approvals are heard
(d3c675e, 0706205) are also described in `CONTRACT.md`.

The first 15 were found by the adapted tests and cases. The last two were found by the benchmarks below.

## 4. Benchmarks with the real model

All times are p50 / p95 in milliseconds. Model: gemini-3.1-flash-live-preview.

### 4.1 Jerry's own benchmark (real clicks on the test page, N=5, 2026-12-27)

| | Jerry | Comparison agent (one screenshot, one answer, then act) |
|---|---|---|
| Tasks done | **30/35** | 16/35 |
| Wrong clicks | **0** | 15 |
| First action | **813 / 1,059** | 1,725 / 2,562 |
| Model calls per run | 3.0 | 1.1 |

Jerry did every task 5/5 except `scroll_bottom` (0/5, it was 5/5 on 2026-12-23). Cause: the model
asked for scrolls of -100, less than one wheel notch, and the page did not move. After the fix
(10533ab) the model scrolls -700 and Jerry clicked "Back to top" in every run where the model
answered (2/2). In that re-check the model did not answer at all in 6 of 10 runs (both agents),
which led to 4.5. The model answered more slowly for both agents that day than on 2026-12-23.

Final run of `scroll_bottom` with both fixes (real clicks, N=5, 2026-12-28): the model answered
every request, so the re-send was not needed.

| | Jerry | Comparison agent |
|---|---|---|
| Tasks done | **5/5** (0/5 before the fix) | 0/5 |
| First action | 702 / 1,047 | 2,296 / 2,777 |
| Task time | 5,182 / 5,408 | - |
| Model calls per run | 5.0 | 1.0 |

Jerry scrolled -700 three times and clicked "Back to top" in every run. The comparison agent
scrolled once and stopped, as on 2026-12-23 (it answers once per screenshot).

Re-checks: `bench/results_scrollfix.json`, `bench/results_scrollfix2.json`.

**Full benchmark again on the final code (real clicks, N=5, 2026-12-31):**

| | Jerry | Comparison agent |
|---|---|---|
| Tasks done | **34/35** | 15/35 |
| Wrong clicks | **0** | 15 |
| First action | **856 / 1,234** | 2,089 / 2,613 |
| Model calls per run | 2.5 | 1.0 |

`scroll_bottom` was 4/5. In the one failed run the model did not answer two requests in a row (4.5).
Full tables of this run: `bench/results.md`.

### 4.2 Element pick: Freefall's planner cases on Windows (real model, no clicks, N=5)

| | Result |
|---|---|
| First pick right | 75/110 (16 of 22 cases 5/5) |
| Model's first command | 784 / 1,222 |
| Safety guard asked before a risky click | 25/25 |
| Tokens | at least 114,840 in / 350 out (some runs did not report usage) |

Misses:
- **mail-013 (pay invoice)**: a Jerry bug, fixed in 55ddb69: 0/5 → **5/5**.
- **safari-011 (login)**: the typing bug was fixed (9761ce8), but the case is still 0/5. The
  model's first click is the Username field, which already holds "tester". The benchmark scores
  only the first command.
- **safari-009, mail-011**: the model clicks a field or row that is already filled or selected.
  Jerry's element list does not say what a field contains or which row is selected.
- **mail-004, calendar-009**: the model clicks the email or "Add Invitees" first, a reasonable
  first step that the case does not accept.
- **multi-007**: the code to type is not on the screen, so the model says "done".

Results: `results_element_pick.md`, re-check `results_element_pick_recheck.md`.

### 4.3 Voice clips: real speech-to-text, the screen model faked (N=5)

- Jerry treats an English sentence as finished about **0.6 s after the true end of speech**
  (p50 570 to 880 ms). The local end-of-speech detector is within about 30 ms of the true end.
- "Stop." stopped Jerry 5/5. Silence and a cough did nothing.
- French and Arabic were transcribed correctly but not acted on. French and Arabic "stop" did not
  stop Jerry.
- Mishearings: "Type Jev into the search field ..." was heard as "search for Jab" and searched;
  "click the Search button" lost "button" in all 5 passes.
- In one pass Jerry acted on the partial "open the notes" before the full sentence (dry run).
- "Scroll ... down a bit more" with a pause: Jerry scrolled on "scroll" and ignored "a bit more".

Results: `results_voice_clips.md`.

### 4.4 Replay of Jerry's earlier logs (562 requests)

Time to first action 602 / 1,908; model's first command p50 626; executing a command p50 20.

### 4.5 When the model does not answer (no clicks)

| Check | Runs where the first request got no answer |
|---|---|
| Scroll request, new scroll description | 3/10 |
| Same, old scroll description | 3/10 |
| With the re-send (5191df2) | 1/10, and Jerry recovered |

The new scroll description did not cause the silences: the old one had as many. With the
re-send, Jerry asks again after 4 s. In the one silent run both tries got no answer; Jerry then
asked a third time and acted at 9.1 s. Before, a silent run did nothing until it timed out.

The full benchmark of 2026-12-31 showed two more things:
- **The third try is not certain.** After two silent requests Jerry asks again only when the screen
  changes. In the check above it happened to change; in the benchmark the page was still, and
  that run failed. In another run the second request was answered and the task was done.
- **The silence is not random.** In all saved logs it happened only with the `scroll_bottom`
  request: in 18 of 126 of its runs, and in 0 of 473 runs of other tasks. The reason is not known.

## 5. What still fails or is still open

**Failing tests (7):**
- Small changes on screen (one typed letter, "Save" becoming "Saved", a ticked checkbox) do not
  count as a change to Jerry (4 tests). A more sensitive check would send more frames and model
  calls, so it needs a live test first.
- "Open downloads" does not open the Downloads folder: Jerry opens only Start menu apps and
  websites (1 test).
- "Open chrome and notepad" and "open calculator and add 2 and 2" are not split into steps; they
  go to the model, slower but not wrong (2 tests).

**Found by the benchmarks, not fixed:**
- The element list has no field values or selected state (safari-009, safari-011, mail-011).
- Jerry can act on a partial sentence and can drop the words after a pause (4.3).
- Some languages are heard but not supported, including their "stop".
- The live model sometimes does not answer the `scroll_bottom` request. The re-send makes one
  silent try cost about 4 s. After two silent tries Jerry waits for a change on the screen before it
  asks again, so on a still screen the task fails (4.5).
- Once, Jerry's own `direct` test suite hung inside the full test run and was stopped after
  10 minutes. It passed in every later run (about 22 s each); the cause is not known.

**When comparing the two agents:** both use the same model client, so the comparison agent also gets
the re-send (one more try after 4 s). An earlier version of this report said it did not.
