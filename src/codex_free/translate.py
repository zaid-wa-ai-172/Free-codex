"""Convert OpenAI Responses API traffic into Chat Completions requests.

Codex CLI speaks the Responses API and, since its provider `wire_api` only
accepts `responses`, every free-tier and local backend has to be reached
through a translation layer. This module does the request half.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

NAMESPACE_SEPARATOR = "__"


class TranslationError(ValueError):
    """The incoming Responses request cannot be represented as Chat Completions."""


@dataclass(frozen=True)
class ToolSpec:
    """How a flattened chat tool maps back to the Responses tool it came from."""

    kind: str  # "function" | "custom"
    name: str  # the name Codex knows it by


def _as_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    return json.dumps(value)


def _chat_content(parts: Any) -> Any:
    """Flatten Responses content parts into chat message content."""
    if isinstance(parts, str):
        return parts
    if not isinstance(parts, list):
        return _as_text(parts)

    texts: List[str] = []
    images: List[Dict[str, Any]] = []
    for part in parts:
        if not isinstance(part, dict):
            texts.append(_as_text(part))
            continue
        kind = part.get("type")
        if kind in ("input_text", "output_text", "text", "summary_text"):
            texts.append(part.get("text") or "")
        elif kind in ("input_image", "image_url"):
            url = part.get("image_url") or part.get("url")
            if isinstance(url, dict):
                url = url.get("url")
            if url:
                images.append({"type": "image_url", "image_url": {"url": url}})
        elif kind in ("refusal",):
            texts.append(part.get("refusal") or "")
        # Anything else (annotations, encrypted blobs) has no chat equivalent.

    if not images:
        return "".join(texts)
    return [{"type": "text", "text": "".join(texts)}] + images


def _merge_assistant( messages: List[Dict[str, Any]], call: Dict[str, Any]) -> None:
    if messages and messages[-1].get("role") == "assistant":
        messages[-1].setdefault("tool_calls", []).append(call)
        return
    messages.append({"role": "assistant", "content": None, "tool_calls": [call]})


def convert_tools(
    tools: Any, *, keep_namespaces: bool = False
) -> Tuple[List[Dict[str, Any]], Dict[str, ToolSpec]]:
    """Build chat tools plus the map needed to translate calls back."""
    chat_tools: List[Dict[str, Any]] = []
    specs: Dict[str, ToolSpec] = {}
    for tool in tools or []:
        if not isinstance(tool, dict):
            continue
        kind = tool.get("type")
        if kind == "function":
            name = tool.get("name")
            if not name:
                continue
            specs[name] = ToolSpec("function", name)
            chat_tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": name,
                        "description": tool.get("description") or "",
                        "parameters": tool.get("parameters")
                        or {"type": "object", "properties": {}},
                    },
                }
            )
        elif kind == "custom":
            name = tool.get("name")
            if not name:
                continue
            specs[name] = ToolSpec("custom", name)
            chat_tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": name,
                        "description": (tool.get("description") or "")
                        + "\n\nPass the complete tool input in the `input` string.",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "input": {
                                    "type": "string",
                                    "description": "Complete raw tool input.",
                                }
                            },
                            "required": ["input"],
                        },
                    },
                }
            )
        elif kind == "namespace" and keep_namespaces:
            namespace = tool.get("name") or ""
            for child in tool.get("tools") or []:
                if not isinstance(child, dict) or child.get("type") != "function":
                    continue
                child_name = child.get("name")
                if not child_name:
                    continue
                flat = f"{namespace}{NAMESPACE_SEPARATOR}{child_name}"
                specs[flat] = ToolSpec("function", flat)
                chat_tools.append(
                    {
                        "type": "function",
                        "function": {
                            "name": flat,
                            "description": child.get("description") or "",
                            "parameters": child.get("parameters")
                            or {"type": "object", "properties": {}},
                        },
                    }
                )
        # `web_search` and other hosted tools have no chat equivalent.
    return chat_tools, specs


def convert_tool_choice(choice: Any) -> Any:
    if choice is None:
        return None
    if isinstance(choice, str):
        return choice
    if isinstance(choice, dict):
        if choice.get("type") == "function" and choice.get("name"):
            return {"type": "function", "function": {"name": choice["name"]}}
        if choice.get("type") == "custom" and choice.get("name"):
            return {"type": "function", "function": {"name": choice["name"]}}
    return "auto"


def convert_messages(body: Dict[str, Any]) -> List[Dict[str, Any]]:
    messages: List[Dict[str, Any]] = []
    instructions = body.get("instructions")
    if instructions:
        messages.append({"role": "system", "content": instructions})

    items = body.get("input")
    if isinstance(items, str):
        messages.append({"role": "user", "content": items})
        return messages
    if not isinstance(items, list):
        raise TranslationError("input must be a string or a list of items")

    for item in items:
        if not isinstance(item, dict):
            messages.append({"role": "user", "content": _as_text(item)})
            continue
        kind = item.get("type")
        if kind == "message":
            role = item.get("role") or "user"
            if role == "developer":
                role = "system"
            messages.append(
                {"role": role, "content": _chat_content(item.get("content"))}
            )
        elif kind == "function_call":
            _merge_assistant(
                messages,
                {
                    "id": item.get("call_id") or item.get("id") or "",
                    "type": "function",
                    "function": {
                        "name": item.get("name") or "",
                        "arguments": item.get("arguments") or "{}",
                    },
                },
            )
        elif kind == "custom_tool_call":
            _merge_assistant(
                messages,
                {
                    "id": item.get("call_id") or item.get("id") or "",
                    "type": "function",
                    "function": {
                        "name": item.get("name") or "",
                        "arguments": json.dumps({"input": item.get("input") or ""}),
                    },
                },
            )
        elif kind in ("function_call_output", "custom_tool_call_output"):
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": item.get("call_id") or item.get("id") or "",
                    "content": _as_text(item.get("output")),
                }
            )
        elif kind in ("reasoning", "item_reference"):
            continue  # Reasoning blobs and references cannot be replayed.
        else:
            text = _chat_content(item.get("content"))
            if text:
                messages.append({"role": "user", "content": text})
    return messages


def build_chat_request(
    body: Dict[str, Any],
    *,
    model: str,
    keep_namespaces: bool = False,
    reasoning_effort: Optional[str] = None,
    stream_usage: bool = True,
) -> Tuple[Dict[str, Any], Dict[str, ToolSpec]]:
    """Return the Chat Completions body and the tool map for the reply."""
    messages = convert_messages(body)
    if not messages:
        raise TranslationError("no messages in request")

    chat: Dict[str, Any] = {"model": model, "messages": messages, "stream": True}
    if stream_usage:
        chat["stream_options"] = {"include_usage": True}

    tools, specs = convert_tools(
        body.get("tools"), keep_namespaces=keep_namespaces
    )
    if tools:
        chat["tools"] = tools
        choice = convert_tool_choice(body.get("tool_choice"))
        if choice is not None:
            chat["tool_choice"] = choice
        if body.get("parallel_tool_calls") is not None:
            chat["parallel_tool_calls"] = bool(body["parallel_tool_calls"])

    if body.get("max_output_tokens"):
        chat["max_tokens"] = body["max_output_tokens"]
    for key in ("temperature", "top_p"):
        if body.get(key) is not None:
            chat[key] = body[key]
    if reasoning_effort:
        chat["reasoning_effort"] = reasoning_effort
    return chat, specs
