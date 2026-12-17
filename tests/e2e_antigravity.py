"""End-to-end check: real Antigravity CLI -> codex-free proxy -> stub backend."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))
sys.path.insert(0, str(HERE))

import fake_upstream  # noqa: E402

UPSTREAM_PORT = 8799
PROXY_PORT = 8791


def main() -> int:
    agy = shutil.which("agy")
    if not agy:
        print("SKIP: Antigravity CLI not installed")
        return 0

    fake_upstream.start(UPSTREAM_PORT)
    time.sleep(0.3)
    env = dict(os.environ)
    env["PATH"] = str(Path(agy).parent) + os.pathsep + env.get("PATH", "")
    env.pop("GEMINI_API_KEY", None)
    env.pop("GOOGLE_GEMINI_BASE_URL", None)
    command = [
        sys.executable, "-m", "codex_free", "antigravity",
        "--provider", "custom",
        "--upstream", "http://127.0.0.1:%d/v1" % UPSTREAM_PORT,
        "--model", "stub-model",
        "--port", str(PROXY_PORT),
        "--", "-p", "run the echo command and report what it printed",
        "--dangerously-skip-permissions",
    ]
    env["PYTHONPATH"] = str(HERE.parent / "src")
    print("running:", " ".join(command))
    completed = subprocess.run(
        command, env=env, capture_output=True, text=True,
        stdin=subprocess.DEVNULL, timeout=240, cwd=str(HERE.parent),
    )
    print("--- agy stdout ---")
    print(completed.stdout[-2500:])
    print("--- agy stderr ---")
    print(completed.stderr[-1500:])

    text = completed.stdout + completed.stderr
    checks = {
        "agy exited 0": completed.returncode == 0,
        "tool ran (echo output came back)": "hello-from-antigravity" in text,
        "assistant reply streamed": "tool said:" in text,
        "two upstream turns": len(fake_upstream._Handler.requests) == 2,
        "second turn carried tool result": any(
            m.get("role") == "tool"
            for m in (fake_upstream._Handler.requests[-1].get("messages") or [])
        ),
    }
    for name, ok in checks.items():
        print(("PASS  " if ok else "FAIL  ") + name)
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
