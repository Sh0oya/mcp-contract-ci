"""Compare two snapshots and classify every change.

Direction matters. Clients *send* data that must satisfy ``inputSchema``,
so narrowing it breaks them. Clients *read* data shaped by ``outputSchema``,
so widening it (or removing a guaranteed field) breaks them.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

BREAKING = "breaking"
WARNING = "warning"
INFO = "info"

_DOC_KEYWORDS = {"description", "title", "examples", "$comment", "deprecated", "$schema", "readOnly", "writeOnly"}
_LOWER_BOUNDS = ("minimum", "exclusiveMinimum", "minLength", "minItems", "minProperties")
_UPPER_BOUNDS = ("maximum", "exclusiveMaximum", "maxLength", "maxItems", "maxProperties")
_HANDLED = (
    {"type", "properties", "required", "additionalProperties", "items", "enum", "const", "default", "pattern", "format"}
    | _DOC_KEYWORDS
    | set(_LOWER_BOUNDS)
    | set(_UPPER_BOUNDS)
)


@dataclass(frozen=True)
class Change:
    severity: str
    tool: str
    path: str
    message: str


@dataclass
class Policy:
    on_new_tool: str = "fail"  # fail | warn
    on_metadata_change: str = "warn"  # warn | fail | ignore


def _types(schema: dict) -> set[str] | None:
    value = schema.get("type")
    if value is None:
        return None
    types = set(value) if isinstance(value, list) else {value}
    if "number" in types:
        types.add("integer")  # number accepts integers
    return {str(t) for t in types}


def _fmt(values: Iterable[object]) -> str:
    return ", ".join(repr(v) for v in values)


class _SchemaDiff:
    def __init__(self, tool: str, direction: str) -> None:
        self.tool = tool
        self.direction = direction  # "input" or "output"
        self.changes: list[Change] = []

    def add(self, severity: str, path: str, message: str) -> None:
        self.changes.append(Change(severity, self.tool, path, message))

    def narrowing(self, path: str, message: str) -> None:
        """Fewer values are accepted / produced."""
        self.add(BREAKING if self.direction == "input" else INFO, path, message)

    def widening(self, path: str, message: str) -> None:
        """More values are accepted / produced."""
        self.add(INFO if self.direction == "input" else BREAKING, path, message)

    def compare(self, old: object, new: object, path: str) -> None:
        if old == new:
            return
        if not isinstance(old, dict) or not isinstance(new, dict):
            if isinstance(old, bool) or isinstance(new, bool):
                if new is False or old is True:
                    self.narrowing(path, "schema now rejects values it used to accept")
                else:
                    self.widening(path, "schema now accepts values it used to reject")
                return
            self.add(BREAKING, path, "schema replaced by a different kind of value")
            return

        self._types(old, new, path)
        self._properties(old, new, path)
        self._additional(old, new, path)
        if "items" in old or "items" in new:
            self.compare(old.get("items", {}), new.get("items", {}), f"{path}.items")
        self._enum(old, new, path)
        self._bounds(old, new, path)
        for keyword in ("pattern", "format"):
            before, after = old.get(keyword), new.get(keyword)
            if before == after:
                continue
            if before is None:
                self.narrowing(f"{path}.{keyword}", f"new {keyword} constraint {after!r}")
            elif after is None:
                self.widening(f"{path}.{keyword}", f"{keyword} constraint {before!r} removed")
            else:
                self.add(BREAKING, f"{path}.{keyword}", f"{keyword} changed from {before!r} to {after!r}")
        if old.get("default") != new.get("default"):
            self.add(
                WARNING, f"{path}.default", f"default changed from {old.get('default')!r} to {new.get('default')!r}"
            )
        for keyword in sorted(_DOC_KEYWORDS):
            if old.get(keyword) != new.get(keyword):
                self.add(INFO, f"{path}.{keyword}", f"{keyword} changed")
        for keyword in sorted((set(old) | set(new)) - _HANDLED):
            if old.get(keyword) != new.get(keyword):
                self.add(
                    BREAKING,
                    f"{path}.{keyword}",
                    f"`{keyword}` changed; mcp-contract-ci cannot prove this is compatible, review it",
                )

    def _types(self, old: dict, new: dict, path: str) -> None:
        before, after = _types(old), _types(new)
        if before == after:
            return
        if before is None:
            self.narrowing(f"{path}.type", f"type now restricted to {_fmt(sorted(after or []))}")
        elif after is None:
            self.widening(f"{path}.type", "type restriction removed")
        else:
            removed, added = sorted(before - after), sorted(after - before)
            if removed:
                self.narrowing(f"{path}.type", f"type no longer includes {_fmt(removed)}")
            if added:
                self.widening(f"{path}.type", f"type now also includes {_fmt(added)}")

    def _properties(self, old: dict, new: dict, path: str) -> None:
        props_old = old.get("properties") if isinstance(old.get("properties"), dict) else {}
        props_new = new.get("properties") if isinstance(new.get("properties"), dict) else {}
        req_old = set(old.get("required") or []) if isinstance(old.get("required"), list) else set()
        req_new = set(new.get("required") or []) if isinstance(new.get("required"), list) else set()

        for name in sorted(set(props_old) - set(props_new)):
            self.add(BREAKING, f"{path}.properties.{name}", f"property `{name}` was removed")
        for name in sorted(set(props_new) - set(props_old)):
            if self.direction == "input" and name in req_new:
                self.add(BREAKING, f"{path}.properties.{name}", f"new required property `{name}`")
            elif self.direction == "input":
                self.add(INFO, f"{path}.properties.{name}", f"new optional property `{name}`")
            else:
                self.add(INFO, f"{path}.properties.{name}", f"new property `{name}` in the output")
        for name in sorted(set(props_old) & set(props_new)):
            self.compare(props_old[name], props_new[name], f"{path}.properties.{name}")

        for name in sorted(req_new - req_old):
            if name in props_new and name not in props_old and self.direction == "input":
                continue  # already reported as a new required property
            if self.direction == "input":
                self.add(BREAKING, f"{path}.required", f"`{name}` is now required")
            else:
                self.add(INFO, f"{path}.required", f"`{name}` is now always returned")
        for name in sorted(req_old - req_new):
            if name not in props_new and name in props_old:
                continue  # already reported as removed
            if self.direction == "input":
                self.add(INFO, f"{path}.required", f"`{name}` is no longer required")
            else:
                self.add(BREAKING, f"{path}.required", f"`{name}` is no longer guaranteed in the output")

    def _additional(self, old: dict, new: dict, path: str) -> None:
        before = old.get("additionalProperties", True)
        after = new.get("additionalProperties", True)
        if before == after:
            return
        if isinstance(before, dict) or isinstance(after, dict):
            self.compare(
                before if isinstance(before, dict) else ({} if before else False),
                after if isinstance(after, dict) else ({} if after else False),
                f"{path}.additionalProperties",
            )
        elif after is False:
            self.narrowing(f"{path}.additionalProperties", "extra properties are now rejected")
        else:
            self.widening(f"{path}.additionalProperties", "extra properties are now allowed")

    def _enum(self, old: dict, new: dict, path: str) -> None:
        def values(schema: dict) -> list | None:
            if "enum" in schema and isinstance(schema["enum"], list):
                return list(schema["enum"])
            if "const" in schema:
                return [schema["const"]]
            return None

        before, after = values(old), values(new)
        if before == after:
            return
        if before is None:
            self.narrowing(f"{path}.enum", f"values now restricted to {_fmt(after or [])}")
        elif after is None:
            self.widening(f"{path}.enum", "value restriction removed")
        else:
            removed = [v for v in before if v not in after]
            added = [v for v in after if v not in before]
            if removed:
                self.narrowing(f"{path}.enum", f"values removed: {_fmt(removed)}")
            if added:
                self.widening(f"{path}.enum", f"values added: {_fmt(added)}")

    def _bounds(self, old: dict, new: dict, path: str) -> None:
        for keyword in _LOWER_BOUNDS + _UPPER_BOUNDS:
            before, after = old.get(keyword), new.get(keyword)
            if before == after:
                continue
            lower = keyword in _LOWER_BOUNDS
            if before is None:
                tighter = True
            elif after is None:
                tighter = False
            else:
                try:
                    tighter = after > before if lower else after < before
                except TypeError:
                    tighter = True
            message = f"{keyword} changed from {before!r} to {after!r}"
            if tighter:
                self.narrowing(f"{path}.{keyword}", message)
            else:
                self.widening(f"{path}.{keyword}", message)


def compare(old: dict, new: dict, policy: Policy | None = None) -> list[Change]:
    """Return every change between two snapshots, most severe first."""
    policy = policy or Policy()
    old_tools: dict = old.get("tools") or {}
    new_tools: dict = new.get("tools") or {}
    changes: list[Change] = []

    for name in sorted(set(old_tools) - set(new_tools)):
        changes.append(Change(BREAKING, name, "", "tool removed (or renamed)"))
    for name in sorted(set(new_tools) - set(old_tools)):
        severity = BREAKING if policy.on_new_tool == "fail" else WARNING
        changes.append(Change(severity, name, "", "new tool (the contract changed; update the snapshot if intended)"))

    for name in sorted(set(old_tools) & set(new_tools)):
        before, after = old_tools[name], new_tools[name]
        for field in ("title", "description"):
            if before.get(field) != after.get(field) and policy.on_metadata_change != "ignore":
                severity = BREAKING if policy.on_metadata_change == "fail" else WARNING
                changes.append(Change(severity, name, field, f"{field} changed"))
        if before.get("annotations") != after.get("annotations"):
            changes.append(Change(WARNING, name, "annotations", "behaviour hints (annotations) changed"))

        inputs = _SchemaDiff(name, "input")
        inputs.compare(before.get("inputSchema", {}), after.get("inputSchema", {}), "inputSchema")
        changes.extend(inputs.changes)

        had_output, has_output = "outputSchema" in before, "outputSchema" in after
        if had_output and not has_output:
            changes.append(Change(BREAKING, name, "outputSchema", "outputSchema removed"))
        elif has_output and not had_output:
            changes.append(Change(INFO, name, "outputSchema", "outputSchema added"))
        elif had_output:
            outputs = _SchemaDiff(name, "output")
            outputs.compare(before["outputSchema"], after["outputSchema"], "outputSchema")
            changes.extend(outputs.changes)

    order = {BREAKING: 0, WARNING: 1, INFO: 2}
    return sorted(changes, key=lambda c: (order[c.severity], c.tool, c.path))


def summarize(changes: list[Change]) -> dict[str, int]:
    return {
        BREAKING: sum(c.severity == BREAKING for c in changes),
        WARNING: sum(c.severity == WARNING for c in changes),
        INFO: sum(c.severity == INFO for c in changes),
    }
