"""A tiny OpenAI-compatible chat server used by the tests.

It plays a fixed two-turn script: ask for a shell command, then answer using
the tool output Codex sends back.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    requests = []

    def log_message(self, *args):
        pass

    def _json(self, status, payload):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._json(200, {"object": "list", "data": [{"id": "stub-model"}]})

    def do_POST(self):
        length = int(self.headers.get("content-length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        _Handler.requests.append(body)
        messages = body.get("messages") or []
        saw_tool_result = any(m.get("role") == "tool" for m in messages)

        if saw_tool_result:
            tool_output = [m for m in messages if m.get("role") == "tool"][-1]["content"]
            chunks = [
                {"choices": [{"delta": {"content": "tool said: "}}]},
                {"choices": [{"delta": {"content": tool_output.strip()}}]},
                {"choices": [{"delta": {}, "finish_reason": "stop"}]},
                {"choices": [], "usage": {"prompt_tokens": 100, "completion_tokens": 12,
                                          "total_tokens": 112}},
            ]
        else:
            chunks = [
                {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "call_stub_1",
                    "type": "function", "function": {"name": "exec_command", "arguments": ""}}]}}]},
                {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {
                    "arguments": '{"cmd": "echo hello-from-codex-free", '}}]}}]},
                {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {
                    "arguments": '"yield_time_ms": 1000}'}}]}}]},
                {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
                {"choices": [], "usage": {"prompt_tokens": 200, "completion_tokens": 20,
                                          "total_tokens": 220}},
            ]

        if not body.get("stream"):
            text = "".join(c["choices"][0]["delta"].get("content", "")
                           for c in chunks if c["choices"])
            if saw_tool_result:
                message = {"role": "assistant", "content": text}
                finish = "stop"
            else:
                message = {"role": "assistant", "content": None, "tool_calls": [{
                    "id": "call_stub_1", "type": "function",
                    "function": {"name": "exec_command",
                                 "arguments": '{"cmd": "echo hello-from-codex-free", "yield_time_ms": 1000}'}}]}
                finish = "tool_calls"
            self._json(200, {"id": "chatcmpl-stub", "object": "chat.completion",
                             "model": body.get("model"), "choices": [
                                 {"index": 0, "message": message, "finish_reason": finish}],
                             "usage": {"prompt_tokens": 10, "completion_tokens": 5,
                                       "total_tokens": 15}})
            return

        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("transfer-encoding", "chunked")
        self.end_headers()
        for chunk in chunks:
            payload = dict(chunk, id="chatcmpl-stub", object="chat.completion.chunk",
                           model=body.get("model"))
            data = ("data: %s\n\n" % json.dumps(payload)).encode()
            self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
            self.wfile.flush()
        done = b"data: [DONE]\n\n"
        self.wfile.write(b"%x\r\n%s\r\n" % (len(done), done))
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()


def start(port=8799):
    server = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


if __name__ == "__main__":
    import sys

    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8799
    print("stub chat backend on 127.0.0.1:%d" % port, flush=True)
    server = start(port)
    try:
        while True:
            import time

            time.sleep(1)
    except KeyboardInterrupt:
        server.shutdown()
