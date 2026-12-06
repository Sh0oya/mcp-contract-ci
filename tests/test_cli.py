from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from conftest import FAKE_SERVER
from http_server import FakeHttpServer

from mcp_contract_ci.cli import main

FAKE_TOKEN = "fake-token-" + "0" * 16  # obviously not a real credential


def run(capsys, *argv: str) -> tuple[int, str, str]:
    code = main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


def test_snapshot_write_then_check_passes(contract, capsys, tmp_path):
    contract("--page-size", "2")
    code, out, _ = run(capsys, "snapshot", "--write")
    assert code == 0
    assert "wrote mcp-contract/fake.json: 4 tools in 2 pages (MCP 2025-06-18)" in out
    data = json.loads((tmp_path / "mcp-contract" / "fake.json").read_text(encoding="utf-8"))
    assert sorted(data["tools"]) == ["create_ticket", "get_weather", "list_projects", "search_docs"]

    code, out, _ = run(capsys, "check")
    assert code == 0
    assert "Result: PASS (contract unchanged)" in out


def test_snapshot_is_canonical(contract, capsys, tmp_path, monkeypatch):
    contract()
    run(capsys, "snapshot", "--write")
    first = (tmp_path / "mcp-contract" / "fake.json").read_bytes()
    monkeypatch.setenv("FAKE_MCP_VARIANT", "shuffled")
    run(capsys, "snapshot", "--write")
    assert (tmp_path / "mcp-contract" / "fake.json").read_bytes() == first
    assert b"\r\n" not in first


def test_snapshot_without_write_is_a_dry_run(contract, capsys, tmp_path):
    contract()
    code, out, err = run(capsys, "snapshot")
    assert code == 0
    assert json.loads(out)["server"] == "fake"
    assert "dry run" in err
    assert not (tmp_path / "mcp-contract").exists()


def test_snapshot_write_is_refused_in_ci(contract, capsys, tmp_path, monkeypatch):
    contract()
    monkeypatch.setenv("CI", "true")
    code, _, err = run(capsys, "snapshot", "--write")
    assert code == 2
    assert "refusing to rewrite snapshots in CI" in err
    assert not (tmp_path / "mcp-contract").exists()
    assert run(capsys, "snapshot", "--write", "--force")[0] == 0


def test_missing_snapshot_is_a_clear_error(contract, capsys):
    contract()
    code, out, _ = run(capsys, "check")
    assert code == 2
    assert "does not exist yet" in out
    assert "snapshot --write" in out


def test_description_change_warns_but_passes(contract, capsys, monkeypatch):
    contract()
    run(capsys, "snapshot", "--write")
    monkeypatch.setenv("FAKE_MCP_VARIANT", "description")
    code, out, _ = run(capsys, "check")
    assert code == 0
    assert "WARNING" in out and "search_docs" in out
    assert "Result: PASS (1 warning(s)" in out
    assert run(capsys, "check", "--strict")[0] == 1


def test_added_required_field_fails(contract, capsys, monkeypatch):
    contract()
    run(capsys, "snapshot", "--write")
    monkeypatch.setenv("FAKE_MCP_VARIANT", "required")
    code, out, _ = run(capsys, "check")
    assert code == 1
    assert "BREAKING" in out
    assert "new required property `country`" in out
    assert "Result: FAIL (1 breaking" in out
    assert "snapshot --write" in out


@pytest.mark.parametrize("variant", ["removed", "added", "renamed", "type", "output"])
def test_breaking_variants_fail(contract, capsys, monkeypatch, variant):
    contract()
    run(capsys, "snapshot", "--write")
    monkeypatch.setenv("FAKE_MCP_VARIANT", variant)
    assert run(capsys, "check")[0] == 1


def test_new_tool_can_be_a_warning(contract, capsys, monkeypatch):
    contract(on_new_tool="warn")
    run(capsys, "snapshot", "--write")
    monkeypatch.setenv("FAKE_MCP_VARIANT", "added")
    code, out, _ = run(capsys, "check")
    assert code == 0
    assert "delete_project" in out


def test_json_format(contract, capsys, monkeypatch):
    contract()
    run(capsys, "snapshot", "--write")
    monkeypatch.setenv("FAKE_MCP_VARIANT", "required")
    code, out, _ = run(capsys, "check", "--format", "json")
    payload = json.loads(out)
    assert code == 1
    assert payload["status"] == "fail"
    [server] = payload["servers"]
    assert server["summary"]["breaking"] == 1
    assert server["changes"][0]["tool"] == "get_weather"


def test_github_format_annotations_and_summary(contract, capsys, monkeypatch, tmp_path):
    contract()
    run(capsys, "snapshot", "--write")
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("FAKE_MCP_VARIANT", "required")
    code, out, _ = run(capsys, "check", "--format", "github")
    assert code == 1
    assert "::error title=MCP contract (fake)::get_weather: inputSchema.properties.country" in out
    text = summary.read_text(encoding="utf-8")
    assert "## MCP contract check" in text and "| breaking | `get_weather` |" in text


def test_diff_command_always_exits_zero(contract, capsys, monkeypatch):
    contract()
    run(capsys, "snapshot", "--write")
    monkeypatch.setenv("FAKE_MCP_VARIANT", "removed")
    code, out, _ = run(capsys, "diff")
    assert code == 0
    assert "create_ticket" in out and "tool removed" in out


def test_diff_two_files(contract, capsys, monkeypatch, tmp_path):
    contract()
    run(capsys, "snapshot", "--write")
    old = tmp_path / "old.json"
    old.write_bytes((tmp_path / "mcp-contract" / "fake.json").read_bytes())
    monkeypatch.setenv("FAKE_MCP_VARIANT", "required")
    run(capsys, "snapshot", "--write")
    code, out, _ = run(capsys, "diff", str(old), "mcp-contract/fake.json")
    assert code == 0
    assert "new required property `country`" in out
    assert run(capsys, "diff", str(old))[0] == 2


def test_missing_environment_variable_is_explicit(contract, capsys):
    contract(env={"FAKE_MCP_TOKEN": "${FAKE_MCP_TOKEN}"})
    code, out, err = run(capsys, "check")
    assert code == 2
    assert "environment variable FAKE_MCP_TOKEN is not set (needed by server 'fake' env.FAKE_MCP_TOKEN)" in err
    assert "Traceback" not in err + out


def test_environment_variable_reaches_the_server(contract, capsys, monkeypatch):
    contract("--require-env", "FAKE_MCP_TOKEN", env={"FAKE_MCP_TOKEN": "${FAKE_MCP_TOKEN}"})
    monkeypatch.setenv("FAKE_MCP_TOKEN", FAKE_TOKEN)
    assert run(capsys, "snapshot", "--write")[0] == 0


def test_secrets_are_masked_in_verbose_output(contract, capsys, monkeypatch):
    contract("--leak-env", "FAKE_MCP_TOKEN", env={"FAKE_MCP_TOKEN": "${FAKE_MCP_TOKEN}"})
    monkeypatch.setenv("FAKE_MCP_TOKEN", FAKE_TOKEN)
    (Path("mcp-contract")).mkdir()
    Path("mcp-contract/fake.json").write_text('{"tools": {}}', encoding="utf-8")
    code, out, err = run(capsys, "check", "--verbose")
    assert code == 2
    assert "debug: FAKE_MCP_TOKEN=***" in err
    assert FAKE_TOKEN not in out + err


def test_literal_secret_in_contract_file_is_flagged(contract, capsys):
    contract(env={"API_TOKEN": "fake-literal-value"})
    code, out, _ = run(capsys, "check")
    assert code == 2  # no snapshot yet, but the warning is shown first
    assert "env.API_TOKEN looks like a secret written in clear" in out
    assert "fake-literal-value" not in out


def test_modern_only_server_is_a_runtime_error(contract, capsys):
    contract("--modern-only")
    code, _, err = run(capsys, "snapshot", "--write")
    assert code == 2
    assert "Protocol 2026-07-28 (server/discover, no initialize) is not supported yet" in err


def test_timeout_is_a_runtime_error(contract, capsys):
    contract("--hang", timeout=1)
    code, _, err = run(capsys, "snapshot")
    assert code == 2
    assert "timed out after 1s" in err


def test_missing_config_file(capsys, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    code, _, err = run(capsys, "check")
    assert code == 2
    assert "mcp-contract.yml not found" in err


def test_only_the_selected_server_is_expanded(contract, capsys):
    other = {
        "name": "other",
        "command": "unused",
        "env": {"NEEDS": "${UNSET_VARIABLE_FOR_THIS_TEST}"},
    }
    fake = {
        "name": "fake",
        "command": Path(sys.executable).as_posix(),
        "args": [FAKE_SERVER.as_posix()],
        "snapshot": "mcp-contract/fake.json",
    }
    contract(servers=[fake, other])
    assert run(capsys, "snapshot", "--write", "--server", "fake")[0] == 0
    assert run(capsys, "check", "--server", "fake")[0] == 0
    code, _, err = run(capsys, "check")
    assert code == 2 and "UNSET_VARIABLE_FOR_THIS_TEST" in err


def test_probe_flag_in_check(contract, capsys):
    contract(probe=[{"tool": "get_weather", "arguments": {"city": "Paris"}}, "list_projects", "create_ticket"])
    run(capsys, "snapshot", "--write")
    code, out, _ = run(capsys, "check")
    assert code == 0 and "probe" not in out
    code, out, _ = run(capsys, "check", "--probe")
    assert code == 1
    assert "probe ok  get_weather" in out
    assert "create_ticket: not probed: the server marks this tool as not read-only" in out


def test_http_server_end_to_end(contract, capsys, monkeypatch):
    with FakeHttpServer(sse=True, token=FAKE_TOKEN) as server:
        contract(
            servers=[
                {
                    "name": "remote",
                    "transport": "http",
                    "url": server.url,
                    "headers": {"Authorization": "Bearer ${FAKE_MCP_TOKEN}"},
                }
            ]
        )
        monkeypatch.setenv("FAKE_MCP_TOKEN", FAKE_TOKEN)
        code, out, _ = run(capsys, "snapshot", "--write")
        assert code == 0 and "mcp-contract/remote.json" in out
        code, out, _ = run(capsys, "check")
        assert code == 0
        assert "(http, MCP 2025-06-18, 4 tools)" in out


def test_version(capsys):
    with pytest.raises(SystemExit) as info:
        main(["--version"])
    assert info.value.code == 0
    assert "mcp-contract-ci 0.1.0" in capsys.readouterr().out
