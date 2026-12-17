"""A local Responses-to-Chat-Completions proxy for the Codex CLI.

Codex talks to this server on 127.0.0.1; this server talks to whichever
OpenAI-compatible backend you configured.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Iterator, Optional

from . import gemini
from . import providers as provider_registry
from .stream import ResponsesStream
from .translate import TranslationError, build_chat_request

DEFAULT_PORT = 8791
UPSTREAM_TIMEOUT = float(os.environ.get("CODEX_FREE_TIMEOUT", "900"))


@dataclass
class Route:
    provider_id: str
    base_url: str
    model: str
    api_key: Optional[str]


@dataclass
class Config:
    provider: str = "ollama"
    model: str = ""
    upstream: Optional[str] = None
    key_env: Optional[str] = None
    api_key: Optional[str] = None
    keep_namespaces: bool = False
    reasoning_effort: Optional[str] = None
    verbose: bool = False

    def route_for(self, requested_model: str) -> Route:
        provider_id, model = provider_registry.split_model_slug(requested_model)
        if provider_id and provider_id != self.provider:
            provider = provider_registry.get(provider_id)
            return Route(
                provider_id=provider.id,
                base_url=provider.base_url,
                model=model,
                api_key=os.environ.get(provider.key_env or "", "") or None,
            )
        provider = provider_registry.get(self.provider)
        return Route(
            provider_id=provider.id,
            base_url=self.upstream or provider.base_url,
            model=self.model or requested_model,
            api_key=self.api_key
            or (os.environ.get(self.key_env, "") if self.key_env else None)
            or (os.environ.get(provider.key_env, "") if provider.key_env else None),
        )


def log(config: Config, message: str) -> None:
    if config.verbose:
        sys.stderr.write("[codex-free] %s\n" % message)
        sys.stderr.flush()


def _chat_url(base_url: str) -> str:
    base = base_url.rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    return base + "/chat/completions"


def open_upstream(route: Route, payload: Dict[str, Any]):
    headers = {
        "content-type": "application/json",
        "accept": "text/event-stream",
    }
    if route.api_key:
        headers["authorization"] = "Bearer " + route.api_key
    request = urllib.request.Request(
        _chat_url(route.base_url),
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    return urllib.request.urlopen(request, timeout=UPSTREAM_TIMEOUT)


def iter_chunks(response) -> Iterator[Dict[str, Any]]:
    """Yield decoded SSE payloads from an upstream chat completion stream."""
    while True:
        line = response.readline()
        if not line:
            return
        line = line.strip()
        if not line or not line.startswith(b"data:"):
            continue
        data = line[5:].strip()
        if data == b"[DONE]":
            return
        try:
            yield json.loads(data)
        except json.JSONDecodeError:
            continue


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "codex-free"
    config: Config = Config()

    def log_message(self, fmt, *args):  # noqa: A003 - quiet by default
        if self.config.verbose:
            sys.stderr.write("[codex-free] %s\n" % (fmt % args))

    # -- plumbing --------------------------------------------------------
    def _read_json(self) -> Dict[str, Any]:
        length = int(self.headers.get("content-length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            return json.loads(raw or b"{}")
        except json.JSONDecodeError as error:
            raise TranslationError("invalid JSON body: %s" % error) from error

    def _send_json(self, status: int, payload: Dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _start_sse(self) -> None:
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("cache-control", "no-cache")
        self.send_header("transfer-encoding", "chunked")
        self.end_headers()

    def _write_chunk(self, data: bytes) -> None:
        if not data:
            return
        self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
        self.wfile.flush()

    def _end_chunked(self) -> None:
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()

    # -- routes ----------------------------------------------------------
    def do_GET(self):  # noqa: N802 - http.server naming
        path = self.path.split("?")[0].rstrip("/")
        if path in ("/health", ""):
            self._send_json(200, {"status": "ok", "provider": self.config.provider})
            return
        if path.startswith("/v1beta/models"):
            data = []
            for provider in provider_registry.PROVIDERS.values():
                for model in provider.models:
                    slug = "%s/%s" % (provider.id, model)
                    data.append(
                        {
                            "name": "models/" + slug,
                            "displayName": slug,
                            "supportedGenerationMethods": [
                                "generateContent", "streamGenerateContent"],
                        }
                    )
            self._send_json(200, {"models": data})
            return
        if path == "/v1/models":
            data = []
            for provider in provider_registry.PROVIDERS.values():
                for model in provider.models:
                    data.append(
                        {
                            "id": "%s/%s" % (provider.id, model),
                            "object": "model",
                            "owned_by": provider.id,
                        }
                    )
            self._send_json(200, {"object": "list", "data": data})
            return
        self._send_json(404, {"error": {"message": "not found: %s" % path}})

    def do_POST(self):  # noqa: N802 - http.server naming
        if "/models/" in self.path:
            self._handle_gemini()
            return
        path = self.path.split("?")[0].rstrip("/")
        if path != "/v1/responses":
            self._send_json(
                404,
                {
                    "error": {
                        "message": "codex-free only serves /v1/responses, got %s" % path
                    }
                },
            )
            return
        try:
            body = self._read_json()
        except TranslationError as error:
            self._send_json(400, {"error": {"message": str(error)}})
            return

        requested_model = body.get("model") or ""
        route = self.config.route_for(requested_model)
        log(
            self.config,
            "model=%s -> %s (%s)"
            % (requested_model, route.model, route.provider_id),
        )
        try:
            payload, specs = build_chat_request(
                body,
                model=route.model,
                keep_namespaces=self.config.keep_namespaces,
                reasoning_effort=self.config.reasoning_effort,
            )
        except TranslationError as error:
            self._send_json(400, {"error": {"message": str(error)}})
            return

        wants_stream = body.get("stream", True)
        if not wants_stream:
            self._non_streaming(route, payload, specs)
            return

        self._start_sse()
        builder = ResponsesStream(route.model, specs)
        for frame in builder.start():
            self._write_chunk(frame)
        try:
            with open_upstream(route, payload) as upstream:
                for chunk in iter_chunks(upstream):
                    for frame in builder.feed(chunk):
                        self._write_chunk(frame)
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", "replace")[:2000]
            if error.code == 400 and "stream_options" in payload:
                payload.pop("stream_options", None)
                try:
                    with open_upstream(route, payload) as upstream:
                        for chunk in iter_chunks(upstream):
                            for frame in builder.feed(chunk):
                                self._write_chunk(frame)
                    for frame in builder.finish():
                        self._write_chunk(frame)
                    self._end_chunked()
                    return
                except Exception as retry_error:  # noqa: BLE001 - reported to client
                    detail = "%s; retry without stream_options failed: %s" % (
                        detail,
                        retry_error,
                    )
            for frame in builder.fail(
                "upstream %s returned %s: %s"
                % (route.provider_id, error.code, detail),
                code="upstream_http_error",
            ):
                self._write_chunk(frame)
            self._end_chunked()
            return
        except (urllib.error.URLError, socket.timeout, OSError) as error:
            for frame in builder.fail(
                "cannot reach %s at %s: %s"
                % (route.provider_id, route.base_url, error),
                code="upstream_unreachable",
            ):
                self._write_chunk(frame)
            self._end_chunked()
            return
        for frame in builder.finish():
            self._write_chunk(frame)
        self._end_chunked()

    def _non_streaming(self, route: Route, payload: Dict[str, Any], specs) -> None:
        payload = dict(payload, stream=False)
        payload.pop("stream_options", None)
        try:
            with open_upstream(route, payload) as upstream:
                chunk = json.loads(upstream.read() or b"{}")
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", "replace")[:2000]
            self._send_json(
                error.code,
                {"error": {"message": "upstream %s: %s" % (route.provider_id, detail)}},
            )
            return
        except (urllib.error.URLError, socket.timeout, OSError) as error:
            self._send_json(
                502,
                {
                    "error": {
                        "message": "cannot reach %s at %s: %s"
                        % (route.provider_id, route.base_url, error)
                    }
                },
            )
            return

        # Replay the single chunk through the stream builder, then read it back.
        builder = ResponsesStream(route.model, specs)
        list(builder.start())
        list(builder.feed(chunk))
        list(builder.finish())
        self._send_json(200, builder.completed_response())


    # -- Gemini API (Antigravity CLI) ------------------------------------
    def _handle_gemini(self) -> None:
        model_id, method, stream = gemini.parse_path(self.path)
        if not model_id or method not in ("generateContent", "streamGenerateContent"):
            self._send_json(
                404, {"error": {"code": 404, "message": "unsupported path"}})
            return
        try:
            body = self._read_json()
        except TranslationError as error:
            self._send_json(400, {"error": {"code": 400, "message": str(error)}})
            return

        route = self.config.route_for(model_id)
        log(self.config, "gemini model=%s -> %s (%s)"
            % (model_id, route.model, route.provider_id))
        try:
            payload, _ = gemini.build_chat_request(
                body,
                model=route.model,
                keep_namespaces=self.config.keep_namespaces,
                reasoning_effort=self.config.reasoning_effort,
            )
        except (ValueError, TranslationError) as error:
            self._send_json(400, {"error": {"code": 400, "message": str(error)}})
            return

        reply = gemini.GeminiReply(route.model)
        if stream:
            self._start_sse()
            try:
                with open_upstream(route, payload) as upstream:
                    for chunk in iter_chunks(upstream):
                        for piece in reply.feed(chunk):
                            self._write_chunk(
                                ("data: %s\n\n" % json.dumps(piece)).encode())
                self._write_chunk(
                    ("data: %s\n\n" % json.dumps(reply.stream_final())).encode())
            except Exception as error:  # noqa: BLE001 - surfaced to the client
                self._write_chunk(
                    ("data: %s\n\n" % json.dumps(
                        {"error": {"code": 502, "message": str(error)}})).encode())
            self._end_chunked()
            return

        payload = dict(payload, stream=False)
        payload.pop("stream_options", None)
        try:
            with open_upstream(route, payload) as upstream:
                chunk = json.loads(upstream.read() or b"{}")
        except Exception as error:  # noqa: BLE001 - surfaced to the client
            self._send_json(
                502, {"error": {"code": 502, "message": str(error)}})
            return
        reply.feed(chunk)
        self._send_json(200, reply.full_response())


class ProxyServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def make_server(config: Config, port: int = DEFAULT_PORT) -> ProxyServer:
    handler = type("BoundHandler", (Handler,), {"config": config})
    server = ProxyServer(("127.0.0.1", port), handler)
    return server


def serve(config: Config, port: int = DEFAULT_PORT) -> None:
    server = make_server(config, port)
    provider = provider_registry.get(config.provider)
    sys.stderr.write(
        "[codex-free] serving http://127.0.0.1:%d/v1  provider=%s  upstream=%s\n"
        % (port, config.provider, config.upstream or provider.base_url)
    )
    sys.stderr.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def serve_in_thread(config: Config, port: int = DEFAULT_PORT):
    server = make_server(config, port)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server
