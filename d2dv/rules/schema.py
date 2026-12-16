"""Local JSON Schema constraints used by the deterministic inventory checks."""

import json
from collections.abc import Iterator
from typing import Any

MISSING = object()
Schema = dict[str, Any]


def as_schema(node: Any) -> Schema:
    if isinstance(node, bool):
        return {} if node else {"invalid_alternative": True}
    if not isinstance(node, dict):
        raise ValueError("Invalid schema node.")
    return node


def empty(value: Any) -> bool:
    return (value is MISSING or value is None or isinstance(value, str) and not value.strip()
            or isinstance(value, (list, dict)) and not value)


def has_type(value: Any, kind: str) -> bool:
    return {"object": isinstance(value, dict), "array": isinstance(value, list), "string": isinstance(value, str),
            "boolean": isinstance(value, bool), "null": value is None,
            "integer": type(value) is int or type(value) is float and value.is_integer(),
            "number": type(value) in (int, float)}.get(kind, False)


def permits_type(schema: Schema, value: Any) -> bool:
    types = schema.get("type")
    if types is None:
        return True
    return any(has_type(value, t) for t in ([types] if isinstance(types, str) else types))


def permitted(values: list[Any], value: Any) -> bool:
    return any((isinstance(option, bool) == isinstance(value, bool)) and option == value for option in values)


class Template:
    def __init__(self, text: str | None) -> None:
        try:
            parsed = json.loads(text) if text else None
        except ValueError:
            parsed = None
        is_schema = isinstance(parsed, (bool, dict))
        self.root = as_schema(parsed) if is_schema else {}
        self.kind = "json_schema" if is_schema else ("text_prompt" if text else "none")

    def ref(self, name: str) -> Schema:
        if name == "#":
            return self.root
        if not name.startswith("#/"):
            raise ValueError("Schema reference is not local.")
        node = self.root
        for part in name[2:].split("/"):
            key = part.replace("~1", "/").replace("~0", "~")
            node = node[int(key)] if isinstance(node, list) else node[key]
        return as_schema(node)

    def matches(self, schema: Schema, value: Any, seen: frozenset[tuple[int, int]]) -> bool:
        schema = as_schema(schema)
        if schema.get("invalid_alternative"):
            return False
        token = (id(schema), id(value))
        if token in seen:
            return True
        seen = seen | {token}
        if not permits_type(schema, value) or ("enum" in schema and not permitted(schema["enum"], value)):
            return False
        if "const" in schema and not permitted([schema["const"]], value):
            return False
        if "$ref" in schema and not self.matches(self.ref(schema["$ref"]), value, seen):
            return False
        if not all(self.matches(s, value, seen) for s in schema.get("allOf", [])):
            return False
        for key in ("anyOf", "oneOf"):
            if key in schema:
                hits = sum(self.matches(s, value, seen) for s in schema[key])
                if not hits or key == "oneOf" and hits != 1:
                    return False
        if isinstance(value, dict):
            props = schema.get("properties", {})
            if set(schema.get("required", [])) - value.keys():
                return False
            if schema.get("additionalProperties") is False and value.keys() - props.keys():
                return False
            return all(self.matches(props[k], v, seen) for k, v in value.items() if k in props)
        if isinstance(value, list) and isinstance(schema.get("items"), dict):
            return all(self.matches(schema["items"], v, seen) for v in value)
        return True

    def parts(self, schema: Schema, value: Any, seen: frozenset[int] = frozenset()) -> Iterator[Schema]:
        schema = as_schema(schema)
        if id(schema) in seen:
            return
        seen = seen | {id(schema)}
        yield schema
        if "$ref" in schema:
            yield from self.parts(self.ref(schema["$ref"]), value, seen)
        for item in schema.get("allOf", []):
            yield from self.parts(item, value, seen)
        for key in ("anyOf", "oneOf"):
            if key in schema:
                options = schema[key]
                valid = [s for s in options if value is not MISSING and self.matches(s, value, frozenset())]
                if value is MISSING:
                    valid = [s for s in options if s is not False and as_schema(s).get("type") != "null"]
                if value is not MISSING and (not valid or key == "oneOf" and len(valid) != 1):
                    yield {"invalid_alternative": True}
                elif valid:
                    yield from self.parts(valid[0], value, seen)


def combined(nodes: list[Schema]) -> Schema:
    if not nodes:
        return {}
    return nodes[0] if len(nodes) == 1 else {"allOf": nodes}
