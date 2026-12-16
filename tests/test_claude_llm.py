"""Cek bentuk request ke Claude API memakai server tiruan lokal (tanpa jaringan/kredit)."""

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from livehost.brain.llm import ClaudeLLM
from livehost.brain.prompts import REPLY_SCHEMA

CAPTURED = {}


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        CAPTURED["body"], CAPTURED["beta"] = body, self.headers.get("anthropic-beta")
        resp = {"id": "msg_1", "type": "message", "role": "assistant", "model": body["model"],
                "content": [{"type": "text", "text": json.dumps({"reply": "Kak A, ok", "used_fact_ids": [],
                                                                 "needs_admin": False, "admin_note": ""})}],
                "stop_reason": "end_turn", "stop_sequence": None,
                "usage": {"input_tokens": 10, "output_tokens": 5}}
        data = json.dumps(resp).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


def test_request_shape(monkeypatch):
    srv = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("ANTHROPIC_BASE_URL", f"http://127.0.0.1:{srv.server_port}")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-dummy")
    llm = ClaudeLLM("claude-opus-5-5")
    out = asyncio.run(llm.json("sistem", "{}", REPLY_SCHEMA, effort="low", max_tokens=500))
    srv.shutdown()
    assert out["reply"] == "Kak A, ok"
    b = CAPTURED["body"]
    assert b["model"] == "claude-opus-5-5"
    assert b["output_config"]["effort"] == "low"
    assert b["output_config"]["format"]["type"] == "json_schema"
    assert b["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert b["fallbacks"] == "default"
    assert "server-side-fallback-2026-07-01" in CAPTURED["beta"]
