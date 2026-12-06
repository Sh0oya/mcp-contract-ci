"""A minimal MCP client: `initialize` + `tools/list` over stdio or Streamable HTTP.

Targets MCP revision 2025-06-18. Servers that only speak the 2026-07-28
dialect (no `initialize`, `server/discover` instead) are detected and
reported with a clear error rather than a false pass.
"""

from __future__ import annotations

import contextlib
import json
import os
import queue
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from http.client import HTTPResponse
from typing import Any

from . import __version__
from .config import ServerConfig

PROTOCOL_VERSION = "2025-06-18"
# Revisions that use the `initialize` handshake and the same tools/list shape.
LEGACY_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
MODERN_ERROR_CODES = {-32020, -32021, -32022}
CLIENT_INFO = {"name": "mcp-contract-ci", "version": __version__}
MAX_PAGES = 1000


class McpError(Exception):
    """Runtime failure: unreachable server, timeout, protocol problem."""


class UnsupportedProtocolError(McpError):
    pass


class RpcError(McpError):
    def __init__(self, method: str, error: dict) -> None:
        self.code = error.get("code")
        self.error = error
        super().__init__(f"{method} failed with JSON-RPC error {self.code}: {error.get('message', '')}")


@dataclass
class ServerContract:
    protocol_version: str
    server_name: str
    tools: list[dict]
    pages: int = 1
    probes: list = field(default_factory=list)


def _masked(text: str, secrets: list[str]) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text


class StdioTransport:
    """One JSON-RPC message per line on stdin/stdout. stderr is drained, never parsed."""

    def __init__(self, server: ServerConfig) -> None:
        self.server = server
        self.timeout = server.timeout
        self.stderr_tail: deque[str] = deque(maxlen=20)
        self.non_json_lines = 0
        self.messages: queue.Queue[dict | None] = queue.Queue()
        executable = shutil.which(server.command or "") or server.command
        env = dict(os.environ)
        env.update(server.env)
        kwargs: dict[str, Any] = {}
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
        else:
            kwargs["start_new_session"] = True
        try:
            self.proc = subprocess.Popen(
                [executable, *server.args],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=str(server.cwd) if server.cwd else None,
                env=env,
                **kwargs,
            )
        except OSError as exc:
            raise McpError(f"cannot start `{server.command}`: {exc.strerror or exc}") from exc
        self._readers = [
            threading.Thread(target=self._read_stdout, daemon=True),
            threading.Thread(target=self._read_stderr, daemon=True),
        ]
        for reader in self._readers:
            reader.start()

    def _read_stdout(self) -> None:
        assert self.proc.stdout is not None
        for raw in self.proc.stdout:
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except ValueError:
                self.non_json_lines += 1
                continue
            if isinstance(message, dict):
                self.messages.put(message)
        self.messages.put(None)  # EOF

    def _read_stderr(self) -> None:
        assert self.proc.stderr is not None
        for raw in self.proc.stderr:
            self.stderr_tail.append(raw.decode("utf-8", "replace").rstrip())

    def send(self, message: dict) -> None:
        data = (json.dumps(message, separators=(",", ":")) + "\n").encode("utf-8")
        try:
            assert self.proc.stdin is not None
            self.proc.stdin.write(data)
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            raise McpError(self._exit_message("the server closed its input")) from exc

    def _exit_message(self, what: str) -> str:
        try:
            code = self.proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            code = None
        detail = f" (exit code {code})" if code is not None else ""
        hint = " Run with --verbose to see its stderr." if self.stderr_tail else ""
        return f"{what}{detail}.{hint}"

    def request(self, message: dict) -> dict:
        self.send(message)
        deadline = time.monotonic() + self.timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                extra = f" ({self.non_json_lines} non-JSON line(s) on stdout)" if self.non_json_lines else ""
                raise McpError(f"timed out after {self.timeout:g}s waiting for `{message['method']}`{extra}")
            try:
                incoming = self.messages.get(timeout=min(remaining, 0.25))
            except queue.Empty:
                continue
            if incoming is None:
                raise McpError(self._exit_message(f"the server exited before answering `{message['method']}`"))
            reply = _handle_incoming(incoming, message["id"], self.send)
            if reply is not None:
                return reply

    def close(self) -> None:
        """Close stdin, give the server 2 s to exit, then stop it and its children."""
        proc = self.proc
        with contextlib.suppress(OSError):
            if proc.stdin:
                proc.stdin.close()
        if proc.poll() is None:
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                _terminate_tree(proc)
        if os.name != "nt":
            # Leftover children in the server's process group (npx, uvx, shells...).
            with contextlib.suppress(OSError, ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
        # A grandchild may still hold the pipes open: never block on them.
        for reader, stream in zip(self._readers, (proc.stdout, proc.stderr), strict=True):
            reader.join(timeout=1)
            if not reader.is_alive() and stream:
                with contextlib.suppress(OSError):
                    stream.close()


def _terminate_tree(proc: subprocess.Popen) -> None:
    """Stop the server and anything it spawned (npx, uvx, shells...)."""
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=10,
                check=False,
            )
        else:
            os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=3)
    except (OSError, subprocess.TimeoutExpired, ProcessLookupError):
        with contextlib.suppress(OSError, ProcessLookupError):
            if os.name != "nt":
                os.killpg(proc.pid, signal.SIGKILL)
            else:
                proc.kill()
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=3)


def _handle_incoming(incoming: dict, wanted_id: Any, send: Callable[[dict], None]) -> dict | None:
    """Return the response for wanted_id, answer server pings, ignore notifications."""
    if "method" in incoming:
        if "id" in incoming:  # a request from the server
            if incoming["method"] == "ping":
                send({"jsonrpc": "2.0", "id": incoming["id"], "result": {}})
            else:
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": incoming["id"],
                        "error": {"code": -32601, "message": "mcp-contract-ci does not handle server requests"},
                    }
                )
        return None
    if incoming.get("id") == wanted_id:
        return incoming
    return None


class HttpTransport:
    """Streamable HTTP: one POST per message; JSON or SSE responses."""

    def __init__(self, server: ServerConfig) -> None:
        self.server = server
        self.timeout = server.timeout
        self.session_id: str | None = None
        self.protocol_version: str | None = None
        self.stderr_tail: deque[str] = deque()

    def _headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": f"mcp-contract-ci/{__version__}",
        }
        headers.update(self.server.headers)
        if self.protocol_version:
            headers["MCP-Protocol-Version"] = self.protocol_version
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        return headers

    def _post(self, message: dict, extra: dict[str, str] | None = None) -> HTTPResponse | _Prepared:
        body = json.dumps(message).encode("utf-8")
        headers = self._headers()
        headers.update(extra or {})
        req = urllib.request.Request(self.server.url or "", data=body, headers=headers, method="POST")
        try:
            return urllib.request.urlopen(req, timeout=self.timeout)  # noqa: S310 - URL comes from the contract file
        except urllib.error.HTTPError as exc:
            raw = exc.read()[:2000]
            try:
                payload = json.loads(raw)
            except ValueError:
                payload = None
            if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
                return _Prepared(payload)
            snippet = _masked(raw.decode("utf-8", "replace")[:200], self.server.secret_values)
            raise McpError(f"HTTP {exc.code} from the server for `{message.get('method')}`: {snippet}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise McpError(f"cannot reach {self.server.url}: {reason}") from exc

    def send(self, message: dict) -> None:
        response = self._post(message)
        if isinstance(response, _Prepared):
            return
        with response:
            response.read()

    def request(self, message: dict, extra: dict[str, str] | None = None) -> dict:
        response = self._post(message, extra)
        if isinstance(response, _Prepared):
            return response.payload
        with response:
            session = response.headers.get("Mcp-Session-Id")
            if session and message.get("method") == "initialize":
                self.session_id = session
            content_type = (response.headers.get("Content-Type") or "").lower()
            if "text/event-stream" in content_type:
                for event in _sse_messages(response):
                    reply = _handle_incoming(event, message["id"], self.send)
                    if reply is not None:
                        return reply
                raise McpError(f"the SSE stream ended without a response to `{message['method']}`")
            raw = response.read()
        try:
            payload = json.loads(raw)
        except ValueError as exc:
            raise McpError(f"the response to `{message['method']}` is not JSON") from exc
        if isinstance(payload, list):  # tolerate a batch
            payload = next((m for m in payload if isinstance(m, dict) and m.get("id") == message["id"]), {})
        if not isinstance(payload, dict) or payload.get("id") != message["id"]:
            raise McpError(f"unexpected response to `{message['method']}`")
        return payload

    def close(self) -> None:
        if not self.session_id:
            return
        req = urllib.request.Request(self.server.url or "", headers=self._headers(), method="DELETE")
        with contextlib.suppress(urllib.error.URLError, OSError):
            urllib.request.urlopen(req, timeout=5).close()  # noqa: S310


class _Prepared:
    def __init__(self, payload: dict) -> None:
        self.payload = payload


def _sse_messages(response: Iterable[bytes]) -> Iterator[dict]:
    data_lines: list[str] = []
    for raw in response:
        line = raw.decode("utf-8", "replace").rstrip("\r\n")
        if line.startswith(":"):
            continue
        if line == "":
            if data_lines:
                try:
                    message = json.loads("\n".join(data_lines))
                except ValueError:
                    message = None
                data_lines = []
                if isinstance(message, dict):
                    yield message
            continue
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip(" "))
    if data_lines:
        try:
            message = json.loads("\n".join(data_lines))
            if isinstance(message, dict):
                yield message
        except ValueError:
            return


class McpSession:
    def __init__(self, server: ServerConfig) -> None:
        self.server = server
        self._next_id = 0
        self.transport: StdioTransport | HttpTransport
        if server.transport == "http":
            self.transport = HttpTransport(server)
        else:
            self.transport = StdioTransport(server)
        self.protocol_version = ""
        self.server_name = ""

    def __enter__(self) -> McpSession:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self.transport.close()

    @property
    def stderr_tail(self) -> list[str]:
        return [_masked(line, self.server.secret_values) for line in self.transport.stderr_tail]

    def _id(self) -> int:
        self._next_id += 1
        return self._next_id

    def call(self, method: str, params: dict | None = None, extra_headers: dict | None = None) -> dict:
        message: dict[str, Any] = {"jsonrpc": "2.0", "id": self._id(), "method": method}
        if params is not None:
            message["params"] = params
        if isinstance(self.transport, HttpTransport):
            reply = self.transport.request(message, extra_headers)
        else:
            reply = self.transport.request(message)
        if "error" in reply and isinstance(reply["error"], dict):
            raise RpcError(method, reply["error"])
        result = reply.get("result")
        if not isinstance(result, dict):
            raise McpError(f"`{method}` returned no result object")
        return result

    def notify(self, method: str, params: dict | None = None) -> None:
        message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        self.transport.send(message)

    def _modern_discover(self) -> list[str] | None:
        """Ask for server/discover the 2026-07-28 way. Returns supported versions, or None."""
        meta = {
            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientInfo": CLIENT_INFO,
            "io.modelcontextprotocol/clientCapabilities": {},
        }
        headers = {"MCP-Protocol-Version": "2026-07-28", "Mcp-Method": "server/discover"}
        try:
            result = self.call("server/discover", {"_meta": meta}, headers)
        except RpcError as exc:
            data = exc.error.get("data") if isinstance(exc.error.get("data"), dict) else {}
            if exc.code in MODERN_ERROR_CODES:
                return [str(v) for v in data.get("supported", [])] or ["2026-07-28"]
            return None
        except McpError:
            return None
        versions = result.get("supportedVersions")
        return [str(v) for v in versions] if isinstance(versions, list) else None

    def _unsupported(self, versions: list[str]) -> UnsupportedProtocolError:
        supported = ", ".join(LEGACY_VERSIONS)
        if not versions or any(v >= "2026-07-28" for v in versions if v[:4].isdigit()):
            listed = ", ".join(versions) if versions else "a newer revision"
            return UnsupportedProtocolError(
                f"server '{self.server.name}' only speaks MCP {listed}. Protocol 2026-07-28 (server/discover, "
                f"no initialize) is not supported yet; mcp-contract-ci supports the initialize handshake "
                f"({supported})."
            )
        return UnsupportedProtocolError(
            f"server '{self.server.name}' negotiated MCP {', '.join(versions)}, which mcp-contract-ci does not "
            f"support (supported: {supported})."
        )

    def initialize(self) -> None:
        params = {"protocolVersion": PROTOCOL_VERSION, "capabilities": {}, "clientInfo": CLIENT_INFO}
        try:
            result = self.call("initialize", params)
        except RpcError as exc:
            data = exc.error.get("data") if isinstance(exc.error.get("data"), dict) else {}
            supported = [str(v) for v in data.get("supported", [])] if isinstance(data.get("supported"), list) else []
            if exc.code in MODERN_ERROR_CODES or (supported and not set(supported) & set(LEGACY_VERSIONS)):
                raise self._unsupported(supported) from exc
            # A legacy server may never answer an unknown method: keep this probe short.
            saved = self.transport.timeout
            self.transport.timeout = min(saved, 5.0)
            try:
                versions = self._modern_discover()
            finally:
                self.transport.timeout = saved
            if versions is not None:
                raise self._unsupported(versions) from exc
            raise
        version = str(result.get("protocolVersion") or "")
        if version not in LEGACY_VERSIONS:
            raise self._unsupported([version])
        self.protocol_version = version
        info = result.get("serverInfo") if isinstance(result.get("serverInfo"), dict) else {}
        self.server_name = str(info.get("name") or "")
        if isinstance(self.transport, HttpTransport):
            self.transport.protocol_version = version
        self.notify("notifications/initialized")

    def list_tools(self) -> tuple[list[dict], int]:
        tools: list[dict] = []
        cursor: str | None = None
        seen_cursors: set[str] = set()
        pages = 0
        while True:
            pages += 1
            if pages > MAX_PAGES:
                raise McpError(f"tools/list did not finish after {MAX_PAGES} pages")
            result = self.call("tools/list", {"cursor": cursor} if cursor else {})
            page = result.get("tools")
            if not isinstance(page, list):
                raise McpError("tools/list returned no `tools` array")
            tools.extend(t for t in page if isinstance(t, dict))
            cursor = result.get("nextCursor")
            if not cursor:
                return tools, pages
            if cursor in seen_cursors:
                raise McpError(f"tools/list returned the same nextCursor twice ({cursor!r})")
            seen_cursors.add(cursor)

    def call_tool(self, name: str, arguments: dict) -> dict:
        return self.call("tools/call", {"name": name, "arguments": arguments})


@dataclass
class ProbeResult:
    tool: str
    ok: bool
    message: str


def run_probes(session: McpSession, server: ServerConfig, tools: list[dict]) -> list[ProbeResult]:
    """Call the tools the contract file lists as read-only. Never anything else."""
    by_name = {t.get("name"): t for t in tools}
    results: list[ProbeResult] = []
    for entry in server.probe:
        name = entry["tool"]
        tool = by_name.get(name)
        if tool is None:
            results.append(ProbeResult(name, False, "not probed: the tool is not in tools/list"))
            continue
        annotations = tool.get("annotations") if isinstance(tool.get("annotations"), dict) else {}
        if annotations.get("readOnlyHint") is False or annotations.get("destructiveHint") is True:
            results.append(ProbeResult(name, False, "not probed: the server marks this tool as not read-only"))
            continue
        try:
            result = session.call_tool(name, entry.get("arguments") or {})
        except McpError as exc:
            results.append(ProbeResult(name, False, f"tools/call failed: {_masked(str(exc), server.secret_values)}"))
            continue
        if result.get("isError"):
            results.append(ProbeResult(name, False, "tools/call returned isError: true"))
        elif isinstance(tool.get("outputSchema"), dict) and "structuredContent" not in result:
            results.append(
                ProbeResult(name, False, "the tool declares an outputSchema but returned no structuredContent")
            )
        else:
            results.append(ProbeResult(name, True, "ok"))
    return results


def fetch_contract(server: ServerConfig, verbose: bool = False, probe: bool = False) -> ServerContract:
    session = McpSession(server)
    try:
        session.initialize()
        tools, pages = session.list_tools()
        contract = ServerContract(session.protocol_version, session.server_name, tools, pages)
        if probe and server.probe:
            contract.probes = run_probes(session, server, tools)
        return contract
    except McpError as exc:
        if verbose and session.stderr_tail:
            sys.stderr.write("--- server stderr (last lines) ---\n" + "\n".join(session.stderr_tail) + "\n")
        raise exc
    finally:
        session.close()
