"""Unit tests for the translation layer. Run with `python -m unittest`."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from codex_free import catalog, providers, translate  # noqa: E402
from codex_free.stream import ResponsesStream  # noqa: E402


def codex_request(**overrides):
    body = {
        "model": "stub-model",
        "stream": True,
        "store": False,
        "instructions": "be brief",
        "input": [
            {"type": "message", "role": "developer", "content": [
                {"type": "input_text", "text": "you are codex"}]},
            {"type": "message", "role": "user", "content": [
                {"type": "input_text", "text": "hi"}]},
        ],
        "tools": [
            {"type": "function", "name": "exec_command", "description": "run",
             "parameters": {"type": "object", "properties": {"cmd": {"type": "string"}}}},
            {"type": "namespace", "name": "goals", "tools": [
                {"type": "function", "name": "create_goal", "description": "goal",
                 "parameters": {"type": "object", "properties": {}}}]},
            {"type": "custom", "name": "apply_patch", "description": "patch"},
            {"type": "web_search"},
        ],
        "tool_choice": "auto",
        "parallel_tool_calls": True,
        "max_output_tokens": 512,
        "temperature": 0.2,
        "reasoning": {"summary": "auto"},
    }
    body.update(overrides)
    return body


class ToolTests(unittest.TestCase):
    def test_core_tools_survive_and_hosted_tools_do_not(self):
        tools, specs = translate.convert_tools(codex_request()["tools"])
        names = [tool["function"]["name"] for tool in tools]
        self.assertIn("exec_command", names)
        self.assertIn("apply_patch", names)
        self.assertNotIn("goals__create_goal", names)
        self.assertEqual(len(tools), 2)
        self.assertEqual(specs["apply_patch"].kind, "custom")

    def test_namespaces_can_be_flattened(self):
        tools, specs = translate.convert_tools(
            codex_request()["tools"], keep_namespaces=True
        )
        names = [tool["function"]["name"] for tool in tools]
        self.assertIn("goals__create_goal", names)
        self.assertEqual(specs["goals__create_goal"].name, "goals__create_goal")

    def test_custom_tool_takes_one_string(self):
        tools, _ = translate.convert_tools(codex_request()["tools"])
        custom = [t for t in tools if t["function"]["name"] == "apply_patch"][0]
        params = custom["function"]["parameters"]
        self.assertEqual(list(params["properties"]), ["input"])
        self.assertEqual(params["required"], ["input"])

    def test_tool_choice_forms(self):
        self.assertEqual(translate.convert_tool_choice("auto"), "auto")
        self.assertEqual(
            translate.convert_tool_choice({"type": "function", "name": "exec_command"}),
            {"type": "function", "function": {"name": "exec_command"}},
        )


class MessageTests(unittest.TestCase):
    def test_roles_and_instructions(self):
        messages = translate.convert_messages(codex_request())
        self.assertEqual(messages[0], {"role": "system", "content": "be brief"})
        self.assertEqual(messages[1]["role"], "system")
        self.assertEqual(messages[2], {"role": "user", "content": "hi"})

    def test_tool_call_round_trip(self):
        body = codex_request(
            input=[
                {"type": "message", "role": "user", "content": [
                    {"type": "input_text", "text": "ls"}]},
                {"type": "reasoning", "summary": []},
                {"type": "function_call", "call_id": "call_1",
                 "name": "exec_command", "arguments": "{\"cmd\":\"ls\"}"},
                {"type": "function_call_output", "call_id": "call_1",
                 "output": "file.txt"},
            ]
        )
        messages = translate.convert_messages(body)
        assistant = [m for m in messages if m.get("role") == "assistant"][0]
        self.assertEqual(assistant["tool_calls"][0]["id"], "call_1")
        self.assertEqual(assistant["tool_calls"][0]["function"]["name"], "exec_command")
        self.assertEqual(messages[-1], {
            "role": "tool", "tool_call_id": "call_1", "content": "file.txt"})

    def test_consecutive_calls_share_one_assistant_turn(self):
        body = codex_request(input=[
            {"type": "function_call", "call_id": "a", "name": "f", "arguments": "{}"},
            {"type": "function_call", "call_id": "b", "name": "f", "arguments": "{}"},
        ])
        messages = translate.convert_messages(body)
        assistants = [m for m in messages if m.get("role") == "assistant"]
        self.assertEqual(len(assistants), 1)
        self.assertEqual(len(assistants[0]["tool_calls"]), 2)

    def test_custom_tool_output_maps_to_tool_message(self):
        body = codex_request(input=[
            {"type": "custom_tool_call", "call_id": "c1", "name": "apply_patch",
             "input": "*** Begin Patch"},
            {"type": "custom_tool_call_output", "call_id": "c1", "output": "done"},
        ])
        messages = translate.convert_messages(body)
        assistant = [m for m in messages if m.get("role") == "assistant"][0]
        args = json.loads(assistant["tool_calls"][0]["function"]["arguments"])
        self.assertEqual(args["input"], "*** Begin Patch")
        self.assertEqual(messages[-1]["tool_call_id"], "c1")

    def test_image_parts_become_image_content(self):
        body = codex_request(input=[{"type": "message", "role": "user", "content": [
            {"type": "input_text", "text": "look"},
            {"type": "input_image", "image_url": "data:image/png;base64,AAA"}]}])
        user = [m for m in translate.convert_messages(body) if m["role"] == "user"][-1]
        content = user["content"]
        self.assertEqual(content[1]["type"], "image_url")


class RequestTests(unittest.TestCase):
    def test_limits_and_flags(self):
        chat, _ = translate.build_chat_request(codex_request(), model="m")
        self.assertEqual(chat["max_tokens"], 512)
        self.assertEqual(chat["temperature"], 0.2)
        self.assertTrue(chat["stream"])
        self.assertEqual(chat["stream_options"], {"include_usage": True})
        self.assertTrue(chat["parallel_tool_calls"])
        self.assertNotIn("reasoning_effort", chat)

    def test_reasoning_effort_is_opt_in(self):
        chat, _ = translate.build_chat_request(
            codex_request(), model="m", reasoning_effort="medium"
        )
        self.assertEqual(chat["reasoning_effort"], "medium")

    def test_empty_input_is_rejected(self):
        with self.assertRaises(translate.TranslationError):
            translate.build_chat_request({"input": []}, model="m")


class StreamTests(unittest.TestCase):
    def collect(self, builder):
        frames = list(builder.start())
        frames += list(builder.feed({"choices": [
            {"delta": {"content": "hello"}}]}))
        frames += list(builder.feed({"choices": [
            {"delta": {"tool_calls": [{"index": 0, "id": "call_9", "function": {
                "name": "exec_command", "arguments": "{\"cmd\":"}}]}}]}))
        frames += list(builder.feed({"choices": [
            {"delta": {"tool_calls": [{"index": 0, "function": {
                "arguments": "\"ls\"}"}}]}}], "usage": {
                    "prompt_tokens": 7, "completion_tokens": 3,
                    "total_tokens": 10}}))
        frames += list(builder.finish())
        return [json.loads(frame.decode().split("data: ", 1)[1]) for frame in frames]

    def test_event_sequence(self):
        events = self.collect(ResponsesStream("m", {}))
        names = [event["type"] for event in events]
        self.assertEqual(names[0], "response.created")
        self.assertIn("response.output_text.delta", names)
        self.assertIn("response.function_call_arguments.delta", names)
        self.assertEqual(names[-1], "response.completed")
        completed = events[-1]["response"]
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(len(completed["output"]), 2)
        self.assertEqual(completed["output"][0]["content"][0]["text"], "hello")
        self.assertEqual(completed["output"][1]["call_id"], "call_9")
        self.assertEqual(completed["output"][1]["arguments"], "{\"cmd\":\"ls\"}")
        self.assertEqual(completed["usage"]["input_tokens"], 7)
        self.assertEqual(completed["usage"]["total_tokens"], 10)

    def test_sequence_numbers_are_dense(self):
        events = self.collect(ResponsesStream("m", {}))
        self.assertEqual([event["sequence_number"] for event in events],
                         list(range(len(events))))

    def test_empty_reply_still_produces_a_message(self):
        builder = ResponsesStream("m", {})
        frames = list(builder.start()) + list(builder.finish())
        completed = json.loads(frames[-1].decode().split("data: ", 1)[1])
        self.assertEqual(completed["response"]["output"][0]["type"], "message")

    def test_failure_event(self):
        builder = ResponsesStream("m", {})
        list(builder.start())
        frames = list(builder.fail("boom"))
        payload = json.loads(frames[0].decode().split("data: ", 1)[1])
        self.assertEqual(payload["type"], "response.failed")
        self.assertEqual(payload["response"]["error"]["message"], "boom")


class CatalogTests(unittest.TestCase):
    def test_entry_has_the_fields_codex_reads(self):
        entry = catalog.catalog_entry("groq/llama-3.3-70b-versatile",
                                      context_window=32768)
        for key in ("slug", "display_name", "shell_type", "visibility",
                    "supported_in_api", "context_window", "max_context_window",
                    "input_modalities", "base_instructions"):
            self.assertIn(key, entry)
        self.assertEqual(entry["context_window"], 32768)
        self.assertEqual(entry["supported_reasoning_levels"], [])

    def test_reasoning_entry_advertises_levels(self):
        entry = catalog.catalog_entry("m", supports_reasoning=True)
        self.assertEqual(len(entry["supported_reasoning_levels"]), 3)
        self.assertEqual(entry["default_reasoning_level"], "medium")

    def test_config_block_is_valid_toml(self):
        try:
            import tomllib
        except ModuleNotFoundError:  # Python < 3.11
            self.skipTest("tomllib not available")
        text = catalog.config_block(
            "http://127.0.0.1:8791/v1", model="ollama/qwen3-coder:30b",
            catalog_path=Path("/tmp/catalog.json"))
        parsed = tomllib.loads(text)
        self.assertEqual(parsed["model_provider"], "codex_free")
        self.assertEqual(parsed["model"], "ollama/qwen3-coder:30b")
        provider = parsed["model_providers"]["codex_free"]
        self.assertEqual(provider["wire_api"], "responses")
        self.assertEqual(provider["base_url"], "http://127.0.0.1:8791/v1")


class ConfigInstallTests(unittest.TestCase):
    def test_install_keeps_other_settings(self):
        import os
        import tempfile

        home = tempfile.mkdtemp()
        old = os.environ.get("CODEX_HOME")
        os.environ["CODEX_HOME"] = home
        try:
            path = Path(home) / "config.toml"
            path.write_text(
                'model = "gpt-5-codex"\n'
                'approval_policy = "on-request"\n\n'
                "[model_providers.other]\n"
                'name = "Other"\n'
                'base_url = "https://example.invalid/v1"\n\n'
                "[model_providers.codex_free]\n"
                'name = "stale"\n'
            )
            catalog.install_config_block(
                "http://127.0.0.1:8791/v1", model="groq/llama-3.3-70b-versatile")
            text = path.read_text()
            self.assertIn('approval_policy = "on-request"', text)
            self.assertIn("[model_providers.other]", text)
            self.assertNotIn("stale", text)
            self.assertEqual(text.count("[model_providers.codex_free]"), 1)
            self.assertEqual(text.count('model = "'), 1)
            self.assertIn('model = "groq/llama-3.3-70b-versatile"', text)
            self.assertIn('model_provider = "codex_free"', text)
            lines = text.splitlines()
            self.assertTrue(lines[0].startswith("model_provider"))
            self.assertGreater(
                text.index("[model_providers.codex_free]"),
                text.index("[model_providers.other]"),
            )
        finally:
            if old is None:
                os.environ.pop("CODEX_HOME", None)
            else:
                os.environ["CODEX_HOME"] = old


class ProviderTests(unittest.TestCase):
    def test_slug_routing(self):
        self.assertEqual(providers.split_model_slug("groq/llama-3.3-70b-versatile"),
                         ("groq", "llama-3.3-70b-versatile"))
        self.assertEqual(providers.split_model_slug("gpt-5-codex"), (None, "gpt-5-codex"))
        self.assertEqual(providers.split_model_slug("unknown/model"), (None, "unknown/model"))

    def test_every_provider_has_a_base_url(self):
        for provider in providers.PROVIDERS.values():
            self.assertTrue(provider.base_url.startswith("http"))


if __name__ == "__main__":
    unittest.main()
