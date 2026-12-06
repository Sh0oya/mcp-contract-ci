from __future__ import annotations

import copy

import pytest
from conftest import snapshot_of

from mcp_contract_ci.diff import BREAKING, INFO, WARNING, Policy, compare, summarize


def severities(changes) -> dict[str, int]:
    return summarize(changes)


def tool_snapshot(input_schema: dict | bool | None = None, output_schema: dict | None = None, **fields) -> dict:
    tool: dict = {"name": "t", "inputSchema": {"type": "object"} if input_schema is None else input_schema}
    if output_schema is not None:
        tool["outputSchema"] = output_schema
    tool.update(fields)
    return {"format": 1, "server": "x", "protocolVersion": "2025-06-18", "tools": {"t": tool}}


def only(changes, severity: str):
    return [c for c in changes if c.severity == severity]


# Whole-server variants, served by the fake server


def test_identical_contract_has_no_changes():
    assert compare(snapshot_of("base"), snapshot_of("base")) == []


def test_tool_order_does_not_matter():
    assert compare(snapshot_of("base"), snapshot_of("shuffled")) == []


def test_description_only_change_is_a_warning():
    changes = compare(snapshot_of("base"), snapshot_of("description"))
    assert [(c.severity, c.tool, c.path) for c in changes] == [(WARNING, "search_docs", "description")]


@pytest.mark.parametrize(("policy", "expected"), [("fail", [BREAKING]), ("ignore", [])])
def test_metadata_policy(policy, expected):
    changes = compare(snapshot_of("base"), snapshot_of("description"), Policy(on_metadata_change=policy))
    assert [c.severity for c in changes] == expected


def test_added_required_field_is_breaking():
    changes = compare(snapshot_of("base"), snapshot_of("required"))
    breaking = only(changes, BREAKING)
    assert len(breaking) == 1
    assert breaking[0].tool == "get_weather"
    assert breaking[0].path == "inputSchema.properties.country"
    assert "required" in breaking[0].message


def test_removed_tool_is_breaking():
    changes = compare(snapshot_of("base"), snapshot_of("removed"))
    assert [(c.severity, c.tool) for c in changes] == [(BREAKING, "create_ticket")]


def test_new_tool_fails_by_default_and_can_be_a_warning():
    assert [c.severity for c in compare(snapshot_of("base"), snapshot_of("added"))] == [BREAKING]
    relaxed = compare(snapshot_of("base"), snapshot_of("added"), Policy(on_new_tool="warn"))
    assert [c.severity for c in relaxed] == [WARNING]


def test_renamed_tool_is_a_removal_plus_an_addition():
    changes = compare(snapshot_of("base"), snapshot_of("renamed"))
    assert {(c.tool, c.message.split(" ")[0]) for c in changes} == {("list_projects", "tool"), ("projects_list", "new")}
    assert all(c.severity == BREAKING for c in changes)


def test_changed_type_is_breaking():
    changes = compare(snapshot_of("base"), snapshot_of("type"))
    assert any(c.severity == BREAKING and c.path == "inputSchema.properties.limit.type" for c in changes)


def test_output_field_no_longer_guaranteed_is_breaking():
    changes = compare(snapshot_of("base"), snapshot_of("output"))
    assert any(c.severity == BREAKING and c.path == "outputSchema.properties.conditions" for c in changes)


def test_compatible_changes_are_info_only():
    changes = compare(snapshot_of("base"), snapshot_of("compatible"))
    assert changes and all(c.severity == INFO for c in changes)


# Schema rules, one at a time


def test_input_required_to_optional_is_compatible():
    old = tool_snapshot({"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"]})
    new = tool_snapshot({"type": "object", "properties": {"a": {"type": "string"}}})
    assert [c.severity for c in compare(old, new)] == [INFO]


def test_existing_property_becoming_required_is_breaking():
    old = tool_snapshot({"type": "object", "properties": {"a": {"type": "string"}}})
    new = tool_snapshot({"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"]})
    changes = compare(old, new)
    assert [(c.severity, c.path) for c in changes] == [(BREAKING, "inputSchema.required")]


def test_removed_optional_input_property_is_breaking():
    old = tool_snapshot({"type": "object", "properties": {"a": {"type": "string"}, "b": {"type": "string"}}})
    new = tool_snapshot({"type": "object", "properties": {"a": {"type": "string"}}})
    assert [c.severity for c in compare(old, new)] == [BREAKING]


@pytest.mark.parametrize(
    ("before", "after", "severity"),
    [
        ({"type": "number"}, {"type": "integer"}, BREAKING),  # input accepts fewer values
        ({"type": "integer"}, {"type": "number"}, INFO),  # input accepts more values
        ({"type": "string"}, {"type": ["string", "null"]}, INFO),
        ({"type": "string", "maxLength": 100}, {"type": "string", "maxLength": 10}, BREAKING),
        ({"type": "string", "maxLength": 10}, {"type": "string", "maxLength": 100}, INFO),
        ({"type": "integer", "minimum": 0}, {"type": "integer", "minimum": 1}, BREAKING),
        ({"type": "string"}, {"type": "string", "pattern": "^[a-z]+$"}, BREAKING),
        ({"type": "string", "enum": ["a", "b"]}, {"type": "string", "enum": ["a"]}, BREAKING),
        ({"type": "string", "enum": ["a"]}, {"type": "string", "enum": ["a", "b"]}, INFO),
        ({"type": "string", "default": "a"}, {"type": "string", "default": "b"}, WARNING),
        ({"type": "string", "description": "x"}, {"type": "string", "description": "y"}, INFO),
        ({"type": "string"}, {"oneOf": [{"type": "string"}, {"type": "number"}]}, BREAKING),  # unknown keyword
    ],
)
def test_input_property_rules(before, after, severity):
    old = tool_snapshot({"type": "object", "properties": {"p": before}})
    new = tool_snapshot({"type": "object", "properties": {"p": after}})
    assert severity in {c.severity for c in compare(old, new)}
    if severity != BREAKING:
        assert BREAKING not in {c.severity for c in compare(old, new)}


@pytest.mark.parametrize(
    ("before", "after", "severity"),
    [
        ({"type": "string", "enum": ["a"]}, {"type": "string", "enum": ["a", "b"]}, BREAKING),  # clients see new values
        ({"type": "string", "enum": ["a", "b"]}, {"type": "string", "enum": ["a"]}, INFO),
        ({"type": "integer"}, {"type": "number"}, BREAKING),
    ],
)
def test_output_property_rules_are_reversed(before, after, severity):
    old = tool_snapshot(output_schema={"type": "object", "properties": {"p": before}})
    new = tool_snapshot(output_schema={"type": "object", "properties": {"p": after}})
    assert [c.severity for c in compare(old, new)] == [severity]


def test_additional_properties_closed_on_input_is_breaking():
    old = tool_snapshot({"type": "object", "properties": {}})
    new = tool_snapshot({"type": "object", "properties": {}, "additionalProperties": False})
    assert [c.severity for c in compare(old, new)] == [BREAKING]


def test_nested_items_are_compared():
    schema = {
        "type": "object",
        "properties": {
            "rows": {"type": "array", "items": {"type": "object", "properties": {"id": {"type": "string"}}}}
        },
    }
    changed = copy.deepcopy(schema)
    changed["properties"]["rows"]["items"]["required"] = ["id"]
    changes = compare(tool_snapshot(schema), tool_snapshot(changed))
    assert [(c.severity, c.path) for c in changes] == [(BREAKING, "inputSchema.properties.rows.items.required")]


def test_output_schema_removed_is_breaking_and_added_is_info():
    with_output = tool_snapshot(output_schema={"type": "object"})
    without = tool_snapshot()
    assert [c.severity for c in compare(with_output, without)] == [BREAKING]
    assert [c.severity for c in compare(without, with_output)] == [INFO]


def test_annotation_change_is_a_warning():
    old = tool_snapshot(annotations={"readOnlyHint": True})
    new = tool_snapshot(annotations={"readOnlyHint": False})
    assert [(c.severity, c.path) for c in compare(old, new)] == [(WARNING, "annotations")]


def test_boolean_schemas():
    assert [c.severity for c in compare(tool_snapshot(True), tool_snapshot(False))] == [BREAKING]
    assert [c.severity for c in compare(tool_snapshot(False), tool_snapshot(True))] == [INFO]


def test_changes_are_sorted_most_severe_first():
    old = snapshot_of("base")
    new = snapshot_of("description")
    new["tools"].pop("create_ticket")
    changes = compare(old, new)
    assert [c.severity for c in changes] == [BREAKING, WARNING]
