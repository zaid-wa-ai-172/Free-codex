"""Command line entry point for codex-free."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import List, Optional

from . import catalog, providers, server
from .server import Config, DEFAULT_PORT

LOCAL_KEY = "codex-free-local"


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
        with urllib.request.urlopen(request, timeout=15) as response:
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


def _write_catalog(args, port: int) -> Path:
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
    path = catalog.codex_home() / "codex-free-models.json"
    return catalog.write_catalog(path, entries)


def cmd_init(args) -> int:
    port = args.port
    catalog_path = _write_catalog(args, port)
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


AGY_INSTALL_HINT = (
    "Install Antigravity CLI with: "
    "curl -fsSL https://antigravity.google/cli/install.sh | bash"
)


def _antigravity_settings(provider_id: str, model: str, *, label: str,
                          supports_thinking: bool) -> dict:
    slug = "%s/%s" % (provider_id, model)
    return {
        "modelProvider": "gemini",
        "customModelsConfig": {
            "customModels": {
                slug: {
                    "modelName": "gemini-api:///models/" + slug,
                    "label": label,
                    "toolFormatterType": "TOOL_FORMATTER_TYPE_NONE",
                    "modelFeatures": {
                        "supportsImages": False,
                        "supportsVideo": False,
                        "supportsAudio": False,
                        "supportsPdf": False,
                        "supportsToolCalls": True,
                        "supportsThinking": supports_thinking,
                    },
                }
            }
        },
    }


def cmd_antigravity(args) -> int:
    agy = shutil.which("agy")
    if not agy:
        print("agy not found on PATH. " + AGY_INSTALL_HINT)
        return 1
    provider = providers.get(args.provider)
    model = args.model or (provider.models[0] if provider.models else "local-model")
    config = Config(
        provider=args.provider,
        model=model,
        upstream=args.upstream,
        key_env=args.key_env,
        api_key=args.api_key,
        keep_namespaces=args.keep_namespaces,
        reasoning_effort=args.reasoning_effort,
        verbose=args.verbose,
    )
    settings = _antigravity_settings(
        args.provider,
        model,
        label="%s (%s)" % (model, provider.label),
        supports_thinking=bool(args.reasoning_effort),
    )
    directory = Path(tempfile.mkdtemp(prefix="codex-free-agy-"))
    settings_path = directory / "settings.json"
    settings_path.write_text(json.dumps(settings, indent=2) + "\n")

    handle = server.serve_in_thread(config, args.port)
    env = dict(os.environ)
    env["GOOGLE_GEMINI_BASE_URL"] = "http://127.0.0.1:%d" % args.port
    env["GEMINI_API_KEY"] = args.api_key or LOCAL_KEY
    slug = "%s/%s" % (args.provider, model)
    command = [agy, "--settings", str(settings_path), "--model", slug] + args.agy_args
    try:
        return subprocess.call(command, env=env)
    except KeyboardInterrupt:
        return 130
    finally:
        handle.shutdown()
        handle.server_close()


def cmd_serve(args) -> int:
    config = Config(
        provider=args.provider,
        model=args.model or "",
        upstream=args.upstream,
        key_env=args.key_env,
        api_key=args.api_key,
        keep_namespaces=args.keep_namespaces,
        reasoning_effort=args.reasoning_effort,
        verbose=args.verbose,
    )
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
        api_key=args.api_key,
        keep_namespaces=args.keep_namespaces,
        reasoning_effort=args.reasoning_effort,
        verbose=args.verbose,
    )
    catalog_path = _write_catalog(args, args.port)
    handle = server.serve_in_thread(config, args.port)
    env = dict(os.environ)
    env["CODEX_FREE_KEY"] = args.api_key or LOCAL_KEY
    command = [codex] + _codex_overrides(args, catalog_path, args.port) + args.codex_args
    try:
        return subprocess.call(command, env=env)
    except KeyboardInterrupt:
        return 130
    finally:
        handle.shutdown()
        handle.server_close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="codex-free",
        description="Run the Codex CLI against free-tier or local models.",
    )
    sub = parser.add_subparsers(dest="command")

    def common(p, with_model=True):
        p.add_argument("--provider", default="ollama", choices=sorted(providers.PROVIDERS))
        if with_model:
            p.add_argument("--model", help="upstream model id")
        p.add_argument("--upstream", help="override the provider base URL")
        p.add_argument("--key-env", help="env var holding the API key")
        p.add_argument("--api-key", help="API key value (prefer --key-env)")
        p.add_argument("--port", type=int, default=DEFAULT_PORT)
        p.add_argument("--keep-namespaces", action="store_true",
                       help="expose namespace tools as ns__tool (experimental)")
        p.add_argument("--reasoning-effort", choices=["low", "medium", "high"],
                       help="forward a reasoning effort to the upstream")
        p.add_argument("--context-window", type=int, default=131072,
                       help="context window to advertise to Codex")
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

    antigravity = sub.add_parser(
        "antigravity",
        help="start the proxy and launch Antigravity CLI against it",
    )
    common(antigravity)
    antigravity.add_argument("agy_args", nargs=argparse.REMAINDER,
                             help="arguments passed to agy (put them after --)")
    antigravity.set_defaults(func=cmd_antigravity)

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
    if getattr(args, "agy_args", None) and args.agy_args and args.agy_args[0] == "--":
        args.agy_args = args.agy_args[1:]
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
