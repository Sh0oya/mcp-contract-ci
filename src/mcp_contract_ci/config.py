"""mcp-contract.yml: which servers to check and where their snapshots live."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

DEFAULT_CONFIG = "mcp-contract.yml"
_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")
_SECRET_KEY = re.compile(r"(?i)(authorization|token|secret|password|api[-_]?key|cookie)")


class ConfigError(Exception):
    """The contract file is missing, malformed, or needs an unset variable."""


@dataclass
class ServerConfig:
    name: str
    transport: str
    snapshot: Path
    command: str | None = None
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    cwd: Path | None = None
    url: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    timeout: float = 30.0
    on_new_tool: str = "fail"  # fail | warn
    on_metadata_change: str = "warn"  # warn | fail | ignore
    probe: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    secret_values: list[str] = field(default_factory=list)  # expanded values to mask in output


def expand(value: str, where: str, secrets: list[str] | None = None) -> str:
    """Expand ${VAR} and ${VAR:-default}. A missing variable is an explicit error."""

    def repl(match: re.Match[str]) -> str:
        name, default = match.group(1), match.group(2)
        if name in os.environ:
            result = os.environ[name]
        elif default is not None:
            result = default
        else:
            raise ConfigError(
                f"environment variable {name} is not set (needed by {where}). "
                f"Export it, or give a default with ${{{name}:-...}}."
            )
        if secrets is not None and result:
            secrets.append(result)
        return result

    return _VAR.sub(repl, value)


def _str_map(raw: object, where: str) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ConfigError(f"{where} must be a mapping")
    return {str(k): "" if v is None else str(v) for k, v in raw.items()}


def _choice(raw: object, allowed: tuple[str, ...], default: str, where: str) -> str:
    if raw is None:
        return default
    value = str(raw).lower()
    if value not in allowed:
        raise ConfigError(f"{where} must be one of {', '.join(allowed)} (got {raw!r})")
    return value


def _clear_secrets(where: str, env: dict[str, str], headers: dict[str, str]) -> list[str]:
    """Warnings for env or header values that look like secrets written in the contract file."""
    return [
        f"{where}: {label}.{key} looks like a secret written in clear in the contract file; "
        f"use ${{{key.upper().replace('-', '_')}}} and pass it through the environment"
        for label, mapping in (("env", env), ("headers", headers))
        for key, value in mapping.items()
        if _SECRET_KEY.search(key) and value and not _VAR.search(value)
    ]


def _configure_stdio(server: ServerConfig, raw: dict, base: Path, env: dict[str, str], secrets: list[str]) -> None:
    where = f"server '{server.name}'"
    command = raw.get("command")
    if not command:
        raise ConfigError(f"{where}: stdio transport needs a command")
    server.command = expand(str(command), f"{where} command")
    args = raw.get("args") or []
    if not isinstance(args, list):
        raise ConfigError(f"{where}: args must be a list")
    server.args = [expand(str(a), f"{where} args") for a in args]
    server.env = {k: expand(v, f"{where} env.{k}", secrets) for k, v in env.items()}
    cwd = raw.get("cwd")
    server.cwd = (base / expand(str(cwd), f"{where} cwd")).resolve() if cwd else base


def _configure_http(server: ServerConfig, raw: dict, headers: dict[str, str], secrets: list[str]) -> None:
    where = f"server '{server.name}'"
    url = raw.get("url")
    if not url:
        raise ConfigError(f"{where}: http transport needs a url")
    server.url = expand(str(url), f"{where} url")
    server.headers = {k: expand(v, f"{where} headers.{k}", secrets) for k, v in headers.items()}


def _probes(raw: object, where: str) -> list[dict]:
    if not isinstance(raw, list):
        raise ConfigError(f"{where}: probe must be a list of read-only tool names")
    probes: list[dict] = []
    for entry in raw:
        if isinstance(entry, str):
            probes.append({"tool": entry, "arguments": {}})
        elif isinstance(entry, dict) and entry.get("tool"):
            probes.append({"tool": str(entry["tool"]), "arguments": entry.get("arguments") or {}})
        else:
            raise ConfigError(f"{where}: each probe entry is a tool name or {{tool, arguments}}")
    return probes


def _parse_server(raw: object, index: int, base: Path, defaults: dict) -> ServerConfig:
    if not isinstance(raw, dict):
        raise ConfigError(f"servers[{index}] must be a mapping")
    name = str(raw.get("name") or "").strip()
    if not name:
        raise ConfigError(f"servers[{index}] needs a name")
    where = f"server '{name}'"
    transport = _choice(raw.get("transport", "stdio"), ("stdio", "http"), "stdio", f"{where} transport")
    snapshot = raw.get("snapshot") or f"mcp-contract/{name}.json"
    env = _str_map(raw.get("env"), f"{where} env")
    headers = _str_map(raw.get("headers"), f"{where} headers")
    server = ServerConfig(
        name=name,
        transport=transport,
        snapshot=(base / str(snapshot)).resolve(),
        timeout=float(raw.get("timeout", defaults.get("timeout", 30))),
        on_new_tool=_choice(
            raw.get("on_new_tool", defaults.get("on_new_tool")), ("fail", "warn"), "fail", f"{where} on_new_tool"
        ),
        on_metadata_change=_choice(
            raw.get("on_metadata_change", defaults.get("on_metadata_change")),
            ("warn", "fail", "ignore"),
            "warn",
            f"{where} on_metadata_change",
        ),
        warnings=_clear_secrets(where, env, headers),
    )
    secrets: list[str] = []
    if transport == "stdio":
        _configure_stdio(server, raw, base, env, secrets)
    else:
        _configure_http(server, raw, headers, secrets)
    server.probe = _probes(raw.get("probe") or [], where)
    server.secret_values = [s for s in secrets if len(s) >= 4]
    return server


def load_config(path: str | os.PathLike[str] = DEFAULT_CONFIG, only: str | None = None) -> list[ServerConfig]:
    """Parse the contract file. With ``only``, other servers are not expanded at all."""
    file = Path(path)
    if not file.is_file():
        raise ConfigError(f"{file} not found. Create it (see examples/mcp-contract.yml) or pass --config.")
    try:
        data = yaml.safe_load(file.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"{file} is not valid YAML: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("servers"), list) or not data["servers"]:
        raise ConfigError(f"{file} must contain a non-empty `servers:` list")
    raw_servers = data["servers"]
    names = [str(r.get("name") or "") for r in raw_servers if isinstance(r, dict)]
    duplicates = sorted({n for n in names if n and names.count(n) > 1})
    if duplicates:
        raise ConfigError(f"duplicate server names in {file}: {', '.join(duplicates)}")
    if only:
        if only not in names:
            raise ConfigError(f"no server named '{only}' (available: {', '.join(names)})")
        raw_servers = [r for r in raw_servers if isinstance(r, dict) and str(r.get("name")) == only]
    defaults = data.get("defaults") if isinstance(data.get("defaults"), dict) else {}
    base = file.resolve().parent
    return [_parse_server(raw, i, base, defaults) for i, raw in enumerate(raw_servers)]
