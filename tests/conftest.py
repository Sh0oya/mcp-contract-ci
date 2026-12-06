from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
FAKE_DIR = ROOT / "tests" / "fake_server"
FAKE_SERVER = FAKE_DIR / "server.py"
sys.path.insert(0, str(FAKE_DIR))

from tools import tools_for  # noqa: E402

from mcp_contract_ci.client import ServerContract  # noqa: E402
from mcp_contract_ci.config import ServerConfig  # noqa: E402
from mcp_contract_ci.snapshot import build  # noqa: E402


def stdio_config(tmp_path: Path, *flags: str, timeout: float = 10, name: str = "fake", **extra) -> ServerConfig:
    return ServerConfig(
        name=name,
        transport="stdio",
        snapshot=tmp_path / f"{name}.json",
        command=sys.executable,
        args=[str(FAKE_SERVER), *flags],
        cwd=tmp_path,
        timeout=timeout,
        **extra,
    )


def snapshot_of(variant: str = "base") -> dict:
    return build("fake", ServerContract("2025-06-18", "fake-mcp", tools_for(variant)))


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("CI", "GITHUB_STEP_SUMMARY", "FAKE_MCP_VARIANT", "FAKE_MCP_TOKEN"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def contract(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Write an mcp-contract.yml in tmp_path (cwd) pointing at the fake stdio server."""
    monkeypatch.chdir(tmp_path)

    def write(*flags: str, servers: list[dict] | None = None, defaults: dict | None = None, **server) -> Path:
        entry = {
            "name": "fake",
            "transport": "stdio",
            "command": Path(sys.executable).as_posix(),
            "args": [FAKE_SERVER.as_posix(), *flags],
            "snapshot": "mcp-contract/fake.json",
            "timeout": 10,
        }
        entry.update(server)
        data: dict = {"servers": servers if servers is not None else [entry]}
        if defaults:
            data["defaults"] = defaults
        path = tmp_path / "mcp-contract.yml"
        path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
        return path

    return write
