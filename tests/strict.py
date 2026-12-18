from typing import Any

from django_mcp_admin.publication import KEYWORDS, SCHEMA_LISTS, SCHEMA_MAPS, SCHEMA_VALUES, TYPE_KEYWORDS


def typed_keyword_problems(node: dict[str, Any], path: str) -> list[str]:
    problems = []
    types = node.get("type")
    for name, keywords in TYPE_KEYWORDS.items():
        if name == "integer":
            continue

        allowed = {name, "integer"} if name == "number" else {name}
        used = [key for key in keywords if key in node]
        if used and not (isinstance(types, str) and types in allowed):
            problems.append(f"{path}: {', '.join(used)} without type {name}")

    return problems


def strict_problems(node: Any, path: str = "#") -> list[str]:
    """List what a strict JSON Schema 2020-12 validator (Ajv defaults) warns about or refuses in a schema."""
    if not isinstance(node, dict):
        return []

    problems = [f"{path}: unknown keyword {key}" for key in node if key not in KEYWORDS]
    if isinstance(node.get("type"), list):
        problems.append(f"{path}: union type {node['type']}")

    problems += typed_keyword_problems(node, path)
    for key in SCHEMA_MAPS:
        for name, child in (node.get(key) or {}).items():
            problems += strict_problems(child, f"{path}/{key}/{name}")

    for key in SCHEMA_LISTS:
        for index, child in enumerate(node.get(key) or ()):
            problems += strict_problems(child, f"{path}/{key}/{index}")

    for key in SCHEMA_VALUES:
        problems += strict_problems(node.get(key), f"{path}/{key}")

    return problems


def types_of(schema: dict[str, Any]) -> set[str]:
    if "type" in schema:
        return {schema["type"]}

    return {branch["type"] for branch in schema.get("anyOf", ()) if "type" in branch}


def branch(schema: dict[str, Any], name: str) -> dict[str, Any]:
    if schema.get("type") == name:
        return schema

    found: dict[str, Any] = next(item for item in schema["anyOf"] if item.get("type") == name)
    return found
