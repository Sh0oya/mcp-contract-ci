"""Render results as text, JSON, or GitHub Actions annotations. Never prints secrets."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field

from .diff import BREAKING, INFO, WARNING, Change, summarize

PASS, FAIL, ERROR = "pass", "fail", "error"
LABELS = {BREAKING: "BREAKING", WARNING: "WARNING ", INFO: "info    "}


@dataclass
class ServerResult:
    name: str
    transport: str
    snapshot_path: str
    status: str = PASS
    protocol_version: str = ""
    tool_count: int = 0
    pages: int = 0
    changes: list[Change] = field(default_factory=list)
    probes: list = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    error: str = ""


def exit_code(results: list[ServerResult]) -> int:
    if any(r.status == ERROR for r in results):
        return 2
    if any(r.status == FAIL for r in results):
        return 1
    return 0


def _header(result: ServerResult, command: str) -> str:
    header = f"mcp-contract-ci {command}: server '{result.name}' ({result.transport}"
    if result.protocol_version:
        header += f", MCP {result.protocol_version}, {result.tool_count} tools"
        if result.pages > 1:
            header += f" in {result.pages} pages"
    return header + ")"


def _change_lines(result: ServerResult, show_info: bool) -> list[str]:
    shown = [c for c in result.changes if show_info or c.severity != INFO]
    if not shown:
        return []
    width = max(len(c.tool) for c in shown)
    return [""] + [
        f"  {LABELS[c.severity]}  {c.tool.ljust(width)}  {f'{c.path}: ' if c.path else ''}{c.message}" for c in shown
    ]


def _verdict(result: ServerResult, command: str) -> list[str]:
    """Closing lines for one server: the diff summary, or the check result."""
    counts = summarize(result.changes)
    totals = f"{counts[BREAKING]} breaking, {counts[WARNING]} warning(s), {counts[INFO]} info"
    if command == "diff":
        if not result.changes:
            return ["", "Summary: no changes"]
        verdict = "`check` would fail" if counts[BREAKING] else "`check` would pass"
        return ["", f"Summary: {totals} ({verdict})"]
    if result.status == FAIL:
        lines = ["", f"Result: FAIL ({totals})"]
        if command == "check":
            lines.append(
                "If this change is intended, run `mcp-contract-ci snapshot --write` locally and commit the snapshot."
            )
        return lines
    if not result.changes:
        return ["", "Result: PASS (contract unchanged)"]
    return ["", f"Result: PASS ({counts[WARNING]} warning(s), {counts[INFO]} compatible change(s))"]


def render_text(results: list[ServerResult], command: str = "check", show_info: bool = True) -> str:
    out: list[str] = []
    for result in results:
        out.append(_header(result, command))
        out.append(f"  snapshot: {result.snapshot_path}")
        out.extend(f"  WARNING   {note}" for note in result.notes)
        if result.error:
            out.extend([f"  ERROR     {result.error}", ""])
            continue
        out.extend(_change_lines(result, show_info))
        out.extend(f"  {'probe ok ' if p.ok else 'PROBE    '} {p.tool}: {p.message}" for p in result.probes)
        out.extend(_verdict(result, command))
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def render_json(results: list[ServerResult]) -> str:
    payload = {
        "status": {0: PASS, 1: FAIL, 2: ERROR}[exit_code(results)],
        "servers": [
            {
                "name": r.name,
                "transport": r.transport,
                "status": r.status,
                "snapshot": r.snapshot_path,
                "protocolVersion": r.protocol_version,
                "tools": r.tool_count,
                "pages": r.pages,
                "summary": summarize(r.changes),
                "changes": [c.__dict__ for c in r.changes],
                "probes": [p.__dict__ for p in r.probes],
                "notes": r.notes,
                "error": r.error,
            }
            for r in results
        ],
    }
    return json.dumps(payload, indent=2) + "\n"


def _escape(value: str) -> str:
    return value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def render_github(results: list[ServerResult]) -> str:
    """Text report plus workflow commands, and a Markdown job summary when available."""
    lines = [render_text(results, show_info=False)]
    for result in results:
        title = _escape(f"MCP contract ({result.name})")
        if result.error:
            lines.append(f"::error title={title}::{_escape(result.error)}")
        for change in result.changes:
            where = f"{change.path}: " if change.path else ""
            text = _escape(f"{change.tool}: {where}{change.message}")
            if change.severity == BREAKING:
                lines.append(f"::error title={title}::{text}")
            elif change.severity == WARNING:
                lines.append(f"::warning title={title}::{text}")
        for probe in result.probes:
            if not probe.ok:
                lines.append(f"::error title={title}::{_escape(f'probe {probe.tool}: {probe.message}')}")
        for note in result.notes:
            lines.append(f"::warning title={title}::{_escape(note)}")
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        try:
            with open(summary_path, "a", encoding="utf-8") as handle:
                handle.write(render_markdown(results))
        except OSError as exc:
            print(f"mcp-contract-ci: could not write the job summary ({exc.strerror or exc})", file=sys.stderr)
    return "\n".join(lines).rstrip() + "\n"


def render_markdown(results: list[ServerResult]) -> str:
    icon = {PASS: "✅", FAIL: "❌", ERROR: "⚠️"}
    parts = ["## MCP contract check\n"]
    for result in results:
        parts.append(f"### {icon[result.status]} `{result.name}`: {result.status.upper()}\n")
        if result.error:
            parts.append(f"{result.error}\n")
            continue
        parts.append(f"{result.tool_count} tools, MCP {result.protocol_version}, snapshot `{result.snapshot_path}`\n")
        relevant = [c for c in result.changes if c.severity != INFO]
        if relevant:
            parts.append("| Severity | Tool | Where | Change |\n| --- | --- | --- | --- |")
            for change in relevant:
                parts.append(f"| {change.severity} | `{change.tool}` | `{change.path or '-'}` | {change.message} |")
            parts.append("")
    return "\n".join(parts) + "\n"
