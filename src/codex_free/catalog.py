"""Write the Codex-side configuration: a model catalog and a provider block."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

PROVIDER_KEY = "codex_free"
BASE_INSTRUCTIONS = (
    "You are Codex, a coding agent. Help the user understand, modify, test and "
    "review code in their workspace. Use the available tools, keep changes "
    "small, and verify your work before reporting it."
)

REASONING_LEVELS = {
    "low": "Fast responses with lighter reasoning",
    "medium": "Balances speed and reasoning depth for everyday tasks",
    "high": "Greater reasoning depth for complex problems",
}


def catalog_entry(
    slug: str,
    *,
    display_name: Optional[str] = None,
    context_window: int = 131072,
    supports_reasoning: bool = False,
    priority: int = 0,
) -> Dict[str, Any]:
    """One model entry in the shape Codex reads from `model_catalog_json`."""
    entry: Dict[str, Any] = {
        "slug": slug,
        "display_name": display_name or slug,
        "description": "Reached through codex-free",
        "supported_reasoning_levels": [
            {"effort": effort, "description": text}
            for effort, text in REASONING_LEVELS.items()
        ]
        if supports_reasoning
        else [],
        "shell_type": "shell_command",
        "visibility": "list",
        "supported_in_api": True,
        "priority": priority,
        "additional_speed_tiers": [],
        "service_tiers": [],
        "base_instructions": BASE_INSTRUCTIONS,
        "supports_reasoning_summaries": supports_reasoning,
        "support_verbosity": True,
        "default_verbosity": "low",
        "apply_patch_tool_type": "freeform",
        "web_search_tool_type": "text_and_image",
        "truncation_policy": {"mode": "tokens", "limit": 10000},
        "supports_parallel_tool_calls": True,
        "supports_image_detail_original": True,
        "context_window": context_window,
        "max_context_window": context_window,
        "effective_context_window_percent": 95,
        "experimental_supported_tools": [],
        "input_modalities": ["text"],
        "supports_search_tool": False,
        "use_responses_lite": False,
    }
    if supports_reasoning:
        entry["default_reasoning_level"] = "medium"
        entry["default_reasoning_summary"] = "none"
    return entry


def write_catalog(path: Path, entries: List[Dict[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"models": entries}, indent=2) + "\n")
    return path


def codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


TOP_LEVEL_KEYS = ("model_provider", "model", "model_catalog_json")


def provider_toml(base_url: str, key_env: str = "CODEX_FREE_KEY") -> str:
    """The provider table on its own."""
    return (
        "[model_providers.%s]\n"
        'name = "codex-free"\n'
        'base_url = "%s"\n'
        'env_key = "%s"\n'
        'wire_api = "responses"\n'
        "stream_idle_timeout_ms = 600000\n"
    ) % (PROVIDER_KEY, base_url, key_env)


def config_block(
    base_url: str,
    *,
    model: Optional[str] = None,
    catalog_path: Optional[Path] = None,
    key_env: str = "CODEX_FREE_KEY",
) -> str:
    """A complete, valid config fragment: top-level keys first, then the table."""
    lines = ['model_provider = "%s"' % PROVIDER_KEY]
    if model:
        lines.append('model = "%s"' % model)
    if catalog_path:
        lines.append('model_catalog_json = "%s"' % catalog_path)
    return "\n".join(lines) + "\n\n" + provider_toml(base_url, key_env)


def install_config_block(
    base_url: str,
    *,
    model: Optional[str] = None,
    catalog_path: Optional[Path] = None,
) -> Path:
    """Add or replace the codex-free settings in ~/.codex/config.toml.

    Top-level keys go first so they cannot land inside whatever table the file
    happened to end with; the provider table is appended at the end.
    """
    path = codex_home() / "config.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = path.read_text() if path.exists() else ""
    header = "[model_providers.%s]" % PROVIDER_KEY
    kept: List[str] = []
    skipping = False
    for line in existing.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            skipping = stripped == header
        if skipping:
            continue
        if any(stripped.startswith(key + " =") for key in TOP_LEVEL_KEYS):
            continue
        kept.append(line)

    head = ['model_provider = "%s"' % PROVIDER_KEY]
    if model:
        head.append('model = "%s"' % model)
    if catalog_path:
        head.append('model_catalog_json = "%s"' % catalog_path)

    body = "\n".join(kept).strip()
    parts = ["\n".join(head)]
    if body:
        parts.append(body)
    parts.append(provider_toml(base_url))
    path.write_text("\n\n".join(parts) + "\n")
    return path
