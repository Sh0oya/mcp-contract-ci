from __future__ import annotations

import pytest

from mcp_contract_ci.config import ConfigError, expand, load_config


def write(tmp_path, text: str):
    path = tmp_path / "mcp-contract.yml"
    path.write_text(text, encoding="utf-8")
    return path


def test_expand_with_default_and_value(monkeypatch):
    monkeypatch.setenv("SET_ONE", "value")
    monkeypatch.delenv("UNSET_ONE", raising=False)
    assert expand("a ${SET_ONE} b", "x") == "a value b"
    assert expand("${UNSET_ONE:-fallback}", "x") == "fallback"
    assert expand("${UNSET_ONE:-}", "x") == ""


def test_missing_variable_names_the_variable_not_a_value(monkeypatch):
    monkeypatch.delenv("UNSET_ONE", raising=False)
    with pytest.raises(ConfigError, match=r"environment variable UNSET_ONE is not set \(needed by here\)"):
        expand("${UNSET_ONE}", "here")


def test_expanded_secrets_are_collected(monkeypatch):
    monkeypatch.setenv("SOME_TOKEN", "fake-secret-value")
    secrets: list[str] = []
    expand("Bearer ${SOME_TOKEN}", "x", secrets)
    assert secrets == ["fake-secret-value"]


def test_defaults_paths_and_probe(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_KEY", "fake-key-value")
    path = write(
        tmp_path,
        """
defaults:
  timeout: 12
  on_new_tool: warn
servers:
  - name: local
    command: python
    args: ["-m", "server"]
    env:
      FAKE_KEY: ${FAKE_KEY}
    probe:
      - list_things
      - tool: get_thing
        arguments: {id: "1"}
  - name: remote
    transport: http
    url: https://example.invalid/mcp
    on_new_tool: fail
    on_metadata_change: ignore
""",
    )
    local, remote = load_config(path)
    assert local.timeout == 12 and local.on_new_tool == "warn"
    assert local.snapshot == (tmp_path / "mcp-contract" / "local.json").resolve()
    assert local.cwd == tmp_path.resolve()
    assert local.probe == [{"tool": "list_things", "arguments": {}}, {"tool": "get_thing", "arguments": {"id": "1"}}]
    assert local.secret_values == ["fake-key-value"]
    assert remote.transport == "http" and remote.on_new_tool == "fail" and remote.on_metadata_change == "ignore"


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("servers: []", "non-empty `servers:` list"),
        ("servers:\n  - name: a\n    command: x\n  - name: a\n    command: y", "duplicate server names"),
        ("servers:\n  - name: a\n    transport: http", "http transport needs a url"),
        ("servers:\n  - name: a", "stdio transport needs a command"),
        ("servers:\n  - name: a\n    transport: ws\n    command: x", "transport must be one of stdio, http"),
        ("servers:\n  - name: a\n    command: x\n    args: nope", "args must be a list"),
        ("servers:\n  - name: a\n    command: x\n    probe: [{arguments: {}}]", "each probe entry"),
        ("servers: [unclosed", "not valid YAML"),
    ],
)
def test_invalid_files(tmp_path, text, message):
    with pytest.raises(ConfigError, match=message):
        load_config(write(tmp_path, text))


def test_literal_secret_is_flagged_without_its_value(tmp_path):
    path = write(
        tmp_path,
        "servers:\n  - name: a\n    transport: http\n    url: https://example.invalid\n"
        "    headers:\n      Authorization: Bearer fake-literal\n",
    )
    [server] = load_config(path)
    assert len(server.warnings) == 1
    assert "headers.Authorization" in server.warnings[0]
    assert "fake-literal" not in server.warnings[0]
