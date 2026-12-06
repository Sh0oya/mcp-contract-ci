from __future__ import annotations

import os
import re
import subprocess
import time

import pytest
from conftest import stdio_config

from mcp_contract_ci.client import McpError, McpSession, UnsupportedProtocolError, fetch_contract


def test_handshake_and_tools_list(tmp_path):
    contract = fetch_contract(stdio_config(tmp_path))
    assert contract.protocol_version == "2025-06-18"
    assert contract.server_name == "fake-mcp"
    assert [t["name"] for t in contract.tools] == ["get_weather", "search_docs", "create_ticket", "list_projects"]
    assert contract.pages == 1
    assert contract.probes == []


@pytest.mark.parametrize(("page_size", "pages"), [(1, 4), (3, 2), (4, 1)])
def test_pagination_follows_next_cursor(tmp_path, page_size, pages):
    contract = fetch_contract(stdio_config(tmp_path, "--page-size", str(page_size)))
    assert contract.pages == pages
    assert len(contract.tools) == 4


def test_stderr_logs_are_allowed_and_kept_out_of_the_protocol(tmp_path):
    server = stdio_config(tmp_path, "--stderr-noise")
    with McpSession(server) as session:
        session.initialize()
        tools, _ = session.list_tools()
        time.sleep(0.2)
        assert len(tools) == 4
        assert any("[fake-mcp] received initialize" in line for line in session.stderr_tail)


def test_non_json_banner_on_stdout_is_ignored(tmp_path):
    contract = fetch_contract(stdio_config(tmp_path, "--stdout-noise"))
    assert len(contract.tools) == 4


def test_timeout_is_reported_and_the_process_is_stopped(tmp_path):
    server = stdio_config(tmp_path, "--hang", timeout=1)
    session = McpSession(server)
    started = time.monotonic()
    with pytest.raises(McpError, match=r"timed out after 1s waiting for `initialize`"):
        session.initialize()
    session.close()
    assert session.transport.proc.poll() is not None
    assert time.monotonic() - started < 15


def _alive(pid: int) -> bool:
    if os.name == "nt":
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True, check=False
        ).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def test_no_orphan_child_after_timeout(tmp_path):
    server = stdio_config(tmp_path, "--spawn-child", "--hang", timeout=1)
    session = McpSession(server)
    child_pid = None
    try:
        deadline = time.monotonic() + 10
        while child_pid is None and time.monotonic() < deadline:
            for line in session.stderr_tail:
                match = re.search(r"child pid (\d+)", line)
                if match:
                    child_pid = int(match.group(1))
            time.sleep(0.05)
        assert child_pid is not None, "the fake server did not report its child"
        assert _alive(child_pid)
        with pytest.raises(McpError, match="timed out"):
            session.initialize()
    finally:
        session.close()
    deadline = time.monotonic() + 5
    while _alive(child_pid) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not _alive(child_pid), "the server's child process outlived the check"


def test_server_that_exits_reports_its_exit_code(tmp_path):
    with pytest.raises(McpError, match="exit code 3"):
        fetch_contract(stdio_config(tmp_path, "--exit-immediately"))


def test_missing_command_is_a_clear_error(tmp_path):
    server = stdio_config(tmp_path)
    server.command = "definitely-not-an-mcp-server-xyz"
    server.args = []
    with pytest.raises(McpError, match="cannot start `definitely-not-an-mcp-server-xyz`"):
        fetch_contract(server)


def test_modern_only_server_fails_clearly(tmp_path):
    with pytest.raises(UnsupportedProtocolError) as info:
        fetch_contract(stdio_config(tmp_path, "--modern-only"))
    message = str(info.value)
    assert "2026-07-28" in message
    assert "not supported yet" in message


def test_modern_server_without_version_hint_is_detected_with_server_discover(tmp_path):
    with pytest.raises(UnsupportedProtocolError, match="2026-07-28.*not supported yet"):
        fetch_contract(stdio_config(tmp_path, "--modern-quiet"))


def test_unknown_negotiated_version_is_rejected(tmp_path):
    with pytest.raises(UnsupportedProtocolError, match="negotiated MCP 1999-01-01"):
        fetch_contract(stdio_config(tmp_path, "--protocol", "1999-01-01"))


def test_older_initialize_revision_is_accepted(tmp_path):
    contract = fetch_contract(stdio_config(tmp_path, "--protocol", "2025-03-26"))
    assert contract.protocol_version == "2025-03-26"


def test_probes_call_only_read_only_tools(tmp_path):
    server = stdio_config(
        tmp_path,
        probe=[
            {"tool": "get_weather", "arguments": {"city": "Paris"}},
            {"tool": "list_projects", "arguments": {}},
            {"tool": "create_ticket", "arguments": {"title": "x"}},
            {"tool": "nope", "arguments": {}},
        ],
    )
    results = {p.tool: p for p in fetch_contract(server, probe=True).probes}
    assert results["get_weather"].ok
    assert results["list_projects"].ok
    assert not results["create_ticket"].ok and "not read-only" in results["create_ticket"].message
    assert not results["nope"].ok and "not in tools/list" in results["nope"].message


def test_probes_are_off_by_default(tmp_path):
    server = stdio_config(tmp_path, probe=[{"tool": "list_projects", "arguments": {}}])
    assert fetch_contract(server).probes == []


def test_probe_error_result_fails(tmp_path):
    server = stdio_config(tmp_path, probe=[{"tool": "search_docs", "arguments": {"query": "x"}}])
    [result] = fetch_contract(server, probe=True).probes
    assert not result.ok and "isError" in result.message
