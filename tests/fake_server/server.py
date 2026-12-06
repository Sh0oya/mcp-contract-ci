"""A fake MCP server over stdio (MCP 2025-06-18), standard library only.

Used by the tests and by the repository's own contract check. Flags let the
tests simulate pagination, stderr logging, hangs, protocol mismatches and
contract changes.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tools import tools_for  # noqa: E402

SUPPORTED = ["2025-06-18", "2025-03-26", "2024-11-05"]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--variant", default=os.environ.get("FAKE_MCP_VARIANT", "base"))
    parser.add_argument("--page-size", type=int, default=0)
    parser.add_argument("--stderr-noise", action="store_true")
    parser.add_argument("--hang", action="store_true", help="never answer anything")
    parser.add_argument("--hang-after-init", action="store_true")
    parser.add_argument("--modern-only", action="store_true", help="behave like a 2026-07-28-only server")
    parser.add_argument(
        "--modern-quiet",
        action="store_true",
        help="2026-07-28-only server that answers initialize with 'method not found' (no version hint)",
    )
    parser.add_argument("--stdout-noise", action="store_true", help="print a non-JSON banner on stdout first")
    parser.add_argument("--protocol", default="", help="force the protocolVersion returned by initialize")
    parser.add_argument("--require-env", default="", help="exit 1 if this environment variable is missing")
    parser.add_argument("--spawn-child", action="store_true", help="start a long-running child process")
    parser.add_argument("--exit-immediately", action="store_true")
    parser.add_argument("--leak-env", default="", help="print this variable on stderr, then exit 1 (a leaky server)")
    opts = parser.parse_args()

    if opts.require_env and not os.environ.get(opts.require_env):
        sys.stderr.write(f"fatal: {opts.require_env} is not set\n")
        return 1
    if opts.exit_immediately:
        return 3
    if opts.leak_env:
        sys.stderr.write(f"debug: {opts.leak_env}={os.environ.get(opts.leak_env, '')}\n")
        sys.stderr.flush()
        return 1
    if opts.spawn_child:
        # Like npx or uvx: a child that inherits stdout/stderr and outlives a naive kill.
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], stdin=subprocess.DEVNULL)
        sys.stderr.write(f"child pid {child.pid}\n")
        sys.stderr.flush()

    tools = tools_for(opts.variant)
    out = sys.stdout
    if opts.stdout_noise:
        out.write("fake-mcp starting (this banner is not JSON-RPC)\n")
        out.flush()

    def send(message: dict) -> None:
        out.write(json.dumps(message) + "\n")
        out.flush()

    def log(text: str) -> None:
        if opts.stderr_noise:
            sys.stderr.write(f"[fake-mcp] {text}\n")
            sys.stderr.flush()

    initialized = False
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        message = json.loads(raw)
        method = message.get("method")
        msg_id = message.get("id")
        log(f"received {method}")
        if opts.hang or (opts.hang_after_init and initialized):
            time.sleep(3600)
        if msg_id is None:
            if method == "notifications/initialized":
                initialized = True
            continue

        if method == "initialize" and opts.modern_quiet:
            send({"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": "Method not found: initialize"}})
        elif method == "initialize":
            requested = message["params"]["protocolVersion"]
            if opts.modern_only:
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "error": {
                            "code": -32022,
                            "message": "Unsupported protocol version",
                            "data": {"supported": ["2026-07-28"], "requested": requested},
                        },
                    }
                )
                continue
            version = opts.protocol or (requested if requested in SUPPORTED else SUPPORTED[0])
            send(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "protocolVersion": version,
                        "capabilities": {"tools": {"listChanged": False}},
                        "serverInfo": {"name": "fake-mcp", "version": "1.0.0"},
                    },
                }
            )
        elif method == "server/discover" and (opts.modern_only or opts.modern_quiet):
            send(
                {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {"resultType": "complete", "supportedVersions": ["2026-07-28"], "capabilities": {}},
                }
            )
        elif method == "ping":
            send({"jsonrpc": "2.0", "id": msg_id, "result": {}})
        elif method == "tools/list":
            cursor = (message.get("params") or {}).get("cursor")
            start = int(cursor) if cursor else 0
            size = opts.page_size or len(tools)
            page = tools[start : start + size]
            result: dict = {"tools": page}
            if start + size < len(tools):
                result["nextCursor"] = str(start + size)
            send({"jsonrpc": "2.0", "id": msg_id, "result": result})
        elif method == "tools/call":
            name = message["params"]["name"]
            if name == "list_projects":
                send({"jsonrpc": "2.0", "id": msg_id, "result": {"content": [{"type": "text", "text": "alpha, beta"}]}})
            elif name == "get_weather":
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "result": {
                            "content": [{"type": "text", "text": "21.5 C, sunny"}],
                            "structuredContent": {"temperature": 21.5, "conditions": "sunny"},
                        },
                    }
                )
            else:
                send(
                    {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "result": {"content": [{"type": "text", "text": "not allowed in tests"}], "isError": True},
                    }
                )
        else:
            send({"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": f"Method not found: {method}"}})
    return 0


if __name__ == "__main__":
    sys.exit(main())
