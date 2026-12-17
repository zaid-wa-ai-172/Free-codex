"""Command line entry point for codex-free."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import List, Optional

from . import catalog, providers, server
from . import telegram_bridge, telegram_task, telegram_voice
from .telegram_policy import ToolPolicy
from .dashboard import DEFAULT_PORT as DASHBOARD_PORT, cmd_dashboard
from .server import Config, DEFAULT_PORT

def _key_for(provider: providers.Provider, override_env: Optional[str]) -> Optional[str]:
    env = override_env or provider.key_env
    return os.environ.get(env) if env else None


def _check_backend(config: Config, port: int) -> int:
    provider = providers.get(config.provider)
    base = (config.upstream or provider.base_url).rstrip("/")
    key = config.api_key or _key_for(provider, config.key_env)
    request = urllib.request.Request(base + "/models")
    if key:
        request.add_header("authorization", "Bearer " + key)
    try:
        with server.UPSTREAM_OPENER.open(request, timeout=15) as response:
            body = json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        print("  upstream %s answered %s" % (base, error.code))
        return 1
    except (urllib.error.URLError, OSError) as error:
        print("  cannot reach %s: %s" % (base, error))
        return 1
    names = [m.get("id") for m in body.get("data") or [] if m.get("id")]
    print("  upstream %s ok, %d models advertised" % (base, len(names)))
    if names:
        print("  e.g. " + ", ".join(names[:5]))
    return 0


def cmd_models(args) -> int:
    for provider in providers.PROVIDERS.values():
        kind = "local" if provider.local else "cloud"
        key = provider.key_env or "-"
        print("%-12s %-26s %-6s key=%-20s %s" % (
            provider.id, provider.label, kind, key, provider.base_url))
        if provider.models:
            for model in provider.models:
                print("    %s/%s" % (provider.id, model))
    return 0


def cmd_doctor(args) -> int:
    ok = True
    print("codex-free doctor")
    codex = shutil.which("codex")
    print("  codex CLI: %s" % (codex or "NOT FOUND (npm i -g @openai/codex)"))
    ok = ok and bool(codex)
    provider = providers.get(args.provider)
    key = _key_for(provider, args.key_env)
    if provider.key_env and not key:
        print("  key: %s is not set" % (provider.key_env or args.key_env))
        ok = False
    elif provider.key_env:
        print("  key: %s is set" % (provider.key_env or args.key_env))
    else:
        print("  key: not needed (%s)" % provider.label)
    config = Config(
        provider=args.provider,
        upstream=args.upstream,
        key_env=args.key_env,
    )
    if _check_backend(config, args.port) != 0:
        ok = False
    print("  result: %s" % ("ready" if ok else "problems above"))
    return 0 if ok else 1


def _codex_overrides(args, catalog_path: Path, port: int) -> List[str]:
    provider = providers.get(args.provider)
    model = args.model or (provider.models[0] if provider.models else "local-model")
    values = {
        "model_provider": catalog.PROVIDER_KEY,
        "model_providers.%s.name" % catalog.PROVIDER_KEY: "codex-free",
        "model_providers.%s.base_url" % catalog.PROVIDER_KEY: "http://127.0.0.1:%d/v1" % port,
        "model_providers.%s.env_key" % catalog.PROVIDER_KEY: "CODEX_FREE_KEY",
        "model_providers.%s.wire_api" % catalog.PROVIDER_KEY: "responses",
        "model_providers.%s.stream_idle_timeout_ms" % catalog.PROVIDER_KEY: 600000,
        "model_catalog_json": str(catalog_path),
        "model": "%s/%s" % (args.provider, model),
    }
    out: List[str] = []
    for key, value in values.items():
        out.extend(["-c", "%s=%s" % (key, json.dumps(value))])
    return out


def _write_catalog(args, path: Optional[Path] = None) -> Path:
    provider = providers.get(args.provider)
    models = [args.model] if args.model else list(provider.models) or ["local-model"]
    entries = [
        catalog.catalog_entry(
            "%s/%s" % (args.provider, model),
            display_name="%s (%s)" % (model, provider.label),
            context_window=args.context_window,
            supports_reasoning=bool(args.reasoning_effort),
            priority=index,
        )
        for index, model in enumerate(models)
    ]
    path = path or catalog.codex_home() / "codex-free-models.json"
    return catalog.write_catalog(path, entries)


def cmd_init(args) -> int:
    port = args.port
    catalog_path = _write_catalog(args)
    config = catalog.install_config_block(
        "http://127.0.0.1:%d/v1" % port,
        model="%s/%s" % (
            args.provider,
            args.model or (providers.get(args.provider).models or ("local-model",))[0],
        ),
        catalog_path=catalog_path,
    )
    print("wrote provider block to %s" % config)
    print("wrote model catalog to %s" % catalog_path)
    print("")
    print("Next:")
    print("  1. start the proxy:   codex-free serve --provider %s" % args.provider)
    print("  2. run Codex:         codex")
    print("")
    print("Or skip the config file and use `codex-free run` instead.")
    return 0


def cmd_serve(args) -> int:
    token = os.environ.get("CODEX_FREE_KEY")
    if not token:
        print("Set CODEX_FREE_KEY to the same local-only token in the proxy and Codex environments.")
        return 1
    config = Config(
        provider=args.provider,
        model=args.model or "",
        upstream=args.upstream,
        key_env=args.key_env,
        keep_namespaces=args.keep_namespaces,
        reasoning_effort=args.reasoning_effort,
        verbose=args.verbose,
    )
    config.client_token = token
    server.serve(config, args.port)
    return 0


def cmd_run(args) -> int:
    codex = shutil.which("codex")
    if not codex:
        print("codex not found on PATH. Install it with: npm install -g @openai/codex")
        return 1
    config = Config(
        provider=args.provider,
        model=args.model or "",
        upstream=args.upstream,
        key_env=args.key_env,
        keep_namespaces=args.keep_namespaces,
        reasoning_effort=args.reasoning_effort,
        verbose=args.verbose,
    )
    with tempfile.TemporaryDirectory(prefix="codex-free-") as directory:
        catalog_path = _write_catalog(args, Path(directory) / "models.json")
        config.client_token = secrets.token_urlsafe(32)
        handle = server.serve_in_thread(config, args.port)
        env = providers.client_env(args.key_env)
        env["CODEX_FREE_KEY"] = config.client_token
        command = [codex] + _codex_overrides(args, catalog_path, handle.server_port) + args.codex_args
        try:
            return subprocess.call(command, env=env)
        except KeyboardInterrupt:
            return 130
        finally:
            handle.shutdown()
            handle.server_close()



class _TelegramConfig(Config):
    def route_for(self, requested_model: str):
        # A Telegram task cannot switch the proxy to another provider or endpoint.
        return super().route_for("")


def _telegram_reply(stdout: str) -> str:
    answer = ""
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue

        item = event.get("item") or {}
        if event.get("type") == "item.completed" and item.get("type") == "agent_message":
            answer = item.get("text", "")
        if event.get("type") == "turn.failed":
            raise RuntimeError("Codex could not complete the task.")

    return answer


def cmd_telegram(args) -> int:
    try:
        workspace = telegram_task.workspace_root(args.workspace)
        if args.isolated:
            binary = telegram_task.native_binary("codex", args.cli_binary)
            runner = telegram_task.Sandbox(workspace, binary)
        else:
            binary_path = args.cli_binary or shutil.which("codex")
            if not binary_path:
                raise ValueError("Install codex or set --cli-binary first.")
            binary = Path(binary_path).expanduser().resolve(strict=True)
            runner = telegram_task.NativeGuardrails(workspace, binary)
        runner.preflight()
    except (OSError, ValueError) as error:
        print("Telegram cannot start: %s" % error, file=sys.stderr)
        return 2

    provider = providers.get(args.provider)
    model = args.model or (provider.models or ("local-model",))[0]
    token = secrets.token_urlsafe(32)
    config = _TelegramConfig(provider=args.provider, model=model, upstream=args.upstream,
                             key_env=args.key_env, reasoning_effort=args.reasoning_effort,
                             keep_namespaces=args.keep_namespaces, client_token=token,
                             tool_policy=ToolPolicy(workspace, Path("/workspace") if args.isolated else workspace,
                                                    "codex"))
    bot_token = os.environ.get(telegram_bridge.TOKEN_ENV)
    if bot_token and config.route_for("").api_key == bot_token:
        print("The Telegram token cannot also be used as the provider API key.", file=sys.stderr)
        return 2

    def configure(runtime, port, isolated, prompt):
        prompt = ("This is a Telegram coding task. Use apply_patch to edit workspace files; available shell operations are only pwd, ls, rg --files, and single-file cat. "
                  "Do not claim you ran tests. User request follows:\n\n" + prompt)
        _write_catalog(args, runtime / "models.json")
        catalog_location = Path("/bridge/models.json") if isolated else runtime / "models.json"
        overrides = _codex_overrides(args, catalog_location, port)
        command = ["-c", 'approval_policy="never"', "-c", 'web_search="disabled"',
                   "--disable", "apps", "--disable", "hooks"]
        if sys.platform == "win32":
            command += ["-c", 'windows.sandbox="unelevated"']
        command += overrides + ["exec", "--sandbox", "workspace-write", "--skip-git-repo-check",
                                "--ignore-user-config", "--ignore-rules", "--ephemeral", "--json", "-"]
        return command, {"CODEX_FREE_KEY": token}, prompt, _telegram_reply

    bridge_config = telegram_bridge.config_from_env(
        label="codex-free", workspace=workspace, voice_provider=args.voice,
        allowed_chats=args.allowed_chat or None,
        state_dir=Path(args.state_dir).expanduser() if args.state_dir else None)
    bridge_config.history_turns = args.history_turns

    def answer(prompt, cancel):
        return telegram_task.run_task(
            runner, lambda: server.serve_in_thread(config, 0), configure, prompt, cancel)

    print("Telegram workspace: %s" % workspace, flush=True)
    print("Mode: %s" % ("Linux isolation" if args.isolated else "native CLI guardrails (not OS isolation)"),
          flush=True)
    print("Voice notes: %s" % telegram_voice.describe(bridge_config.voice_provider), flush=True)
    print("Chat history: on (%d turns per conversation)" % bridge_config.history_turns, flush=True)
    print("Groups: %s" % (", ".join(str(c) for c in sorted(bridge_config.allowed_chats))
                          if bridge_config.allowed_chats else "private chat only"), flush=True)
    return telegram_bridge.serve(answer, bridge_config)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="codex-free",
        description="Run the Codex CLI against free-tier or local models.",
    )
    sub = parser.add_subparsers(dest="command")

    def common(p, with_model=True, launcher_flags=True):
        p.add_argument("--provider", default="ollama", choices=sorted(providers.PROVIDERS))
        if with_model:
            p.add_argument("--model", help="upstream model id")
        p.add_argument("--upstream", help="override the provider base URL")
        p.add_argument("--key-env", help="env var holding the API key")
        if launcher_flags:
            p.add_argument("--port", type=int, default=DEFAULT_PORT)
        p.add_argument("--keep-namespaces", action="store_true",
                       help="expose namespace tools as ns__tool (experimental)")
        p.add_argument("--reasoning-effort", choices=["low", "medium", "high"],
                       help="forward a reasoning effort to the upstream")
        p.add_argument("--context-window", type=int, default=131072,
                       help="context window to advertise to Codex")
        if launcher_flags:
            p.add_argument("--verbose", action="store_true")

    serve = sub.add_parser("serve", help="run the proxy only")
    common(serve)
    serve.set_defaults(func=cmd_serve)

    run = sub.add_parser("run", help="start the proxy and launch codex")
    common(run)
    run.add_argument("codex_args", nargs=argparse.REMAINDER,
                     help="arguments passed to codex (put them after --)")
    run.set_defaults(func=cmd_run)

    init = sub.add_parser("init", help="write ~/.codex/config.toml provider block")
    common(init)
    init.set_defaults(func=cmd_init)

    telegram = sub.add_parser("telegram", help="run a private Telegram coding bot in the foreground")
    common(telegram, launcher_flags=False)
    telegram.add_argument("--workspace", required=True, help="absolute path to one dedicated project folder")
    telegram.add_argument("--cli-binary", help="path to the installed native CLI binary")
    telegram.add_argument("--isolated", action="store_true", help="require Linux bubblewrap isolation")
    telegram.add_argument("--voice", choices=sorted(telegram_voice.PROVIDERS),
                          help="voice-note transcription: off, local Whisper, or a hosted provider")
    telegram.add_argument("--allowed-chat", type=int, action="append",
                          help="extra numeric Telegram chat id the bot may answer in (group/supergroup)")
    telegram.add_argument("--state-dir", help="folder for conversation history (default: user state folder)")
    telegram.add_argument("--history-turns", type=int, default=40,
                          help="how many earlier turns to send with each task")
    telegram.set_defaults(func=cmd_telegram)

    dashboard = sub.add_parser("dashboard", help="open the local setup dashboard")
    dashboard.add_argument("--port", type=int, default=DASHBOARD_PORT,
                           help="dashboard port (0 picks a free port)")
    dashboard.add_argument("--no-open", action="store_true", help="print the URL without opening a browser")
    dashboard.set_defaults(func=cmd_dashboard)

    models = sub.add_parser("models", help="list known providers and models")
    models.set_defaults(func=cmd_models)

    doctor = sub.add_parser("doctor", help="check codex, keys and upstream")
    common(doctor, with_model=False)
    doctor.set_defaults(func=cmd_doctor)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 1
    if getattr(args, "codex_args", None) and args.codex_args and args.codex_args[0] == "--":
        args.codex_args = args.codex_args[1:]
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
