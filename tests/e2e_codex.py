"""End-to-end check: real Codex CLI -> codex-free proxy -> stub chat backend."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))
sys.path.insert(0, str(HERE))

import fake_upstream  # noqa: E402
from codex_free import catalog, server  # noqa: E402
from codex_free.server import Config  # noqa: E402

UPSTREAM_PORT = 8799
PROXY_PORT = 8791


def main() -> int:
    codex = shutil.which("codex") or "/tmp/codex-install/node_modules/.bin/codex"
    if not codex or not Path(codex).exists():
        print("SKIP: codex CLI not installed")
        return 0

    fake_upstream.start(UPSTREAM_PORT)
    config = Config(
        provider="custom",
        model="stub-model",
        upstream="http://127.0.0.1:%d/v1" % UPSTREAM_PORT,
        verbose=True,
    )
    proxy = server.serve_in_thread(config, PROXY_PORT)

    home = Path(tempfile.mkdtemp(prefix="codexfree-", dir=os.path.expanduser("~")))
    catalog_path = catalog.write_catalog(
        home / "codex-free-models.json",
        [catalog.catalog_entry("custom/stub-model", display_name="Stub", priority=0)],
    )

    overrides = []
    for key, value in {
        "model_provider": "codex_free",
        "model_providers.codex_free.name": "codex-free",
        "model_providers.codex_free.base_url": "http://127.0.0.1:%d/v1" % PROXY_PORT,
        "model_providers.codex_free.env_key": "CODEX_FREE_KEY",
        "model_providers.codex_free.wire_api": "responses",
        "model_catalog_json": str(catalog_path),
        "model": "custom/stub-model",
    }.items():
        overrides.extend(["-c", "%s=%s" % (key, json.dumps(value))])

    env = dict(os.environ, CODEX_HOME=str(home), CODEX_FREE_KEY="local-test")
    command = [codex, "exec", *overrides, "--skip-git-repo-check",
               "--sandbox", "read-only", "-c", 'approval_policy="never"',
               "run the echo command and report what it printed"]
    print("running:", " ".join(command))
    completed = subprocess.run(command, env=env, capture_output=True, text=True,
                               stdin=subprocess.DEVNULL, timeout=180)
    print("--- codex stdout ---")
    print(completed.stdout[-3000:])
    print("--- codex stderr ---")
    print(completed.stderr[-2000:])

    proxy.shutdown()
    proxy.server_close()

    text = completed.stdout + completed.stderr
    checks = {
        "codex exited 0": completed.returncode == 0,
        "tool ran (echo output came back)": "hello-from-codex-free" in text,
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
