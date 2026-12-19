"""Voice latency benchmark: speech_end -> first action, speculative start ON vs OFF.

Nobody has to talk: a sentence is synthesized once with Windows text-to-speech
(16 kHz mono WAV) and played INTO the agent instead of the microphone, in real
time, chunk by chunk, exactly like sounddevice would deliver it. Everything
after the microphone is real: listen.py, Gemini live speech-to-text, voice
activity detection, speculative start, the model, and the click.

Because we know where the speech ends inside the WAV, we log the true end of
the audio ourselves ("audio_end_ref"), so we can report:
  audio_end  -> first action : HEADLINE, what the user feels (includes the
                               end-of-speech detection). Uses audio_end_ref; if
                               it is missing, the brain's own "audio_end".
  speech_end -> first action : secondary, what the agent sees after the
                               speech-to-text has decided the speech ended.
  vad lag                    : brain's audio_end - audio_end_ref (how late its
                               voice activity detection notices the end).

Usage:
    python -m bench.voice_bench                # N=5 per mode, real clicks unless DRY_RUN=1
    python -m bench.voice_bench --runs 3
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
import types
import wave

import numpy as np

from bench import run_bench as rb

# The agent only listens after its wake word (ACTIVATION=wake, the default), so say it.
PHRASES = {"wake": ("Agent, click the green Save button.", "click_save_wake.wav"),
           "always": ("Click the green Save button.", "click_save.wav")}
TASK = {"id": "voice_click_save", "success": {"type": "click", "target": "save"}}
LEAD_IN_S = 4.0  # silence before speaking: the agent has started and connected by then
VOICE_DIR = os.path.join(rb.BENCH, "voice")


# ---------------------------------------------------------------- the fake microphone

def make_wav(text: str, path: str) -> None:
    """Windows text-to-speech -> 16 kHz, 16-bit, mono WAV."""
    script = (
        "Add-Type -AssemblyName System.Speech; "
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
        "$f = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, "
        "[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, "
        "[System.Speech.AudioFormat.AudioChannel]::Mono); "
        f"$s.SetOutputToWaveFile('{path}', $f); $s.Speak('{text}'); $s.Dispose()"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", script], check=True)


def load_speech(path: str) -> tuple[np.ndarray, int]:
    """The samples, and the index of the last sample that is really speech."""
    with wave.open(path, "rb") as w:
        samples = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    loud = np.nonzero(np.abs(samples.astype(np.int32)) > 500)[0]
    return samples, int(loud[-1]) if len(loud) else len(samples)


class FakeMicrophone:
    """Stand-in for sounddevice: plays lead-in silence, the speech, then silence."""

    log: list[tuple[str, float]] = []  # (event, perf_counter), written to the run log later

    def __init__(self, wav_path: str):
        speech, last = load_speech(wav_path)
        lead = np.zeros(int(16000 * LEAD_IN_S), dtype=np.int16)
        self.audio = np.concatenate([lead, speech])
        self.speech_end_sample = len(lead) + last

    def module(self) -> types.ModuleType:
        fake = types.ModuleType("sounddevice")
        mic = self

        class InputStream:
            def __init__(self, samplerate, channels, dtype, blocksize, device, callback):
                self.block, self.callback, self.stop = blocksize, callback, False

            def __enter__(self):
                threading.Thread(target=self.play, daemon=True).start()
                return self

            def __exit__(self, *exc):
                self.stop = True

            def play(self):
                start = time.perf_counter()
                end_t = start + mic.speech_end_sample / 16000
                FakeMicrophone.log.append(("audio_end_ref", end_t))
                k = 0
                while not self.stop:
                    # A real mic delivers each chunk when it has been recorded.
                    time.sleep(max(0.0, start + (k + 1) * self.block / 16000 - time.perf_counter()))
                    chunk = mic.audio[k * self.block:(k + 1) * self.block]
                    if len(chunk) < self.block:
                        chunk = np.concatenate([chunk, np.zeros(self.block - len(chunk), np.int16)])
                    self.callback(chunk.reshape(-1, 1), self.block, None, None)
                    k += 1

        fake.InputStream = InputStream
        return fake


def child(wav_path: str, run: str, timeout: float) -> None:
    """Runs inside the agent process: swap in the fake mic, then start agent.main."""
    from dotenv import load_dotenv
    load_dotenv(os.path.join(rb.ROOT, ".env"))
    mic = FakeMicrophone(wav_path)
    sys.modules["sounddevice"] = mic.module()  # listen.py imports it lazily

    import asyncio
    from agent import main as agent_main
    args = agent_main.parse_args(["--run", run, "--exit-on-done", "--timeout", str(timeout)])
    try:
        asyncio.run(agent_main.main(args))
    finally:
        with open(os.path.join(rb.LOGS, f"{run}.jsonl"), "a", encoding="utf-8") as f:
            for event, t in FakeMicrophone.log:
                f.write(json.dumps({"t": t, "event": event}) + "\n")


# ---------------------------------------------------------------- the benchmark

def summarize(events: list[dict], page: rb.Page, speculative: str, run_id: str) -> dict:
    t_speech = rb.first_t(events, "speech_end")
    t_ref = rb.first_t(events, "audio_end_ref")
    t_vad = rb.first_t(events, "audio_end")  # logged by listen.py (brain), if it does
    t_audio = t_ref if t_ref is not None else t_vad
    actions = [e for e in events if e["event"] == "command_executed" and e.get("kind") != "done"]
    first = actions[0]["t"] if actions else None
    since = lambda t0: None if first is None or t0 is None else round((first - t0) * 1000, 1)
    return {
        "run_id": run_id, "speculative": speculative,
        "speech_end_to_action_ms": since(t_speech),
        "audio_end_to_action_ms": since(t_audio),
        "speech_end_after_audio_ms": None if t_speech is None or t_audio is None
        else round((t_speech - t_audio) * 1000, 1),
        "vad_lag_ms": None if t_ref is None or t_vad is None else round((t_vad - t_ref) * 1000, 1),
        "tokens_in": sum(e.get("input_tokens", 0) for e in events if e["event"] == "model_usage"),
        "tokens_out": sum(e.get("output_tokens", 0) for e in events if e["event"] == "model_usage"),
        "model_calls": sum(e["event"] == "model_request_sent" for e in events),
        "speculative_confirmed": sum(e["event"] == "speculative_confirmed" for e in events),
        "success": page.first(TASK["success"]) is not None,
        "transcript": next((e.get("text") for e in events if e["event"] == "speech_end"), None),
    }


def main() -> None:
    p = argparse.ArgumentParser(description="Voice latency: speculative start ON vs OFF")
    p.add_argument("--runs", type=int, default=5)
    p.add_argument("--tag", default="voice")
    p.add_argument("--activation", choices=list(PHRASES), default="wake",
                   help="wake (default, like the real agent): says 'Agent, ...'; always: no wake word")
    p.add_argument("--child-timeout", type=float, default=20.0, help=argparse.SUPPRESS)
    p.add_argument("--child", nargs=2, metavar=("WAV", "RUN"), help=argparse.SUPPRESS)
    args = p.parse_args()
    timeout = args.child_timeout
    if args.child:
        child(args.child[0], args.child[1], timeout)
        return

    from dotenv import load_dotenv
    load_dotenv(os.path.join(rb.ROOT, ".env"))
    dry = os.getenv("DRY_RUN") == "1"
    os.makedirs(VOICE_DIR, exist_ok=True)
    os.makedirs(rb.LOGS, exist_ok=True)
    phrase, wav_name = PHRASES[args.activation]
    wav = os.path.join(VOICE_DIR, wav_name)
    if not os.path.exists(wav):
        make_wav(phrase, wav)

    with open(os.path.join(rb.BENCH, "tasks.yaml"), encoding="utf-8") as f:
        import yaml
        cfg = yaml.safe_load(f)
    page = rb.Page()
    server = rb.start_server(page, int(cfg.get("port", 8765)))
    rb.open_test_page(cfg["url"])
    time.sleep(3)

    rows = []
    try:
        for rep in range(1, args.runs + 1):
            for mode in ("on", "off"):  # alternate so drift affects both equally
                run_id = f"{args.tag}_spec{mode}_{rep}"
                log_path = os.path.join(rb.LOGS, f"{run_id}.jsonl")
                if os.path.exists(log_path):
                    os.remove(log_path)
                rb.prepare_page(page, run_id, dry, cfg["url"])
                env = dict(os.environ, SPECULATIVE_START="1" if mode == "on" else "0",
                           ACTIVATION=args.activation)
                cmd = [sys.executable, "-m", "bench.voice_bench", "--child", wav, run_id]
                rb.run_agent_process(page, cmd, env, dry, log_path, timeout)
                row = summarize(rb.read_log(log_path), page, mode, run_id)
                rows.append(row)
                print(f"speculative {mode:>3} #{rep}: audio_end->action "
                      f"{rb.fmt(row['audio_end_to_action_ms'])} ms, speech_end->action "
                      f"{rb.fmt(row['speech_end_to_action_ms'])} ms, calls {row['model_calls']}, "
                      f"{'OK' if row['success'] else 'FAIL'}  heard: {row['transcript']!r}")
    except RuntimeError as exc:
        print(f"\nSTOPPED: {exc}")
    finally:
        server.shutdown()

    note = (f"Windows TTS saying \"{phrase}\" (ACTIVATION={args.activation}) fed in real time "
            "instead of a microphone"
            + (", DRY_RUN" if dry else ", real clicks"))
    with open(os.path.join(rb.BENCH, "voice_results.json"), "w", encoding="utf-8") as f:
        json.dump({"meta": {"note": note, "date": time.strftime("%Y-%m-%d %H:%M")},
                   "rows": rows}, f, indent=1)
    print("wrote bench/voice_results.json (run `python -m bench.run_bench --report-only` "
          "to add it to results.md and the README)")


if __name__ == "__main__":
    main()
