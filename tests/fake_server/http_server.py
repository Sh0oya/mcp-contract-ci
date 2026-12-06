"""A fake Streamable HTTP MCP server (MCP 2025-06-18) for tests, standard library only."""

from __future__ import annotations

import json
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tools import tools_for  # noqa: E402


class FakeHttpServer:
    """Run in a background thread: `with FakeHttpServer(sse=True) as url: ...`."""

    def __init__(self, variant: str = "base", sse: bool = False, page_size: int = 0, token: str | None = None):
        self.variant = variant
        self.sse = sse
        self.page_size = page_size
        self.token = token
        self.session_id = uuid.uuid4().hex
        self.requests: list[dict] = []
        self.deleted = False
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # silence
                pass

            def _reply(self, status: int, payload: dict | None, headers: dict | None = None) -> None:
                body = b""
                if payload is not None:
                    if server.sse:
                        body = f"event: message\ndata: {json.dumps(payload)}\n\n".encode()
                        content_type = "text/event-stream"
                    else:
                        body = json.dumps(payload).encode()
                        content_type = "application/json"
                self.send_response(status)
                if payload is not None:
                    self.send_header("Content-Type", content_type)
                for key, value in (headers or {}).items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_DELETE(self):  # noqa: N802
                server.deleted = self.headers.get("Mcp-Session-Id") == server.session_id
                self._reply(200, None)

            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                message = json.loads(self.rfile.read(length))
                server.requests.append({"message": message, "headers": {k.lower(): v for k, v in self.headers.items()}})
                if server.token and self.headers.get("Authorization") != f"Bearer {server.token}":
                    self._reply(401, None)
                    return
                accept = self.headers.get("Accept", "")
                if "application/json" not in accept or "text/event-stream" not in accept:
                    self._reply(406, None)
                    return
                method = message.get("method")
                if method != "initialize":
                    if self.headers.get("MCP-Protocol-Version") != "2025-06-18":
                        self._reply(400, {"jsonrpc": "2.0", "error": {"code": -32600, "message": "bad version"}})
                        return
                    if self.headers.get("Mcp-Session-Id") != server.session_id:
                        self._reply(404, None)
                        return
                if "id" not in message:
                    self._reply(202, None)
                    return
                msg_id = message["id"]
                if method == "initialize":
                    result = {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "fake-http-mcp", "version": "1.0.0"},
                    }
                    self._reply(
                        200,
                        {"jsonrpc": "2.0", "id": msg_id, "result": result},
                        {"Mcp-Session-Id": server.session_id},
                    )
                    return
                if method == "tools/list":
                    tools = tools_for(server.variant)
                    cursor = (message.get("params") or {}).get("cursor")
                    start = int(cursor) if cursor else 0
                    size = server.page_size or len(tools)
                    result = {"tools": tools[start : start + size]}
                    if start + size < len(tools):
                        result["nextCursor"] = str(start + size)
                    self._reply(200, {"jsonrpc": "2.0", "id": msg_id, "result": result})
                    return
                self._reply(200, {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": "nope"}})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.httpd.server_address[1]}/mcp"

    def __enter__(self) -> FakeHttpServer:
        self.thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
