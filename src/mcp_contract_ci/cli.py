"""mcp-contract-ci: snapshot / check / diff."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import __version__
from . import snapshot as snap
from .client import McpError, fetch_contract
from .config import DEFAULT_CONFIG, ConfigError, ServerConfig, load_config
from .diff import BREAKING, WARNING, Policy, compare
from .report import ERROR, FAIL, PASS, ServerResult, exit_code, render_github, render_json, render_text


def _relative(path: Path) -> str:
    try:
        return path.relative_to(Path.cwd()).as_posix()
    except ValueError:
        return path.as_posix()


def _mask(text: str, server: ServerConfig) -> str:
    for secret in server.secret_values:
        text = text.replace(secret, "***")
    return text


def _render(results: list[ServerResult], fmt: str, command: str) -> str:
    if fmt == "json":
        return render_json(results)
    if fmt == "github":
        return render_github(results)
    return render_text(results, command)


def _evaluate(server: ServerConfig, args: argparse.Namespace, command: str) -> ServerResult:
    result = ServerResult(server.name, server.transport, _relative(server.snapshot), notes=list(server.warnings))
    try:
        baseline = snap.read(server.snapshot)
        contract = fetch_contract(server, verbose=args.verbose, probe=getattr(args, "probe", False))
        live = snap.build(server.name, contract)
    except (McpError, snap.SnapshotError) as exc:
        result.status = ERROR
        result.error = _mask(str(exc), server)
        return result
    result.protocol_version = contract.protocol_version
    result.tool_count = len(live["tools"])
    result.pages = contract.pages
    result.probes = contract.probes
    result.changes = compare(baseline, live, Policy(server.on_new_tool, server.on_metadata_change))
    failing = {BREAKING, WARNING} if getattr(args, "strict", False) else {BREAKING}
    if command == "check" and (
        any(c.severity in failing for c in result.changes) or any(not p.ok for p in result.probes)
    ):
        result.status = FAIL
    elif command == "diff" and any(c.severity == BREAKING for c in result.changes):
        result.status = FAIL
    return result


def cmd_check(args: argparse.Namespace, command: str) -> int:
    servers = load_config(args.config, args.server)
    results = [_evaluate(server, args, command) for server in servers]
    sys.stdout.write(_render(results, args.format, command))
    code = exit_code(results)
    return code if command == "check" else (2 if code == 2 else 0)


def cmd_diff_files(args: argparse.Namespace) -> int:
    old = snap.read(Path(args.files[0]))
    new = snap.read(Path(args.files[1]))
    result = ServerResult(str(new.get("server") or "snapshot"), "file", f"{args.files[0]} -> {args.files[1]}")
    result.protocol_version = str(new.get("protocolVersion") or "")
    result.tool_count = len(new["tools"])
    result.changes = compare(old, new)
    if any(c.severity == BREAKING for c in result.changes):
        result.status = FAIL
    sys.stdout.write(_render([result], args.format, "diff"))
    return 0


def cmd_snapshot(args: argparse.Namespace) -> int:
    if args.write and os.environ.get("CI", "").lower() in ("1", "true", "yes") and not args.force:
        print(
            "error: refusing to rewrite snapshots in CI. CI runs `check`; update snapshots locally "
            "with `snapshot --write` (or pass --force if you really mean it).",
            file=sys.stderr,
        )
        return 2
    servers = load_config(args.config, args.server)
    snapshots: dict[str, dict] = {}
    for server in servers:
        for warning in server.warnings:
            print(f"warning: {warning}", file=sys.stderr)
        try:
            contract = fetch_contract(server, verbose=args.verbose)
            data = snap.build(server.name, contract)
        except (McpError, snap.SnapshotError) as exc:
            print(f"error: server '{server.name}': {_mask(str(exc), server)}", file=sys.stderr)
            return 2
        snapshots[server.name] = data
        if args.write:
            snap.write(server.snapshot, data)
            pages = f" in {contract.pages} pages" if contract.pages > 1 else ""
            print(
                f"wrote {_relative(server.snapshot)}: {len(data['tools'])} tools{pages} "
                f"(MCP {contract.protocol_version}). Review it, then commit it."
            )
    if not args.write:
        if len(snapshots) == 1:
            sys.stdout.write(snap.dumps(next(iter(snapshots.values()))))
        else:
            sys.stdout.write(json.dumps(snapshots, indent=2, sort_keys=True) + "\n")
        print("(dry run: nothing written; add --write to save the snapshot)", file=sys.stderr)
    return 0


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", "-c", default=DEFAULT_CONFIG, help=f"contract file (default: {DEFAULT_CONFIG})")
    common.add_argument("--server", "-s", help="only this server from the contract file")
    common.add_argument("--verbose", "-v", action="store_true", help="show the server's stderr on failure")

    parser = argparse.ArgumentParser(
        prog="mcp-contract-ci",
        description="Snapshot an MCP server's tool contract and fail CI when it regresses.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_snapshot = sub.add_parser("snapshot", parents=[common], help="list the tools and print (or --write) the snapshot")
    p_snapshot.add_argument("--write", action="store_true", help="save the snapshot file (local use, not in CI)")
    p_snapshot.add_argument("--force", action="store_true", help="allow --write even when CI=true")

    p_check = sub.add_parser("check", parents=[common], help="compare the live server with the committed snapshot")
    p_check.add_argument("--format", "-f", choices=("text", "json", "github"), default="text")
    p_check.add_argument("--probe", action="store_true", help="also call the read-only tools listed under `probe:`")
    p_check.add_argument("--strict", action="store_true", help="fail on warnings too")

    p_diff = sub.add_parser("diff", parents=[common], help="human-readable summary of what changed (exit 0)")
    p_diff.add_argument("files", nargs="*", metavar="SNAPSHOT", help="compare two snapshot files instead (OLD NEW)")
    p_diff.add_argument("--format", "-f", choices=("text", "json", "github"), default="text")
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    args = build_parser().parse_args(argv)
    try:
        if args.command == "snapshot":
            return cmd_snapshot(args)
        if args.command == "diff" and args.files:
            if len(args.files) != 2:
                print("error: diff takes exactly two snapshot files (OLD NEW), or none", file=sys.stderr)
                return 2
            return cmd_diff_files(args)
        return cmd_check(args, args.command)
    except (ConfigError, snap.SnapshotError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


__all__ = ["main", "PASS", "FAIL", "ERROR"]

if __name__ == "__main__":
    sys.exit(main())
