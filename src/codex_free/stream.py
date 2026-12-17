"""Rebuild OpenAI Responses API events from Chat Completions stream chunks."""

from __future__ import annotations

import json
import time
import uuid
from typing import Any, Dict, Iterator, List, Optional

from .translate import ToolSpec


def _new_id(prefix: str) -> str:
    return prefix + uuid.uuid4().hex[:24]


def sse(event: str, data: Dict[str, Any]) -> bytes:
    return ("event: %s\ndata: %s\n\n" % (event, json.dumps(data))).encode("utf-8")


class ResponsesStream:
    """Turn upstream chat chunks into the event sequence Codex expects."""

    def __init__(self, model: str, specs: Dict[str, ToolSpec]) -> None:
        self.model = model
        self.specs = specs
        self.response_id = _new_id("resp_")
        self.created_at = int(time.time())
        self.seq = 0
        self.output: List[Dict[str, Any]] = []
        self.usage: Dict[str, Any] = {}
        self._text_index: Optional[int] = None
        self._text_item_id: Optional[str] = None
        self._text: List[str] = []
        self._tools: Dict[int, Dict[str, Any]] = {}
        self._closed = False

    # -- helpers ---------------------------------------------------------
    def _next_seq(self) -> int:
        self.seq += 1
        return self.seq - 1

    def _response_object(self, status: str) -> Dict[str, Any]:
        return {
            "id": self.response_id,
            "object": "response",
            "created_at": self.created_at,
            "status": status,
            "model": self.model,
            "output": list(self.output),
            "usage": self.usage or None,
            "error": None,
            "incomplete_details": None,
            "parallel_tool_calls": True,
        }

    def _frame(self, name: str, payload: Dict[str, Any]) -> bytes:
        payload = dict(payload)
        payload["type"] = name
        payload["sequence_number"] = self._next_seq()
        return sse(name, payload)

    # -- lifecycle -------------------------------------------------------
    def start(self) -> Iterator[bytes]:
        yield self._frame(
            "response.created", {"response": self._response_object("in_progress")}
        )
        yield self._frame(
            "response.in_progress", {"response": self._response_object("in_progress")}
        )

    def _open_text_item(self) -> Iterator[bytes]:
        self._text_index = len(self.output)
        self._text_item_id = _new_id("msg_")
        item = {
            "id": self._text_item_id,
            "type": "message",
            "status": "in_progress",
            "role": "assistant",
            "content": [],
        }
        self.output.append(item)
        yield self._frame(
            "response.output_item.added",
            {"output_index": self._text_index, "item": item},
        )
        yield self._frame(
            "response.content_part.added",
            {
                "item_id": self._text_item_id,
                "output_index": self._text_index,
                "content_index": 0,
                "part": {"type": "output_text", "text": "", "annotations": []},
            },
        )

    def _close_text_item(self) -> Iterator[bytes]:
        if self._text_item_id is None:
            return
        text = "".join(self._text)
        part = {"type": "output_text", "text": text, "annotations": []}
        yield self._frame(
            "response.output_text.done",
            {
                "item_id": self._text_item_id,
                "output_index": self._text_index,
                "content_index": 0,
                "text": text,
            },
        )
        yield self._frame(
            "response.content_part.done",
            {
                "item_id": self._text_item_id,
                "output_index": self._text_index,
                "content_index": 0,
                "part": part,
            },
        )
        item = {
            "id": self._text_item_id,
            "type": "message",
            "status": "completed",
            "role": "assistant",
            "content": [part],
        }
        self.output[self._text_index] = item
        yield self._frame(
            "response.output_item.done",
            {"output_index": self._text_index, "item": item},
        )

    def _tool_item(self, chat_index: int, call_id: str, name: str) -> Dict[str, Any]:
        spec = self.specs.get(name) or ToolSpec("function", name)
        is_custom = spec.kind == "custom"
        output_index = len(self.output)
        item_id = _new_id("ctc_" if is_custom else "fc_")
        item = {
            "id": item_id,
            "type": "custom_tool_call" if is_custom else "function_call",
            "status": "in_progress",
            "call_id": call_id,
            "name": name,
        }
        item["input" if is_custom else "arguments"] = ""
        self.output.append(item)
        record = {
            "output_index": output_index,
            "item_id": item_id,
            "call_id": call_id,
            "name": name,
            "arguments": [],
            "custom": is_custom,
            "opened": False,
        }
        self._tools[chat_index] = record
        return record

    def _open_tool_item(self, record: Dict[str, Any]) -> Iterator[bytes]:
        if record["opened"]:
            return
        record["opened"] = True
        item = dict(self.output[record["output_index"]])
        yield self._frame(
            "response.output_item.added",
            {"output_index": record["output_index"], "item": item},
        )

    def _close_tool_item(self, record: Dict[str, Any]) -> Iterator[bytes]:
        arguments = "".join(record["arguments"])
        if record["custom"]:
            raw = arguments
            try:
                parsed = json.loads(arguments) if arguments else {}
            except json.JSONDecodeError:
                parsed = {}
            if isinstance(parsed, dict) and isinstance(parsed.get("input"), str):
                raw = parsed["input"]
            elif isinstance(parsed, str):
                raw = parsed
            item = {
                "id": record["item_id"],
                "type": "custom_tool_call",
                "status": "completed",
                "call_id": record["call_id"],
                "name": record["name"],
                "input": raw,
            }
        else:
            yield self._frame(
                "response.function_call_arguments.done",
                {
                    "item_id": record["item_id"],
                    "output_index": record["output_index"],
                    "arguments": arguments,
                },
            )
            item = {
                "id": record["item_id"],
                "type": "function_call",
                "status": "completed",
                "call_id": record["call_id"],
                "name": record["name"],
                "arguments": arguments or "{}",
            }
        self.output[record["output_index"]] = item
        yield self._frame(
            "response.output_item.done",
            {"output_index": record["output_index"], "item": item},
        )

    # -- chunk handling --------------------------------------------------
    def feed(self, chunk: Dict[str, Any]) -> Iterator[bytes]:
        if chunk.get("usage"):
            usage = chunk["usage"] or {}
            prompt = usage.get("prompt_tokens") or 0
            completion = usage.get("completion_tokens") or 0
            self.usage = {
                "input_tokens": prompt,
                "output_tokens": completion,
                "total_tokens": usage.get("total_tokens") or prompt + completion,
                "input_tokens_details": {
                    "cached_tokens": (usage.get("prompt_tokens_details") or {}).get(
                        "cached_tokens", 0
                    )
                },
                "output_tokens_details": {
                    "reasoning_tokens": (
                        usage.get("completion_tokens_details") or {}
                    ).get("reasoning_tokens", 0)
                },
            }

        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or {}
            text = delta.get("content")
            if isinstance(text, list):
                text = "".join(
                    part.get("text", "") for part in text if isinstance(part, dict)
                )
            if text:
                if self._text_item_id is None:
                    yield from self._open_text_item()
                self._text.append(text)
                yield self._frame(
                    "response.output_text.delta",
                    {
                        "item_id": self._text_item_id,
                        "output_index": self._text_index,
                        "content_index": 0,
                        "delta": text,
                    },
                )
            for call in delta.get("tool_calls") or []:
                index = call.get("index", 0)
                record = self._tools.get(index)
                if record is None:
                    record = self._tool_item(
                        index,
                        call.get("id") or _new_id("call_"),
                        (call.get("function") or {}).get("name") or "",
                    )
                if not record["opened"]:
                    incoming = (call.get("function") or {}).get("name")
                    if incoming and not record["name"]:
                        record["name"] = incoming
                        self.output[record["output_index"]]["name"] = incoming
                    if record["name"]:
                        yield from self._open_tool_item(record)
                fragment = (call.get("function") or {}).get("arguments")
                if fragment:
                    record["arguments"].append(fragment)
                    if not record["custom"]:
                        yield self._frame(
                            "response.function_call_arguments.delta",
                            {
                                "item_id": record["item_id"],
                                "output_index": record["output_index"],
                                "delta": fragment,
                            },
                        )

    def finish(self) -> Iterator[bytes]:
        if self._closed:
            return
        self._closed = True
        if self._text_item_id is not None:
            yield from self._close_text_item()
        for index in sorted(self._tools):
            record = self._tools[index]
            if not record["opened"]:
                yield from self._open_tool_item(record)
            yield from self._close_tool_item(record)
        if not self.output:
            yield from self._open_text_item()
            self._text.append("")
            yield from self._close_text_item()
        yield self._frame(
            "response.completed", {"response": self._response_object("completed")}
        )

    def fail(self, message: str, code: str = "upstream_error") -> Iterator[bytes]:
        self._closed = True
        payload = self._response_object("failed")
        payload["error"] = {"code": code, "message": message}
        yield self._frame("response.failed", {"response": payload})

    def completed_response(self) -> Dict[str, Any]:
        return self._response_object("completed")
