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

from agent.contracts import Intent, LatestSlot, SharedState

COMMAND_WORDS = (
    "open launch start close quit exit click double-click double tap press select choose "
    "type write enter fill clear delete remove save cancel undo redo copy paste "
    "search find google scroll page go visit switch minimize minimise maximize maximise restore "
    "play pause resume mute unmute volume increase decrease reduce raise lower turn set zoom "
    "refresh reload tick untick uncheck drag move send submit download"
).split()

# Polite or connecting words people put in front of a command.
_FILLER = re.compile(
    r"^(?:(?:hey |ok |okay )?agents?|please|okay|ok|hey|now|just|and|then|so|also|no|wait|actually|"
    r"(?:can|could|will|would) you|i want you to)\b[\s,.:;!-]*", re.IGNORECASE)
_MEDIA = r"(?:the|this|my) (?:video|song|music|movie)"
_COMMAND = re.compile(rf"(?:{'|'.join(COMMAND_WORDS)}|stop {_MEDIA})\b", re.IGNORECASE)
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


def find_command(text: str) -> str | None:
    """The command in what was said, or None if it was not meant for the agent.

    Speech-to-text sometimes leaves the end of the previous sentence in front ("first
    link. Scroll down."), so start at the first sentence that begins like a command.
    """
    sentences = re.split(r"(?<=[.?!])\s+", text.strip())
    for i, sentence in enumerate(sentences):
        sentence = _PAUSE_MISHEARD.sub("pause", strip_filler(sentence))
        if _COMMAND.match(sentence):
            return " ".join([sentence, *sentences[i + 1:]])
    return None


awake = True  # False after "Stop listening". The SkyDive play button sets it back to True.


async def run(heard: LatestSlot[Intent], commands: LatestSlot[Intent], state: SharedState) -> None:
    """Pass on the sentences that are commands; log and forget the rest."""
    global awake
    awake, seen = True, 0
    while True:
        intent = await heard.get_newer(seen)
        seen = heard.seq
        said = strip_filler(intent.text).rstrip(" .!?")
        command = find_command(intent.text)

        if _WAKE.fullmatch(said):
            if intent.final:
                awake = True
                state.metrics.log("listening", text=intent.text)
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
                state.metrics.log("speech_ignored", text=intent.text, activation="talk",
                                  reason="not_a_command" if awake else "not_listening")
            continue
        commands.put(Intent(command, intent.version, intent.final, intent.ts))
        state.state_changed.set()
