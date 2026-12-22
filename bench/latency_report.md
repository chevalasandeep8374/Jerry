# Latency report: how to get every action under 1 second

2026-12-21. Based on two live sessions with the owner's voice and laptop microphone (81 commands),
plus tests on 32 recorded sentences. "Time" always means: **from the end of the voice to the action**.

## Result in short

| Kind of command | Example | Live before | After the changes of today | Under 1 s? |
|---|---|---|---|---|
| Direct, complete sentence | "open YouTube", "mute" | 677 ms typical | the same | **Yes**, usually |
| Direct, more words may follow | "close this", "search cats" | about 1,500 ms | about 1,300 ms (wait 0.8 → 0.6 s) | No |
| Click on a named button | "click on search bar" | 1,459 ms typical | **about 680 ms (calculated, not measured live)** | Should be |
| Everything else (needs the model) | "open the first video" | 1,459 ms typical | the same until the changes for the brain are in | No |

Live before: 32 of 47 direct commands were under 1 s, but only **2 of 34** model commands.
Slowest 5 %: 1,650 ms (direct) and 3,960 ms (model).

## Where the time goes (live, model command, typical values)

| Step | ms |
|---|---|
| Speech-to-text delivers the final sentence | 410 - 670 |
| Send the request to the model | 13 |
| The model answers with an action | 754 |
| Safety checks + click | 39 |

These two big parts alone are more than 1 s. Our own code needs about 50 ms, so making it faster cannot help.
Only two things can: **get the text earlier**, or **do not ask the model**.

**Why the self-test looked better (946 ms):** its synthetic voice is clean, and each sentence ends clearly.
There the end of speech took 177 ms; with a real voice and room it takes 410 - 670 ms.

## What was wrong with speech-to-text

Test: 16 commands, two Indian English voices, with room echo and noise, through the real speech-to-text.

| Setup | Sentences right | Text ready, typical / slowest 5 % |
|---|---|---|
| Before: word list "Agent, Hey Agent, ..." | 25 of 32 | 621 / 786 ms |
| New word list (in the app now), two runs | 27 and 25 of 32 | 601 / 922 and 596 / 1,005 ms |
| New word list + "Varanasi" + the brain fix below | **32 of 32** | 626 / 903 ms |

1. **Wrong hints.** Speech-to-text was told to expect "Agent", which nobody says any more. So "close Grok"
   became "close broke" and "pause the video" became "was the video". *Fixed.* The app now sends the command
   words. Add your own names with `MY_WORDS=Varanasi,...` in the settings file.
2. **The last word was thrown away.** Speech-to-text heard "Close this", then corrected it to "Close this tab".
   The brain treats "tab", "page" and "screen" as unimportant words and ignored the correction. The same with
   "Click on full" / "Click on full screen". *Not fixed: this is in `agent/brain`.*

32 sentences and 2 synthetic voices are a small test. A real voice will not reach 32 of 32 every time.

## The very slow commands (2 - 4 s)

- **No spare model connection.** 8 of 81 model requests first had to open a new connection: typically 1.2 s, at
  worst 2.2 s extra. The brain keeps one spare, but throws it away when its picture is old. While a video plays,
  every new picture makes it old. *Not fixed: this is in `agent/brain`.*
- **Internet and quota.** The connection dropped once, and the Gemini quota was exceeded twice.

## Done today

- A sleeping or locked PC no longer stops the agent. (That ended the last live session.)
- "Click on <name>" and "open <link name>" ask Windows for the button instead of the model. The lookup takes
  about 21 ms on a real browser page; big Chrome windows needed 30 - 430 ms on a busy PC, and after 400 ms the
  model takes over. It refuses if several buttons fit, if a pop-up covers it, and for pay / send / delete.
  A browser prepares its button list only after the first question (about 0.5 s). The app asks while you still say
  "click on ..."; if that is too late, the first click in a new browser window still goes to the model.
- "Press enter", "reload the page", "go back / forward" and "new / next / previous tab" need no model.
- Replayed on the 64 live sentences that went to the model: **12 are now direct and 17 ask for a button by name.**
  The other 35 still need the model (some of them are "open jobs", which now also tries the link).

## Plan to reach under 1 s, best first

| # | Change | Expected gain | Who |
|---|---|---|---|
| 1 | Keep the corrected last word (BENIGN_SUFFIX_WORDS) | right commands; no second try | brain |
| 2 | Always keep a spare connection ready | 1.2 - 2.2 s on 1 of 10 requests | brain |
| 3 | Live test of the button lookup | about 750 ms per named click | live run |
| 4 | "Type ..." without the model when a text box is active | about 700 ms, and no double typing | core |
| 5 | Local speech recognition as a fast first opinion | about 300 ms on every known command (estimate) | brain |

**About number 5:** on this laptop a local model (Parakeet 0.6B) needs only **103 ms** per sentence, Whisper base.en
139 ms. But they got only 20 and 19 of 32 right ("close this time", "open broke"), because they do not know our words.
So a local model must not replace Gemini. It could act early only when its text is exactly a known command.

**Honest limit:** a command that really needs the model takes about 0.45 - 0.65 s for the text and 0.75 s for the
model. That stays at about 1.2 - 1.4 s unless the model starts on the unfinished sentence. The brain already does
this; it reaches under 1 s only when the first words are heard correctly.

## Changes needed in `agent/brain` (Antigravity)

1. `_text.py:8` `BENIGN_SUFFIX_WORDS`: remove `"tab"`, `"page"`, `"screen"`. They change the meaning
   ("close this" / "close this tab"). Used by `_differs_in_meaning` (`listen.py:536`, `673`) and `same_intent_meaning`.
2. `model.py:486-491` `_swap_to_standby_or_open` and `model.py:553-556` `_prefill_standby`: do not retire a healthy
   standby because its picture is old. Keep the standby without a picture and send the picture with the request, or
   keep two. Check: no `live_connected` between `infer_call` and `model_request_sent`.
3. Do not prefill every picture while a video plays (`frame_prefilled`: about 160 in 2 minutes, uses up the quota).
4. After a `type` or `key` action, the check step must not do the same action again. Live: "press enter" ran twice
   (2.4 s apart) and "Type Varanasi movie trailer" was typed twice.
5. Refuse `alt+f4` and `win+r` from the model. Live: it pressed Alt+F4 for the misheard "close the rock".
6. Never repeat a click on: checkout, confirm, purchase, post, publish, transfer, book, remove.
7. Wait longer than 0.8 s before repeating a click without a visible change (a slow page got two clicks on "Save"
   in a test with a fake model).

## Review of the brain code, 2026-12-22

Antigravity made all 7 changes above. Then the whole `agent/brain` code was checked again.

**Today's live session (`live_skydive_3`) failed** because "Open Chrome" and "Open YouTube" arrived as
"Chrome." and "YouTube.": after a lone "Open", that word was cut off every later sentence. Antigravity's
commit 8274090 fixes it (merged). Replay with real speech-to-text, 2 voices:

| Test | master before | now |
|---|---|---|
| "Open", "Open Chrome", "Open YouTube", ... (16) | 8 right | **16 right** |
| The 32 noisy commands from above | 25 - 27 right | **32 right**, text ready 665 / 1,002 ms |

**Fixed in the brain today:**
1. Real commands were judged "cut off" and silently dropped: "Accept all", "Sign in", "Click on log in",
   "Show more", "Zoom in", "Select all", "Subscribe", "Next", "Skip". The listener also waited 0.7 s longer for
   them. Test: `python -m bench.test_brain_text`.
2. The fix in 8274090 also kept complete earlier commands: "Close this tab" first arrived as "Open Chrome. Close
   this". Now only unfinished fragments like "Open" are kept.

**Checked, no change needed:** the model connection (a spare without a picture, swap in under 1 ms, refresh
before the 1008 timeout), the safety rules for typing, keys and repeated clicks.

**Still slow, and why:** speech-to-text needs about 0.6 s after your voice ends, and the model about 0.75 s.
While a video plays with sound, the microphone also hears the video, so the end of your sentence is noticed
later. Headphones help.

**New: video pause.** While a video plays, no screen pictures are taken until you give a command
(live session 1 sent 512 pictures in 20 minutes while a video played).
