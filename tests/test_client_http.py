from __future__ import annotations

import socket

import pytest
from http_server import FakeHttpServer

from mcp_contract_ci.client import McpError, fetch_contract
from mcp_contract_ci.config import ServerConfig

FAKE_TOKEN = "fake-token-" + "0" * 16  # obviously not a real credential


def http_config(tmp_path, url: str, **extra) -> ServerConfig:
    return ServerConfig(name="http", transport="http", snapshot=tmp_path / "http.json", url=url, timeout=10, **extra)


@pytest.mark.parametrize("sse", [False, True], ids=["json", "sse"])
def test_handshake_and_tools_list(tmp_path, sse):
    with FakeHttpServer(sse=sse) as server:
        contract = fetch_contract(http_config(tmp_path, server.url))
        assert contract.protocol_version == "2025-06-18"
        assert contract.server_name == "fake-http-mcp"
        assert len(contract.tools) == 4

        methods = [r["message"].get("method") for r in server.requests]
        assert methods == ["initialize", "notifications/initialized", "tools/list"]
        first, *later = server.requests
        assert first["headers"]["accept"] == "application/json, text/event-stream"
        for request in later:
            assert request["headers"]["mcp-protocol-version"] == "2025-06-18"
            assert request["headers"]["mcp-session-id"] == server.session_id
        assert server.deleted, "the session should be closed with DELETE"


@pytest.mark.parametrize("sse", [False, True], ids=["json", "sse"])
def test_pagination(tmp_path, sse):
    with FakeHttpServer(sse=sse, page_size=3) as server:
        contract = fetch_contract(http_config(tmp_path, server.url))
    assert contract.pages == 2
    assert len(contract.tools) == 4


def test_auth_header_comes_from_config(tmp_path):
    with FakeHttpServer(token=FAKE_TOKEN) as server:
        config = http_config(tmp_path, server.url, headers={"Authorization": f"Bearer {FAKE_TOKEN}"})
        assert len(fetch_contract(config).tools) == 4


def test_rejected_auth_is_an_error_without_the_token(tmp_path):
    with FakeHttpServer(token="expected-" + "1" * 16) as server:
        config = http_config(
            tmp_path,
            server.url,
            headers={"Authorization": f"Bearer {FAKE_TOKEN}"},
            secret_values=[FAKE_TOKEN],
        )
        with pytest.raises(McpError) as info:
            fetch_contract(config)
    assert "HTTP 401" in str(info.value)
    assert FAKE_TOKEN not in str(info.value)


def test_unreachable_server(tmp_path):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with pytest.raises(McpError, match="cannot reach"):
        fetch_contract(http_config(tmp_path, f"http://127.0.0.1:{port}/mcp"))
