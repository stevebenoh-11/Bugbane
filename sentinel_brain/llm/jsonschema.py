"""Pydantic JSON schema -> the subset Anthropic structured outputs / strict tools accept.

Rules (Claude API structured outputs): every object has `additionalProperties: false` and lists
all of its properties in `required`; `$defs`/`$ref`, `enum`, `const`, `anyOf`, `allOf` and a few
string formats are supported; numeric, string-length, array-size and pattern constraints are not.
Those are stripped here and re-enforced by pydantic when the caller validates the answer.

Fields that were optional:
- default `None` (`str | None = None`) -> required and nullable (`anyOf [..., {"type": "null"}]`);
- any other default (`list = []`, `int = 300`) -> required with its own type, so the model must
  write a value; adding `null` there would produce output that pydantic rejects.
"""

from __future__ import annotations

import copy
from typing import Any

# Keywords the structured-output schema compiler rejects or ignores; pydantic checks them later.
_STRIP = frozenset(
    {
        "minLength",
        "maxLength",
        "minItems",
        "maxItems",
        "uniqueItems",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        "minProperties",
        "maxProperties",
        "default",
        "title",
        "pattern",
        "examples",
        "discriminator",
    }
)
_FORMATS = frozenset(
    {"date-time", "time", "date", "duration", "email", "hostname", "uri", "ipv4", "ipv6", "uuid"}
)
_NULL: dict[str, Any] = {"type": "null"}
_MISSING = object()


def strict_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Return a strict copy of `schema` (the input is not modified)."""
    result = _walk(copy.deepcopy(schema))
    if not isinstance(result, dict):  # pragma: no cover - a dict always walks to a dict
        raise TypeError("schema must be a JSON object")
    return result


def _allows_null(node: dict[str, Any]) -> bool:
    kind = node.get("type")
    if kind == "null" or (isinstance(kind, list) and "null" in kind):
        return True
    return any(isinstance(b, dict) and _allows_null(b) for b in node.get("anyOf", []))


def _nullable(node: dict[str, Any]) -> dict[str, Any]:
    if _allows_null(node):
        return node
    if "anyOf" in node:
        node["anyOf"] = [*node["anyOf"], dict(_NULL)]
        return node
    description = node.pop("description", None)
    wrapped: dict[str, Any] = {"anyOf": [node, dict(_NULL)]}
    if description is not None:
        wrapped["description"] = description
    return wrapped


def _walk(node: Any) -> Any:
    if isinstance(node, list):
        return [_walk(item) for item in node]
    if not isinstance(node, dict):
        return node

    props = node.get("properties")
    originally_required = set(node.get("required", []))
    defaults: dict[str, Any] = {}
    if isinstance(props, dict):
        defaults = {
            name: sub.get("default", _MISSING) if isinstance(sub, dict) else _MISSING
            for name, sub in props.items()
        }

    out: dict[str, Any] = {}
    for key, value in node.items():
        if key in _STRIP:
            continue
        if key == "format" and value not in _FORMATS:
            continue
        if key in {"properties", "$defs", "definitions"} and isinstance(value, dict):
            out[key] = {name: _walk(sub) for name, sub in value.items()}
        elif key == "oneOf":  # not supported; for a union of objects anyOf is equivalent
            out["anyOf"] = _walk(value)
        else:
            out[key] = _walk(value)

    if out.get("type") == "object" or isinstance(props, dict):
        out["additionalProperties"] = False
        if isinstance(props, dict):
            new_props: dict[str, Any] = out["properties"]
            for name in new_props:
                if name not in originally_required and defaults.get(name, _MISSING) is None:
                    new_props[name] = _nullable(new_props[name])
            out["required"] = list(new_props)
    return _split_type_list(out)


def _split_type_list(node: dict[str, Any]) -> dict[str, Any]:
    """`{"type": ["string", "null"]}` -> `{"anyOf": [{"type": "string"}, {"type": "null"}]}`.

    `anyOf` is the documented way to express a union; type arrays are not relied upon. An `enum`
    containing `null` is split the same way (null values go to the null branch).
    """
    kinds = node.get("type")
    if not isinstance(kinds, list) or "anyOf" in node:
        return node
    if len(kinds) == 1:
        return {**node, "type": kinds[0]}
    rest = {k: v for k, v in node.items() if k not in {"type", "description"}}
    branches: list[dict[str, Any]] = []
    for kind in kinds:
        if kind == "null":
            branches.append(dict(_NULL))
            continue
        branch = {"type": kind, **rest}
        if isinstance(rest.get("enum"), list):
            branch["enum"] = [v for v in rest["enum"] if v is not None]
        branches.append(branch)
    out: dict[str, Any] = {"anyOf": branches}
    if "description" in node:
        out["description"] = node["description"]
    return out
