"""Canonical snapshot of a server's tool contract (deterministic JSON)."""

from __future__ import annotations

import json
from pathlib import Path

from .client import ServerContract

FORMAT = 1
TOOL_FIELDS = ("name", "title", "description", "inputSchema", "outputSchema", "annotations")


class SnapshotError(Exception):
    pass


def build(server_name: str, contract: ServerContract) -> dict:
    tools: dict[str, dict] = {}
    duplicates: list[str] = []
    for tool in contract.tools:
        name = str(tool.get("name") or "")
        if not name:
            continue
        if name in tools:
            duplicates.append(name)
        tools[name] = {key: tool[key] for key in TOOL_FIELDS if key in tool}
    if duplicates:
        raise SnapshotError(f"tools/list returned duplicate tool names: {', '.join(sorted(set(duplicates)))}")
    return {
        "format": FORMAT,
        "server": server_name,
        "protocolVersion": contract.protocol_version,
        "tools": tools,
    }


def dumps(snapshot: dict) -> str:
    return json.dumps(snapshot, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def write(path: Path, snapshot: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dumps(snapshot), encoding="utf-8", newline="\n")


def read(path: Path) -> dict:
    if not path.is_file():
        raise SnapshotError(
            f"snapshot {path} does not exist yet. Run `mcp-contract-ci snapshot --write` locally, "
            "review it, and commit it."
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise SnapshotError(f"snapshot {path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("tools"), dict):
        raise SnapshotError(f"snapshot {path} has no `tools` object; regenerate it with `snapshot --write`")
    return data
