"""Jerry's own offline test scripts (bench/test_*.py), run by pytest so that one command,
`python -m pytest`, checks everything. Each script prints PASS/FAIL lines and exits non-zero
if any check failed. Scripts that need the cloud or real key presses are not run here:
test_esc (real Esc presses), test_idle_stop, test_memory_tokens, test_plan_stt,
test_telugu_voice and test_wake_stt (real speech-to-text / model, they cost money).
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
OFFLINE = ["approval", "assistant", "brain_text", "buttons", "direct", "elements", "memory", "next_song",
           "prefill", "retarget", "talk", "task", "telugu", "tools", "video", "wake_gap"]


@pytest.mark.parametrize("name", OFFLINE)
def test_suite(name):
    env = dict(os.environ, DRY_RUN="1", JERRY_SPEAK="0", PYTHONIOENCODING="utf-8",
               GEMINI_API_KEY="offline-test-no-key")
    for own in ("TELUGU", "ELEMENTS", "DIRECT_CLICK"):  # tests/conftest.py settings: each script sets its own
        env.pop(own, None)
    run = subprocess.run([sys.executable, "-m", f"bench.test_{name}"], cwd=ROOT, env=env,
                         capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
    failed = [line for line in run.stdout.splitlines() if line.startswith("FAIL")]
    assert run.returncode == 0 and not failed, (
        f"bench.test_{name} exit {run.returncode}\n" + "\n".join(failed[:20]) + "\n" + run.stderr[-2000:])
