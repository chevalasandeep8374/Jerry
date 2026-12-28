"""Talk mode (ACTIVATION=talk, the default): just speak, no wake word.

The microphone hears everything, also things not meant for the agent. So this step looks
at each sentence and only lets it through if it STARTS like a command:

    "Open YouTube."                 -> open YouTube
    "Can you please close the tab?" -> close the tab
    "I told him to click save."     -> ignored (does not start with a command word)
    "Stop."                         -> cancels what the agent is doing
    "Stop listening."               -> ignores everything until "Start listening."

It is a word list, not AI: no extra waiting, no model call for casual talk.
    listen -> [talk] -> direct -> infer
"""
from __future__ import annotations

import re

from agent.brain._text import differs_in_meaning
from agent.contracts import Intent, LatestSlot, SharedState, now
from agent.core import approval, memory, telugu, voice

COMMAND_WORDS = (
    "open launch start close quit exit click double-click double tap press select choose "
    "type write enter fill clear delete remove save cancel undo redo copy paste "
    "search find google scroll page go visit switch minimize minimise maximize maximise restore "
    "play pause resume mute unmute volume increase decrease reduce raise lower turn set zoom "
    "refresh reload tick untick uncheck drag move send submit download skip accept "
    "email e-mail mail compose draft read"
).split()

# Polite or connecting words people put in front of a command.
_FILLER = re.compile(
    r"^(?:(?:hey |ok |okay )?(?:agents?|jerry)|please|okay|ok|hey|now|just|and|then|so|also|no|wait|actually|"
    r"(?:can|could|will|would) you|i want you to)\b[\s,.:;!-]*", re.IGNORECASE)
_MEDIA = r"(?:the|this|my) (?:video|song|music|movie)"
# "like" alone is no command word: people say "like I told you".
_LIKE = r"like (?:the|this|that|my) (?:video|song|post|photo|picture|comment|page|reel)"
# "Make it full screen" (not "make" alone: "make sure you ...")
_FULL = (r"(?:(?:make|put|turn) (?:it|this|the video|this video) (?:to |in |into )?(?:a )?|go |enter "
         r"|(?:exit|leave|escape|get out of)(?: from)?(?: the)? )?full ?screen")
_COMMAND = re.compile(rf"(?:{'|'.join(COMMAND_WORDS)}|stop {_MEDIA}|{_LIKE}|{_FULL})\b", re.IGNORECASE)
# Speech-to-text often writes "pass the video" for "pause the video".
_PAUSE_MISHEARD = re.compile(rf"^pass(?:ed)?(?= {_MEDIA}\b)", re.IGNORECASE)
_STOP = re.compile(r"(?:stop|stop it|stop that|never mind)", re.IGNORECASE)
_SLEEP = re.compile(r"(?:stop listening|go to sleep)", re.IGNORECASE)
_WAKE = re.compile(r"(?:start listening|wake up)", re.IGNORECASE)


def strip_filler(text: str) -> str:
    """'Okay, can you please close the tab?' -> 'close the tab?'"""
    text = text.strip()
    while m := _FILLER.match(text):
        text = text[m.end():]
    return text


def split(text: str) -> list[str]:
    return re.split(r"(?<=[.?!])\s+", text.strip())


class Given:
    """Remembers the last command we passed on, to find what is NEW in a growing text.

    While the user goes on talking, speech-to-text keeps the old sentence in front:
        "Click Cancel."  ->  "Click Cancel. The weather"  ->  "Click Cancel. The weather is"
    Without this, every new word looks like a changed instruction and cancels the click.
    """

    SAME_S = 1.2  # the same final text again so soon is the same sentence, not a repeat

    def __init__(self) -> None:
        self.sentence, self.index, self.t = None, 0, 0.0

    def remember(self, text: str) -> None:
        sentences = split(text)
        self.sentence, self.index, self.t = sentences[-1], len(sentences) - 1, now()

    def new_part(self, intent: Intent) -> str:
        """The text after the command we already passed on ("" = nothing new)."""
        if self.sentence is None:
            return intent.text
        sentences = split(intent.text)
        for i in (self.index, self.index - 1, self.index + 1):  # it may be cut differently now
            if 0 <= i < len(sentences) and not differs_in_meaning(self.sentence, sentences[i]):
                rest = " ".join(sentences[i + 1:])
                if not rest and intent.final and now() - self.t > self.SAME_S:
                    return intent.text  # the user really said it again
                return rest
        self.sentence = None  # a new sentence (or a correction)
        return intent.text


def find_command(text: str) -> str | None:
    """The command in what was said, or None if it was not meant for the agent.

    Speech-to-text sometimes leaves the end of the previous sentence in front ("first
    link. Scroll down."), so start at the first sentence that begins like a command.
    """
    sentences = split(text)
    for i, sentence in enumerate(sentences):
        sentence = _PAUSE_MISHEARD.sub("pause", strip_filler(sentence))
        if _COMMAND.match(sentence):
            return " ".join([sentence, *sentences[i + 1:]])
    return None


awake = True  # False after "Stop listening". The Jerry play button sets it back to True.
# main.py sets it when agent/core/task.py runs: "And also mute it" is passed on as "and mute it",
# so the planner adds the step to the plan instead of replacing the steps not done yet.
mark_additions = False
_ADDITION = re.compile(r"\W*(?:and|also|then)\b", re.IGNORECASE)
# "Write an email" ... (a pause) ... "for my colleague": speech-to-text sent two sentences, and the
# second one alone is no command. Within HALF_S they are one: "write an email for my colleague".
_HALF_EMAIL = re.compile(r"(?:write|send|draft|compose|make|prepare) (?:an? |the )?(?:e-?mail|mail)", re.IGNORECASE)
_REST_OF_EMAIL = re.compile(r"(?:to|for) \S", re.IGNORECASE)
HALF_S = 8.0


async def run(heard: LatestSlot[Intent], commands: LatestSlot[Intent], state: SharedState) -> None:
    """Pass on the sentences that are commands; log and forget the rest."""
    global awake
    awake, seen, given = True, 0, Given()
    half, half_at = "", 0.0  # the last command, if it was "write an email" with no one to send it to
    while True:
        intent = await heard.get_newer(seen)
        seen = heard.seq
        text = given.new_part(intent)
        if not text:
            continue
        if approval.pending is not None:  # Jerry waits for "yes, send it": nothing else is a command now
            if intent.final:
                approval.hear(intent.text, said_at=intent.ts)
                given.remember(intent.text)
            continue
        command = find_command(text)
        if telugu.ENABLED and telugu.is_telugu(text, command is not None):
            if not intent.final:
                continue  # "Volume taggin..." is not an English command: wait for the whole sentence
            english = await telugu.translate(text, state.metrics)  # "YouTube lo ... pettu" -> English
            if english:
                text, command = english, find_command(english)
        said = strip_filler(text).rstrip(" .!?")
        if command is None and half and now() - half_at < HALF_S and _REST_OF_EMAIL.match(said):
            command = f"{half} {said}"  # "write an email" + "for my colleague"
        if intent.final:
            half, half_at = (command.rstrip(" .!?"), now()) if command and _HALF_EMAIL.fullmatch(
                command.rstrip(" .!?")) else ("", 0.0)

        if _WAKE.fullmatch(said):
            if intent.final:
                awake = True
                state.metrics.log("listening", text=intent.text)
            continue
        if memory.FORGET.fullmatch(said):
            if intent.final:
                memory.clear("user said forget")
                voice.say("Okay, forgotten.")
            continue
        sleep = _SLEEP.fullmatch(said)
        if intent.final and (sleep or _STOP.fullmatch(said)):
            state.cancel_all("user said stop")
            command = ""  # an empty intent: nothing to do any more
            if sleep:
                awake = False
                state.metrics.log("not_listening", text=intent.text)
        elif not awake or command is None:
            if intent.final:
                state.metrics.log("speech_ignored", text=text, activation="talk",
                                  reason="not_a_command" if awake else "not_listening")
            continue
        if intent.final:
            given.remember(intent.text)
        if mark_additions and command and _ADDITION.match(text):
            command = "and " + command
        commands.put(Intent(command, intent.version, intent.final, intent.ts))
        state.state_changed.set()
