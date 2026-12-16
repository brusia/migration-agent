"""Scripted OpenAI-compatible endpoint (JSON + SSE) for running a real Hermes agent without an LLM.

Main-turn requests (with `tools`) consume the script in order; auxiliary requests (titles, summaries) get a
fixed text. Every request body is recorded so tests can check what reached the model context.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

MODEL_ID = "eai-agent"


@dataclass
class Text:
    text: str


@dataclass
class Call:
    name: str
    args: dict[str, Any] = field(default_factory=dict)


Step = Text | Call


class FakeLLM:
    def __init__(self, script: list[Step], default_text: str = "done") -> None:
        self.script = list(script)
        self.default_text = default_text
        self.requests: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._seq = 0
        self._server: ThreadingHTTPServer | None = None

    def __enter__(self) -> FakeLLM:
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(self))
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_: object) -> None:
        assert self._server is not None
        self._server.shutdown()
        self._server.server_close()

    @property
    def base_url(self) -> str:
        assert self._server is not None
        return f"http://127.0.0.1:{self._server.server_address[1]}/v1"

    def main_requests(self) -> list[dict[str, Any]]:
        return [r for r in self.requests if r.get("tools")]

    def context_text(self) -> str:
        """Everything the model was shown across main turns."""
        return "\n".join(json.dumps(r.get("messages", []), ensure_ascii=False) for r in self.main_requests())

    def _next(self, body: dict[str, Any]) -> Step:
        with self._lock:
            self.requests.append(body)
            if not body.get("tools"):
                return Text("Summary.")
            return self.script.pop(0) if self.script else Text(self.default_text)

    def _message(self, step: Step) -> tuple[dict[str, Any], str]:
        if isinstance(step, Text):
            return {"role": "assistant", "content": step.text}, "stop"
        with self._lock:
            self._seq += 1
            call_id = f"call_{self._seq}"
        return {"role": "assistant", "content": None, "tool_calls": [{
            "id": call_id, "type": "function",
            "function": {"name": step.name, "arguments": json.dumps(step.args)}}]}, "tool_calls"


def _handler(fake: FakeLLM) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_: object) -> None:
            pass

        def _json(self, status: int, payload: dict[str, Any]) -> None:
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            if self.path.rstrip("/").endswith("/models"):
                self._json(200, {"object": "list", "data": [{"id": MODEL_ID, "object": "model",
                                                             "context_length": 65536}]})
            else:
                self._json(404, {"error": {"message": "not found"}})

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0) or 0)) or b"{}")
            if not self.path.rstrip("/").endswith("/chat/completions"):
                self._json(404, {"error": {"message": "unsupported"}})
                return
            message, finish = fake._message(fake._next(body))
            usage = {"prompt_tokens": 1200, "completion_tokens": 30, "total_tokens": 1230}
            chunk_base = {"id": "chatcmpl-fake", "created": int(time.time()), "model": MODEL_ID}
            if not body.get("stream"):
                self._json(200, {**chunk_base, "object": "chat.completion", "usage": usage,
                                 "choices": [{"index": 0, "message": message, "finish_reason": finish}]})
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            self.end_headers()

            def sse(delta: dict[str, Any], finish_reason: str | None = None, **extra: Any) -> None:
                payload = {**chunk_base, "object": "chat.completion.chunk",
                           "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}], **extra}
                self.wfile.write(f"data: {json.dumps(payload)}\n\n".encode())

            sse({"role": "assistant", "content": ""})
            if message.get("content"):
                sse({"content": message["content"]})
            for i, call in enumerate(message.get("tool_calls") or []):
                sse({"tool_calls": [{"index": i, "id": call["id"], "type": "function",
                                     "function": {"name": call["function"]["name"], "arguments": ""}}]})
                sse({"tool_calls": [{"index": i, "function": {"arguments": call["function"]["arguments"]}}]})
            sse({}, finish, usage=usage)
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
            self.close_connection = True

    return Handler
