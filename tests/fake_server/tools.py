"""Tool definitions served by the fake MCP servers, with variants that change the contract."""

from __future__ import annotations

import copy

BASE_TOOLS = [
    {
        "name": "get_weather",
        "title": "Weather lookup",
        "description": "Current weather for a city.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "City name"},
                "units": {"type": "string", "enum": ["metric", "imperial"], "default": "metric"},
            },
            "required": ["city"],
        },
        "outputSchema": {
            "type": "object",
            "properties": {"temperature": {"type": "number"}, "conditions": {"type": "string"}},
            "required": ["temperature", "conditions"],
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "search_docs",
        "description": "Full-text search in the documentation.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "minLength": 1},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50},
            },
            "required": ["query"],
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "create_ticket",
        "description": "Open a support ticket.",
        "inputSchema": {
            "type": "object",
            "properties": {"title": {"type": "string"}, "body": {"type": "string"}},
            "required": ["title"],
        },
        "annotations": {"readOnlyHint": False, "destructiveHint": False},
    },
    {
        "name": "list_projects",
        "description": "List the projects you can access.",
        "inputSchema": {"type": "object", "properties": {}},
        "annotations": {"readOnlyHint": True},
    },
]


def _tool(tools: list[dict], name: str) -> dict:
    return next(t for t in tools if t["name"] == name)


def tools_for(variant: str = "base") -> list[dict]:
    tools = copy.deepcopy(BASE_TOOLS)
    if variant == "description":
        _tool(tools, "search_docs")["description"] = "Search the documentation (full text, ranked)."
    elif variant == "required":
        weather = _tool(tools, "get_weather")["inputSchema"]
        weather["properties"]["country"] = {"type": "string"}
        weather["required"].append("country")
    elif variant == "removed":
        tools = [t for t in tools if t["name"] != "create_ticket"]
    elif variant == "added":
        tools.append(
            {
                "name": "delete_project",
                "description": "Delete a project.",
                "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]},
                "annotations": {"destructiveHint": True},
            }
        )
    elif variant == "renamed":
        _tool(tools, "list_projects")["name"] = "projects_list"
    elif variant == "type":
        _tool(tools, "search_docs")["inputSchema"]["properties"]["limit"] = {"type": "string"}
    elif variant == "output":
        output = _tool(tools, "get_weather")["outputSchema"]
        del output["properties"]["conditions"]
        output["required"] = ["temperature"]
    elif variant == "compatible":
        weather = _tool(tools, "get_weather")["inputSchema"]
        weather["properties"]["lang"] = {"type": "string"}
        weather["properties"]["units"]["enum"].append("kelvin")
    elif variant == "shuffled":
        tools.reverse()
    elif variant != "base":
        raise ValueError(f"unknown variant {variant!r}")
    return tools
