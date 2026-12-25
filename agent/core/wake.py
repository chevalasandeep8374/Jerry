"""Local wake word and stop phrase: "Hey Jerry" wakes Jerry, "Hey Jerry, stop" / "Stop now" /
"Go to sleep" stop it. Runs on this PC only: no audio goes to the cloud for this.

Two detectors with the same interface; bench/wake/compare.py measures both on the user's voice
(the default, "vosk2", runs the Indian and the US Vosk models together: best on the user's takes):

    spotter.feed(pcm)  -> "wake", "stop", "not_wake" or None   pcm: int16 numpy array, 16 kHz mono
                          ("not_wake": the "wake" just before was not "Hey Jerry" after all)
    spotter.reset()

VoskSpotter: offline speech recognition (Vosk) that may only choose between a few phrases.
OwwSpotter:  openWakeWord's audio features + a small classifier we trained for "Hey Jerry"
             (bench/wake/train_oww.py), from Windows voices only, never from the user's recordings.
"""
from __future__ import annotations

import json
import os

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
MODELS = os.path.join(ROOT, "models")
RATE = 16000

WAKE_PHRASES = ("hey jerry",)
STOP_PHRASES = ("hey jerry stop", "jerry stop", "stop now", "go to sleep")
DECOYS = ("hey", "stop", "jerry", "hey jenny", "hey cherry", "hey very", "hey there", "hey sorry", "hey merry",
          "jenny", "cherry", "very", "sorry", "stop the", "stop it", "go to", "sleep", "now",
          "go to settings", "go to school", "settings", "school", "go to see", "slip")
# Words that often follow "Hey Jerry" in one breath ("Hey Jerry, open YouTube"). Without them
# Vosk must explain the rest of the sentence with our few words, and misses the wake word
# (user's set 2: one breath 3/5 -> 5/5; 32 words were no better and cost more CPU).
COMMAND_WORDS = ("open", "play", "search", "youtube", "the", "to", "set", "close")  # 8 words: as good as 32
# "She bought cherry tomatoes": the Indian model heard "hey jerry", with "she bought" as "hey"
# and then 0.36 s until "jerry". In all of the user's takes "jerry" starts right where "hey"
# ends (0.00-0.01 s). The final result has word times; a bigger gap is not a wake word.
MAX_GAP_S = 0.15
# "Hey Jerry, scroll down": at "scr..." the words so far were "hey jerry stop" (all 5 Windows
# voices; also search, set, show, start). A stop is the LAST thing said: the stop phrase ends
# the words, and the person has been quiet for QUIET_CHUNKS x 60 ms since.
QUIET_CHUNKS = 3
QUIET_RMS = 200.0  # quieter than this (or than 15% of the loudest part) is quiet


def kind_of(text: str) -> str | None:
    """Recognised words -> "stop", "wake" or None. Stop wins: "hey jerry stop" is a stop.

    "Hey Jerry" wakes only at the START of what was said: in "...some food, I am really hungry
    now" the Indian model heard "[unk] hey jerry now" ([unk] = other words) and woke Jerry. A
    real call starts with "Hey Jerry"; on the user's recordings this rule found as many takes."""
    if any(text.strip().endswith(p) for p in STOP_PHRASES):  # "stop the music": no
        return "stop"
    if any(text.strip().startswith(p) for p in WAKE_PHRASES):
        return "wake"
    return None


def said_together(words: list[dict]) -> bool:
    """Vosk's final words with times: does "jerry" start right after "hey" (MAX_GAP_S)?"""
    if len(words) < 2 or words[0]["word"] != "hey" or words[1]["word"] != "jerry":
        return True  # not "hey jerry" at the start: nothing to measure
    return words[1]["start"] - words[0]["end"] <= MAX_GAP_S


class VoskSpotter:
    """Vosk with a tiny grammar: it can only hear our phrases, or "[unk]" (anything else)."""

    def __init__(self, model: str = "vosk-model-small-en-in-0.4", min_conf: float = 0.0,
                 use_partial: bool = True) -> None:
        import vosk
        vosk.SetLogLevel(-1)
        self.model = vosk.Model(os.path.join(MODELS, model))
        self.min_conf, self.use_partial = min_conf, use_partial
        # Decoys: with only our phrases to choose from, Vosk hears "Hey Jenny" as "hey jerry".
        # Words that sound close give it something else to pick.
        phrases = [*WAKE_PHRASES, *STOP_PHRASES, *DECOYS, *COMMAND_WORDS, "[unk]"]
        self.grammar = json.dumps(phrases)
        self.reset()

    def reset(self) -> None:
        import vosk
        self.rec = vosk.KaldiRecognizer(self.model, RATE, self.grammar)
        self.rec.SetWords(True)
        self.fired: set[str] = set()  # one event of each kind per utterance
        self.last_partial: str | None = None
        self.peak, self.quiet = 0.0, 0  # the loudest 60 ms of this utterance; quiet chunks since speech

    def _fire(self, kind: str | None) -> str | None:
        if kind is None or kind in self.fired:
            return None
        self.fired.add(kind)
        return kind

    def feed(self, pcm: np.ndarray) -> str | None:
        rms = float(np.sqrt(np.mean(pcm.astype(np.float32) ** 2))) if len(pcm) else 0.0
        self.peak = max(self.peak, rms)
        self.quiet = self.quiet + 1 if rms < max(QUIET_RMS, 0.15 * self.peak) else 0
        if self.rec.AcceptWaveform(pcm.astype(np.int16).tobytes()):
            result = json.loads(self.rec.Result())
            words = [w for w in result.get("result", []) if w["word"] != "[unk]"]
            confident = all(w["conf"] >= self.min_conf for w in words)
            kind = kind_of(result.get("text", "")) if confident else None
            if kind == "wake" and not said_together(result.get("result", [])):
                # A wake from a partial result is fast, but the partials have no word times
                # (asking for them makes Vosk give partials only at the end: 1 s slower),
                # so it is taken back here. (Taking back every wake whose final result is not
                # "hey jerry" also took back 12 of the user's 50 real takes: no.)
                kind = "not_wake" if "wake" in self.fired else None
            fired = self._fire(kind)
            self.fired, self.last_partial, self.peak = set(), None, 0.0  # the utterance is over
            return fired
        if self.use_partial:  # the words so far: fast, but they can still change
            kind = kind_of(json.loads(self.rec.PartialResult()).get("partial", ""))
            if kind == "stop" and self.quiet < QUIET_CHUNKS:
                kind = None  # maybe "hey jerry s(croll ...)": wait until the person is quiet
            stable, self.last_partial = kind == self.last_partial, kind
            return self._fire(kind) if stable else None  # the same in 2 updates in a row (+60 ms)
        return None


class OwwSpotter:
    """openWakeWord features (80 ms frames of 96 numbers) -> our small classifier.

    The classifier looks at the last 16 frames (1.28 s) and says: nothing / "hey jerry" / a stop phrase.
    """

    CLASSES = (None, "wake", "stop")

    def __init__(self, head: str = os.path.join(MODELS, "hey_jerry_oww.npz"), threshold: float = 0.6,
                 frames_needed: int = 2) -> None:
        from openwakeword.utils import AudioFeatures
        self.features = AudioFeatures(inference_framework="onnx")
        w = np.load(head)
        self.layers = [(w[f"W{i}"], w[f"b{i}"]) for i in range(len(w.files) // 2)]
        self.threshold, self.frames_needed = threshold, frames_needed
        self.reset()

    def reset(self) -> None:
        self.features.reset()
        self.pending = np.zeros(0, dtype=np.int16)
        self.run = {"wake": 0, "stop": 0}  # how many 80 ms steps in a row a class has won
        self.quiet = 0                     # steps since the last event (no double events)

    def probabilities(self, x: np.ndarray) -> np.ndarray:
        for i, (w, b) in enumerate(self.layers):
            x = x @ w + b
            if i < len(self.layers) - 1:
                x = np.maximum(x, 0)  # ReLU
        e = np.exp(x - x.max(axis=-1, keepdims=True))
        return e / e.sum(axis=-1, keepdims=True)

    def feed(self, pcm: np.ndarray) -> str | None:
        self.pending = np.concatenate([self.pending, pcm.astype(np.int16)])
        event = None
        while len(self.pending) >= 1280:  # openWakeWord works in 80 ms steps
            step, self.pending = self.pending[:1280], self.pending[1280:]
            self.features(step)
            self.quiet += 1
            p = self.probabilities(self.features.get_features(16).reshape(1, -1))[0]
            for i, kind in enumerate(self.CLASSES[1:], 1):
                self.run[kind] = self.run[kind] + 1 if p[i] >= self.threshold else 0
                if self.run[kind] >= self.frames_needed and self.quiet > 12 and event is None:
                    event, self.quiet = kind, 0
        return event


class EitherSpotter:
    """Several detectors on the same audio: an event if ANY of them hears it. The Indian and
    the US Vosk models miss different takes of the user's voice."""

    def __init__(self, *spotters) -> None:
        self.spotters = spotters
        self.reset()

    def reset(self) -> None:
        for s in self.spotters:
            s.reset()
        self.recent: dict[str, int] = {}  # kind -> chunks since it fired (no double events)

    def feed(self, pcm: np.ndarray) -> str | None:
        kinds = [s.feed(pcm) for s in self.spotters]
        for kind in self.recent:
            self.recent[kind] += 1
        for kind in kinds:
            if kind and self.recent.get(kind, 99) > 25:  # 1.5 s at 60 ms chunks
                self.recent[kind] = 0
                return kind
        return None


def make(name: str = "") -> VoskSpotter | OwwSpotter | EitherSpotter:
    """WAKE_ENGINE=vosk|vosk2|oww chooses (bench/wake/compare.py says which is better)."""
    name = name or os.getenv("WAKE_ENGINE", "vosk2")  # both Vosk models: best on the user's voice
    if name == "oww":
        return OwwSpotter()
    if name == "vosk2":
        return EitherSpotter(VoskSpotter("vosk-model-small-en-in-0.4"), VoskSpotter("vosk-model-small-en-us-0.15"))
    return VoskSpotter()
