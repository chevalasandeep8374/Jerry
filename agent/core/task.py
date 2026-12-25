"""One sentence, many steps.

    "Open YouTube, search for lo-fi music and play the first video"
       1. open YouTube                      direct  check: YouTube is the window in front
       2. search for lo-fi music on youtube direct  check: the results are in front
       3. play the first video              model   check: infer's own look at a fresh screen

    listen -> talk -> [task] -> direct -> infer

- A sentence with ONE step goes on to direct exactly as before (no change, no delay).
- With more steps this loop runs a plan: act, check on a fresh screen, then the next step.
- A failed step is tried at most 2 more times, each time differently: the direct tool, then
  the model, then the model told what went wrong. Then Jerry stops and says why.
- Limits per task: TASK_MAX_ACTIONS (25) actions and TASK_MAX_S (180) seconds.
- "Open YouTube and ..." (not finished): opening YouTube starts at once, the rest is waited
  for (CONTINUE_S). Only opening an app or a website starts early: it is safe. Never a click,
  typing, closing or sending.
- A new sentence during a plan replaces the steps not done yet ("no, play the second one");
  finished steps stay done. "... and also mute it" adds steps at the end.
- A step without a needed detail ("set the volume") asks ONE short question.
- Speech-to-text often sends a sentence in pieces, or again and longer: during a plan only the
  steps that are new are added. A half sentence ("Hey Jerry, open") waits CONTINUE_S for the rest.
  After the pieces it often sends the WHOLE sentence again: every word of it was heard in the last
  RESEND_S seconds, so it is ignored (else "open YouTube" ran again after the video started).
"""
from __future__ import annotations

import asyncio
import os
import re
from concurrent.futures import Future
from dataclasses import dataclass

from agent.brain._text import looks_complete_instruction
from agent.contracts import Command, Intent, LatestSlot, SharedState, new_version, now
from agent.core import desktop, direct, execute, media, observe, talk, voice

MAX_ACTIONS = int(os.getenv("TASK_MAX_ACTIONS", "25"))
MAX_TASK_S = float(os.getenv("TASK_MAX_S", "180"))
MAX_RETRIES = 2          # a failed step: at most 2 more tries, each one different
CHECK_S = 6.0            # how long a direct step may take to show on the screen
STEP_TIMEOUT_S = float(os.getenv("TASK_STEP_TIMEOUT_S", "45"))  # one model step
SETTLE_S, SETTLE_MAX_S = 0.6, 2.5  # after opening a page: no new picture for 0.6 s (at most 2.5 s)
PLAY_CHECK_S = 4.0       # "play the first video": something must play within this time
CONTINUE_S = 5.0         # "open YouTube and ...": wait this long for the rest
RESEND_S = 6.0           # a sentence whose words were all heard this recently is a re-send
ANSWER_S = 15.0          # wait this long for the answer to a question
STOP_REASONS = ("user said stop", "hey jerry stop", "esc pressed")
# Events the running step waits for (they come from execute and infer).
WATCH = ("command_executed", "no_change_retries_exhausted", "command_blocked")

# Split before a command word: "open YouTube, search lo-fi and play the first video".
# Not before other words: "search for tom and jerry" stays one step.
_VERBS = "|".join(re.escape(w) for w in sorted(set(talk.COMMAND_WORDS), key=len, reverse=True))
_SPLIT = re.compile(rf"\s*(?:[,;.]\s*(?:and\s+)?(?:then\s+)?|\s(?:and\s+)?then\s+|\sand\s+)(?=(?:{_VERBS})\b)",
                    re.IGNORECASE)
_UNFINISHED = re.compile(r"(?:\band|\bthen|\balso|,)\s*\.?\s*$", re.IGNORECASE)

# A step that misses a detail: (the step, the question, how the answer completes it)
QUESTIONS = [
    (r"(?:set|change|put) (?:the )?volume", "To what level?", "set the volume to {answer}"),
    (r"search(?: for)?(?: (?:on|in) (?:google|youtube))?", "What should I search for?", "search for {answer}{where}"),
    (r"(?:open|launch|start)", "What should I open?", "open {answer}"),
    (r"(?:type|write)", "What should I type?", "type {answer}"),
]


@dataclass
class Step:
    goal: str            # "search for lo-fi music on youtube"
    tool: str = ""       # "direct" or "model": chosen when the step runs (the screen may have changed)
    check: str = ""      # what was checked, in words
    status: str = "todo"  # todo, running, done, failed
    tries: int = 0
    error: str = ""      # why the last try failed


def split_steps(text: str) -> tuple[list[str], bool]:
    """-> (the steps, unfinished?). Unfinished: it ends with "and", "then" or a comma."""
    unfinished = bool(_UNFINISHED.search(text))
    parts = [re.sub(r"[\s,]*\b(?:and|then|also)$", "", p.strip(" ,.;"), flags=re.IGNORECASE).strip(" ,.;")
             for p in _SPLIT.split(text.strip())]
    steps = []
    for part in filter(None, parts):
        if m := _PLAY_ON_YOUTUBE.fullmatch(part):  # two steps that work without the model's search
            steps += [f"search {m[1]} on YouTube", "play the first video"]
        else:
            steps.append(part)
    return steps, unfinished


# "play Mahesh Babu songs on YouTube" (also what a Telugu "YouTube lo ... pettu" becomes):
# a search on YouTube, then the first video. Not "play the next video on YouTube".
_PLAY_ON_YOUTUBE = re.compile(r"play (?!(?:the |this |a )?(?:next|previous|first|second|third|last|video|song|it|this)\b)"
                              r"(.+?) (?:on|in) youtube", re.IGNORECASE)


site_in_front = direct.site_in_front  # "youtube" or "google": where "search ..." should go


def make_steps(clauses: list[str], site: str | None) -> tuple[list[Step], str | None]:
    """Clauses -> steps. "search lo-fi" after "open YouTube" means a search ON YouTube."""
    steps = []
    for clause in clauses:
        goal, said = clause, direct.clean(clause)
        if (site and re.fullmatch(r"(?:search|google)(?: for)? .+", said)
                and not re.search(r" (?:on|in) (?:google|youtube)$", said)):
            goal = f"{clause} on {site}"
        if m := re.fullmatch(r"(?:open|go to|visit) (?:the )?(youtube|google)", said):
            site = m[1]
        steps.append(Step(goal))
    return steps, site


def key(goal: str) -> str:
    """Words to compare steps: "Set the volume to 40%" == "set the volume to 40 percent" == "... to 40"."""
    return " ".join(w for w in re.findall(r"[a-z0-9]+", direct.clean(goal)) if w != "percent")


def missing(goal: str) -> tuple[str, str] | None:
    """(question, template) if the step misses a detail it needs, else None."""
    said = direct.clean(goal)
    for pattern, question, template in QUESTIONS:
        if re.fullmatch(pattern, said):
            return question, template
    return None


# ---------- checks: did a direct step work? (on the screen as it is now) ----------

async def is_playing() -> tuple[bool, str]:
    """After "play the first video": does something play within PLAY_CHECK_S? (Not in DRY_RUN:
    there nothing is clicked, so nothing can play.)"""
    if execute.dry_run():
        return True, "the model checked the screen"
    end = now() + PLAY_CHECK_S
    while True:
        title, playing = await asyncio.to_thread(media.now_playing)
        if playing:
            return True, f"now playing '{title}'"
        if now() >= end:
            return False, "the model said done, but nothing is playing"
        await asyncio.sleep(0.3)



def snapshot(action: tuple[str, dict]) -> tuple:
    """What to compare with after the action."""
    kind = action[0]
    if kind == "volume":
        return media.get_volume()
    if kind == "media":
        return media.now_playing()
    return ()


def check_once(action: tuple[str, dict], before: tuple) -> tuple[bool, str]:
    """(worked?, what was checked or why it did not work)"""
    kind, args = action
    if kind == "open":
        windows = desktop.list_windows()
        front = windows[0] if windows and windows[0].hwnd == desktop.foreground() else None
        name = args["name"].split(":", 1)[-1]  # "youtube search: lo-fi music" -> the words searched
        words = [w for w in desktop.words(name) if len(w) > 2] or desktop.words(name)
        title = (front.title + " " + front.exe).lower() if front else ""
        ok = bool(front) and any(w in title for w in words)
        return ok, f"'{name.strip()}' is in front" if ok else f"'{name.strip()}' is not the window in front"
    if kind == "volume":
        level, muted = media.get_volume()
        if "mute" in args:
            return muted == args["mute"], "muted" if args["mute"] else "not muted"
        if "level" in args:
            return abs(level - args["level"]) <= 2, f"the volume is {level}"
        return level != before[0] or level in (0, 100), f"the volume is {level}"
    if kind == "media":
        title, playing = media.now_playing()
        if args["action"] == "pause":
            return not playing, "paused" if not playing else "still playing"
        if args["action"] == "play":
            return playing, "playing" if playing else "not playing"
        if args["action"] == "next":
            return not title or title != before[0], f"now playing '{title}'"
        return True, f"now playing '{title}'"  # "previous" may start the same song again
    if kind == "close":
        windows = desktop.list_windows()
        if args["what"] == "window":
            ok = all(w.hwnd != args["hwnd"] for w in windows)
        else:  # a tab: the window stays, but another tab is in front
            ok = all(w.hwnd != args["hwnd"] or w.title != args["title"] for w in windows)
        return ok, "closed" if ok else "still open"
    if kind == "minimize":
        ok = desktop.foreground() != args["hwnd"]
        return ok, "minimized" if ok else "still in front"
    if kind == "switch":
        ok = desktop.foreground() == args["hwnd"]
        return ok, "in front" if ok else "not in front"
    if kind == "say":
        return True, "said it"
    return True, "nothing to check"  # scroll, a key


async def check(action: tuple[str, dict], before: tuple) -> tuple[bool, str]:
    """Look again until it worked, at most CHECK_S. DRY_RUN: nothing happened, nothing to check."""
    if execute.dry_run():
        return True, "not checked (dry run)"
    deadline = now() + CHECK_S
    while True:
        ok, what = await asyncio.to_thread(check_once, action, before)
        if ok or now() > deadline:
            return ok, what
        await asyncio.sleep(0.3)


class Stop(Exception):
    """The task must end now (a limit, or no answer to a question)."""


class Planner:
    def __init__(self, spoken: LatestSlot[Intent], out: LatestSlot[Intent], heard: LatestSlot[Intent],
                 state: SharedState, loading: Future | None) -> None:
        self.spoken, self.out, self.heard, self.state, self.loading = spoken, out, heard, state, loading
        self.steps: list[Step] = []
        self.request = ""                # the sentence(s) of this task
        self.site: str | None = None     # "youtube" after "open YouTube"
        self.runner: asyncio.Task | None = None
        self.changed = asyncio.Event()   # the steps not done yet were replaced
        self.events: asyncio.Queue = asyncio.Queue()  # WATCH events for the running step
        self.unfinished_until = 0.0      # "open YouTube and ...": more may come until then
        self.from_partial = False        # the plan was started before the sentence ended
        self.answer: asyncio.Future | None = None   # waiting for the answer to a question
        self.answered: set[int] = set()  # versions of sentences that were answers
        self.held: Intent | None = None  # a half sentence ("open") waiting for the rest
        # The last plan's steps and when it ended. Speech-to-text may end a sentence too early
        # ("... volume to 40"), then send the rest ("volume to 40% and play the next song") or the
        # whole sentence again: then those steps are not done twice.
        self.last_plan: list[str] = []
        self.last_end = 0.0
        self.carried: list[str] = []  # this plan is the rest of the last one: its steps count too
        self.finals: list[tuple[set[str], float]] = []
        self.just_opened = False  # the last step opened an app or a page (the next one waits for it)  # words of the last finished sentences, and when
        self.started = 0.0
        self.actions = 0
        self.versions: set[int] = set()  # intent versions of this task's steps: only their actions count
        self.loop: asyncio.AbstractEventLoop | None = None

    @property
    def busy(self) -> bool:
        return self.runner is not None and not self.runner.done()

    def log(self, event: str, **fields) -> None:
        self.state.metrics.log(event, **fields)

    # ---------- events from the other loops ----------

    def on_event(self, t: float, event: str, fields: dict) -> None:
        """Metrics subscriber (any thread): hand the event to the agent's loop."""
        if event in WATCH or event == "cancelled":
            self.loop.call_soon_threadsafe(self._event, event, fields)

    def _event(self, event: str, fields: dict) -> None:
        if not self.busy:
            return
        if event == "cancelled" and fields.get("reason") in STOP_REASONS:
            self.runner.cancel()  # "stop": the plan ends at once
            return
        if fields.get("intent_version") not in self.versions:
            return  # an old task's late event
        if event == "command_executed" and fields.get("kind") != "done":
            self.actions += 1
        self.events.put_nowait((event, fields))

    # ---------- sentences ----------

    async def run(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.state.metrics.subscribe(self.on_event)
        answers = asyncio.create_task(self.watch_answers())
        seen = 0
        try:
            while True:
                intent = await self.spoken.get_newer(seen)
                seen = self.spoken.seq
                self.take(intent)
        finally:
            answers.cancel()
            if self.runner is not None:
                self.runner.cancel()

    def take(self, intent: Intent) -> None:
        if self.answer is not None or intent.version in self.answered:
            return  # this sentence is the answer to our question (watch_answers has it)
        addition = bool(re.match(r"and\s", intent.text, re.IGNORECASE))  # talk marks "and also ..."
        text = re.sub(r"^and\s+", "", intent.text, flags=re.IGNORECASE)
        clauses, unfinished = split_steps(text)
        if not text or not clauses:
            if not self.busy:
                self.out.put(intent)  # "stop": an empty intent, direct passes it on
            return
        if intent.final and self.heard_before(text):
            self.log("repeat_ignored", text=text)
            return
        if not intent.final:
            if self.busy:
                return  # partial words change nothing while a plan runs
            if len(clauses) >= 2:
                self.start_early(clauses[0])
                return
            self.out.put(Intent(text, intent.version, False, intent.ts))  # one step so far: direct
            return
        self.held = None  # a held half sentence: this newer one replaces it
        if not self.busy and len(clauses) == 1 and not unfinished:
            if not looks_complete_instruction(clauses[0]):  # "Hey Jerry, open" ... the rest may follow
                self.hold(clauses[0], intent)
            elif missing(clauses[0]):
                self.update(clauses, False, False, text)  # a plan of one step: it asks the question
            else:
                self.log("request_heard", text=clauses[0])
                # "Hey Jerry, open YouTube." may be the first half that speech-to-text sent alone:
                # a "search ..." right after it is a search on YouTube.
                self.last_plan, self.last_end, self.carried = [key(clauses[0])], now(), []
                self.site = make_steps(clauses, None)[1] or self.site
                self.out.put(Intent(clauses[0], intent.version, True, intent.ts))  # one step: as before
                self.state.state_changed.set()
            return
        self.update(clauses, unfinished, addition, text)

    def heard_before(self, text: str) -> bool:
        """Speech-to-text sent the pieces, then the whole sentence again: this sentence holds the
        last one and more, and every word of it was heard in the last RESEND_S seconds.
        (A new short command, or the same one said twice, is not a re-send.)"""
        words = set(re.findall(r"[a-z0-9]+", text.lower().replace("%", " percent")))
        self.finals = [(w, at) for w, at in self.finals if now() - at < RESEND_S]
        seen = set().union(*(w for w, _ in self.finals))
        last = self.finals[-1][0] if self.finals else words
        self.finals.append((words, now()))
        return last < words <= seen

    def hold(self, text: str, intent: Intent) -> None:
        """Wait CONTINUE_S for the rest of a half sentence. Nothing more came: go on with it."""
        self.held = intent

        def release() -> None:
            if self.held is intent and not self.busy:
                self.held = None
                if missing(text):
                    self.update([text], False, False, text)
                else:
                    self.log("request_heard", text=text)
                    self.out.put(Intent(text, intent.version, True, intent.ts))
                    self.state.state_changed.set()
        self.loop.call_later(CONTINUE_S, release)

    def start_early(self, first: str) -> None:
        """The user is still speaking, the first step is clear: start it now if it is safe."""
        if self.loading is not None and not self.loading.done():
            return  # the app list is not read yet
        if key(first) in self.last_plan and now() - self.last_end < CONTINUE_S:
            return  # speech-to-text is sending the sentence again: this step was just done
        action = direct.resolve(first)
        if not action or action[0] != "open" or ":" in action[1]["name"]:
            return  # only opening an app or a website is safe to start before the sentence ends
        self.steps, self.site = make_steps([first], site_in_front())
        self.request, self.from_partial = first, True
        self.unfinished_until = now() + CONTINUE_S
        self.log("plan_made", request=first, steps=[s.goal for s in self.steps], early=True)
        self.start()

    def update(self, clauses: list[str], unfinished: bool, addition: bool, text: str) -> None:
        """A finished sentence with several steps (or during a plan)."""
        new, site = make_steps(clauses, self.site)
        keys = [key(s.goal) for s in new]
        just_done = set(self.last_plan) if (
            not self.busy and now() - self.last_end < CONTINUE_S and self.last_plan
            and (keys[0] == self.last_plan[-1] or set(self.last_plan) <= set(keys))) else set()
        known = {key(s.goal) for s in self.steps} | just_done
        fresh = [s for s in new if key(s.goal) not in known]
        if self.busy and (len(fresh) < len(new) or self.from_partial or addition
                          or now() < self.unfinished_until):
            # More of the same request. Speech-to-text often sends a sentence again, longer, or
            # in pieces: only the steps that are not in the plan yet are added.
            self.steps += fresh
            self.site = site
            self.request = text if len(fresh) < len(new) else f"{self.request}, {text}"
            event = "plan_extended"
        elif self.busy:
            # A change ("no, play the second one"): the steps not done yet are replaced.
            done = [s for s in self.steps if s.status == "done"]
            new, self.site = make_steps(clauses, self.site)
            self.steps = done + new
            self.request = f"{self.request}; then: {text}"
            self.changed.set()
            event = "plan_changed"
        else:
            recent = now() - self.last_end < CONTINUE_S and self.site
            self.steps, self.site = make_steps(clauses, self.site if recent else site_in_front())
            for step in self.steps:
                if key(step.goal) in just_done:  # the end of the sentence just done: not again
                    step.status, step.check = "done", "done a moment ago"
            if all(s.status == "done" for s in self.steps):
                self.log("plan_repeat_ignored", request=text)
                return
            self.carried = list(self.last_plan) if just_done else []
            self.request = text
            event = "plan_made"
        self.from_partial = False
        self.unfinished_until = now() + CONTINUE_S if unfinished else 0.0
        self.log(event, request=self.request, steps=[s.goal for s in self.steps],
                 done=[s.goal for s in self.steps if s.status == "done"], unfinished=unfinished)
        if not self.busy:
            self.start()

    def start(self) -> None:
        self.started, self.actions, self.versions = now(), 0, set()
        self.runner = asyncio.create_task(self.run_plan(), name="plan")

    # ---------- running the plan ----------

    async def run_plan(self) -> None:
        self.log("task_started", request=self.request, steps=[s.goal for s in self.steps])
        try:
            while True:
                step = next((s for s in self.steps if s.status != "done"), None)
                if step is None:
                    if now() < self.unfinished_until:  # "... and": the rest may still come
                        await asyncio.sleep(0.1)
                        continue
                    break
                self.check_limits()
                if (need := missing(step.goal)) is not None:
                    step.goal = await self.ask(step, *need)
                step.status = "running"
                number = self.steps.index(step) + 1
                self.changed.clear()
                work = asyncio.create_task(self.try_step(step, number))
                changed = asyncio.create_task(self.changed.wait())
                try:
                    finished, _ = await asyncio.wait({work, changed}, return_when=asyncio.FIRST_COMPLETED)
                except asyncio.CancelledError:  # "stop": the step that runs must end too
                    work.cancel()
                    changed.cancel()
                    raise
                if work not in finished:  # the user changed the plan: start again with the new steps
                    work.cancel()
                    await asyncio.gather(work, return_exceptions=True)
                    continue
                changed.cancel()
                ok, what = work.result()
                if ok:
                    step.status, step.check = "done", what
                    self.log("step_done", step=number, goal=step.goal, tool=step.tool, check=what)
                    continue
                step.tries, step.error, step.status = step.tries + 1, what, "todo"
                self.log("step_failed", step=number, goal=step.goal, tool=step.tool, why=what, tries=step.tries)
                if step.tries > MAX_RETRIES:
                    step.status = "failed"
                    raise Stop(f"I could not {step.goal}: {what}.")
            self.last_plan = list(dict.fromkeys(self.carried + [key(s.goal) for s in self.steps]))
            self.last_end = now()
            self.log("task_finished", ok=True, request=self.request, steps=len(self.steps),
                     actions=self.actions, seconds=round(now() - self.started, 1))
        except Stop as why:
            self.state.cancel_all("task stopped")
            self.state.intent.put(Intent("", new_version(), True, now()))
            if str(why):
                self.explain(str(why))
            self.log("task_finished", ok=False, request=self.request, why=str(why),
                     actions=self.actions, seconds=round(now() - self.started, 1))
        except asyncio.CancelledError:
            self.log("task_finished", ok=False, request=self.request, why="stopped by the user",
                     actions=self.actions, seconds=round(now() - self.started, 1))
            raise

    def check_limits(self) -> None:
        if self.actions >= MAX_ACTIONS:
            raise Stop(f"I stopped: this took more than {MAX_ACTIONS} actions.")
        if now() - self.started > MAX_TASK_S:
            raise Stop(f"I stopped: this took longer than {MAX_TASK_S / 60:g} minutes.")

    def explain(self, text: str) -> None:
        self.log("task_explained", text=text)
        voice.say(text)

    async def try_step(self, step: Step, number: int) -> tuple[bool, str]:
        """One try. 1st: the direct tool (if there is one), 2nd: the model, 3rd: the model
        told what went wrong."""
        action = direct.resolve(step.goal) if step.tries == 0 else None
        step.tool = "direct" if action else "model"
        self.log("step_started", step=number, of=len(self.steps), goal=step.goal, tool=step.tool,
                 kind=action[0] if action else "", tries=step.tries)
        if action:
            return await self.direct_step(action)
        return await self.model_step(step)

    async def direct_step(self, action: tuple[str, dict]) -> tuple[bool, str]:
        if action[0] == "say" and action[1].get("problem"):
            raise Stop(action[1]["text"])  # e.g. no address for that name: trying again will not help
        version = new_version()
        self.versions.add(version)
        self.state.cancel_all("plan step")  # whatever infer still does belongs to an old step
        self.state.intent.put(Intent("", version, True, now()))
        self.state.state_changed.set()
        before = await asyncio.to_thread(snapshot, action)
        frame = self.state.latest_frame.get()
        cmd = Command(action[0], action[1], frame.id if frame else 0, version, now())
        self.log("command_parsed", mode="plan", kind=cmd.kind, args=cmd.args, frame_id=cmd.frame_id,
                 intent_version=version)
        if not await execute.handle(cmd, self.state):
            if execute.last_refusal in ("needs_approval", "secret"):
                raise Stop("")  # Jerry asks for approval (or says why not): the plan ends here
            return False, "Windows refused it"
        self.just_opened = action[0] == "open"
        return await check(action, before)

    async def model_step(self, step: Step) -> tuple[bool, str]:
        """infer does the step on the screen; it checks the result on a fresh picture itself."""
        if self.just_opened:  # a page that just opened is still loading: an ad came in late,
            self.just_opened = False  # and a click made too early landed on it
            await self.settle()
        worked, why = await self.model_does(step)
        if worked and re.match(r"play\b", step.goal, re.IGNORECASE):
            return await is_playing()  # the model once said "done" while nothing played
        return worked, why

    async def settle(self) -> None:
        """Wait until the screen stops changing: no new picture for SETTLE_S, at most SETTLE_MAX_S."""
        start = now()
        seq, quiet_from = self.state.latest_frame.seq, now()
        while now() - start < SETTLE_MAX_S and now() - quiet_from < SETTLE_S:
            await asyncio.sleep(0.1)
            if self.state.latest_frame.seq != seq:
                seq, quiet_from = self.state.latest_frame.seq, now()
        self.log("screen_settled", waited_ms=round((now() - start) * 1000))

    async def model_does(self, step: Step) -> tuple[bool, str]:
        version = new_version()
        self.versions.add(version)
        text = step.goal
        if step.tries >= 2 and step.error:
            text = f"{step.goal}. The last try did not work ({step.error}): do it another way."
        while not self.events.empty():
            self.events.get_nowait()
        await observe.fresh_frame(self.state)
        self.state.intent.put(Intent(text, version, True, now()))
        self.state.state_changed.set()
        deadline = now() + STEP_TIMEOUT_S
        while True:
            self.check_limits()
            try:
                event, f = await asyncio.wait_for(self.events.get(), timeout=max(0.1, deadline - now()))
            except asyncio.TimeoutError:
                if now() >= deadline:
                    return False, f"the model did not finish in {STEP_TIMEOUT_S:g} s"
                continue
            if f.get("intent_version") != version:
                continue
            if event == "command_executed" and f.get("kind") == "done":
                return True, "the model checked the screen"
            if event == "no_change_retries_exhausted":
                return False, "the screen did not change after the click"
            if event == "command_blocked" and f.get("reason") in ("needs_approval", "secret"):
                raise Stop("")  # Jerry asks for approval (or says why not): the plan ends here

    # ---------- one short question ----------

    async def ask(self, step: Step, question: str, template: str) -> str:
        """Ask once; the next sentence is the answer. No answer: stop."""
        self.answer = self.loop.create_future()
        self.log("task_question", text=question, goal=step.goal)
        voice.say(question)
        try:
            answer = await asyncio.wait_for(asyncio.shield(self.answer), ANSWER_S)
        except asyncio.TimeoutError:
            raise Stop(f"No answer, so I stopped before: {step.goal}.") from None
        finally:
            self.answer = None
        site = re.search(r"\b(youtube|google)\b", step.goal, re.IGNORECASE)
        goal = template.format(answer=answer, where=f" on {site[1].lower()}" if site else "")
        self.log("task_answer", text=answer, goal=goal)
        return goal

    async def watch_answers(self) -> None:
        """The answer is read from what listen heard, not from talk: "40 percent" is no command."""
        seen = self.heard.seq
        while True:
            intent = await self.heard.get_newer(seen)
            seen = self.heard.seq
            if self.answer is None or self.answer.done() or not intent.final:
                continue
            text = talk.strip_filler(intent.text).strip(" .!?")
            if text:
                self.answered.add(intent.version)
                self.answer.set_result(text)


current: Planner | None = None  # the running planner (the assistant asks if a plan runs)


def busy() -> bool:
    return current is not None and current.busy


async def run(spoken: LatestSlot[Intent], out: LatestSlot[Intent], heard: LatestSlot[Intent],
              state: SharedState, loading: Future | None) -> None:
    global current
    current = Planner(spoken, out, heard, state, loading)
    try:
        await current.run()
    finally:
        current = None
