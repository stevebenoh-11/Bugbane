"""llm.jsonschema.strict_schema: pydantic schema -> Anthropic structured-output form."""

from __future__ import annotations

import copy
from typing import Any

from sentinel_brain.llm.jsonschema import strict_schema
from sentinel_brain.llm.schemas import RCAResult, rca_json_schema

STRIPPED = {
    "minLength",
    "maxLength",
    "minItems",
    "maxItems",
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "default",
    "title",
    "pattern",
}


def _objects(node: Any) -> list[dict[str, Any]]:
    """Every object schema in the tree (anything with `properties` or type object)."""
    found: list[dict[str, Any]] = []
    if isinstance(node, dict):
        if node.get("type") == "object" or "properties" in node:
            found.append(node)
        for value in node.values():
            found.extend(_objects(value))
    elif isinstance(node, list):
        for item in node:
            found.extend(_objects(item))
    return found


def _keys(node: Any) -> set[str]:
    keys: set[str] = set()
    if isinstance(node, dict):
        for key, value in node.items():
            # property names are data, not keywords
            if key not in {"properties", "$defs"}:
                keys.add(key)
            keys |= _keys(value)
    elif isinstance(node, list):
        for item in node:
            keys |= _keys(item)
    return keys


def test_rca_schema_every_object_closed_and_fully_required() -> None:
    schema = strict_schema(rca_json_schema())
    objects = _objects(schema)
    assert len(objects) >= 3  # RCAResult, Hypothesis, Claim
    for obj in objects:
        assert obj["additionalProperties"] is False
        assert sorted(obj["required"]) == sorted(obj["properties"])


def test_rca_schema_strips_unsupported_keywords_and_keeps_refs() -> None:
    schema = strict_schema(rca_json_schema())
    assert not (_keys(schema) & STRIPPED)
    assert "$defs" in schema and {"Claim", "Hypothesis"} <= set(schema["$defs"])
    hyp = schema["$defs"]["Hypothesis"]["properties"]
    assert hyp["claims"]["items"] == {"$ref": "#/$defs/Claim"}
    assert hyp["category"]["enum"][0] == "resource_exhaustion"


def test_optional_none_default_fields_are_nullable() -> None:
    claim = strict_schema(rca_json_schema())["$defs"]["Claim"]["properties"]
    assert {"type": "null"} in claim["entity"]["anyOf"]
    assert {"type": "null"} in claim["value"]["anyOf"]
    # required, non-null fields stay non-null
    assert claim["text"] == {"type": "string"}


def test_default_factory_list_is_required_but_not_nullable() -> None:
    # A null here would fail RCAResult validation, so the field just becomes required.
    props = strict_schema(rca_json_schema())["properties"]
    assert props["missing_information"] == {"type": "array", "items": {"type": "string"}}


def test_input_is_not_mutated() -> None:
    original = rca_json_schema()
    snapshot = copy.deepcopy(original)
    strict_schema(original)
    assert original == snapshot


def test_rca_result_still_validates_a_strict_shaped_document() -> None:
    doc = (
        '{"status": "CONCLUSIVE", "summary": "s", "missing_information": [],'
        ' "hypotheses": [{"root_service": "inventory", "category": "dependency_failure",'
        ' "explanation": "e", "evidence_ids": ["EV-0001", "EV-0002"], "llm_confidence": 0.8,'
        ' "claims": [{"text": "t", "evidence_id": "EV-0001", "entity": null, "value": null}]}]}'
    )
    assert RCAResult.model_validate_json(doc).hypotheses[0].root_service == "inventory"


def test_type_lists_become_any_of() -> None:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "window_s": {"type": ["integer", "null"], "description": "seconds"},
            "level": {"type": ["string", "null"], "enum": ["ERROR", "WARN", None]},
            "one": {"type": ["string"]},
        },
        "required": ["window_s", "level", "one"],
        "additionalProperties": False,
    }
    props = strict_schema(schema)["properties"]
    assert props["window_s"] == {
        "anyOf": [{"type": "integer"}, {"type": "null"}],
        "description": "seconds",
    }
    assert props["level"] == {
        "anyOf": [{"type": "string", "enum": ["ERROR", "WARN"]}, {"type": "null"}]
    }
    assert props["one"] == {"type": "string"}


def test_tool_schema_optional_ref_one_of_and_formats() -> None:
    schema: dict[str, Any] = {
        "type": "object",
        "title": "Args",
        "properties": {
            "service": {"type": "string", "minLength": 1, "pattern": "^[a-z]+$"},
            "window_s": {"type": "integer", "minimum": 1, "maximum": 3600, "default": 300},
            "level": {"type": "string", "enum": ["ERROR", "WARN"], "default": None},
            "since": {"type": "string", "format": "date-time"},
            "host": {"type": "string", "format": "made-up-format"},
            "target": {"$ref": "#/$defs/Target", "default": None},
            "kind": {"oneOf": [{"type": "string"}, {"type": "integer"}]},
            "extra": {"type": "object", "additionalProperties": {"type": "string"}},
        },
        "required": ["service"],
        "$defs": {"Target": {"type": "object", "properties": {"name": {"type": "string"}}}},
    }
    out = strict_schema(schema)
    props = out["properties"]
    assert props["service"] == {"type": "string"}
    assert props["window_s"] == {"type": "integer"}  # non-None default: required, not nullable
    assert props["level"] == {
        "anyOf": [{"type": "string", "enum": ["ERROR", "WARN"]}, {"type": "null"}]
    }
    assert props["since"] == {"type": "string", "format": "date-time"}
    assert props["host"] == {"type": "string"}
    assert props["target"] == {"anyOf": [{"$ref": "#/$defs/Target"}, {"type": "null"}]}
    assert props["kind"] == {"anyOf": [{"type": "string"}, {"type": "integer"}]}
    assert props["extra"]["additionalProperties"] is False
    assert out["$defs"]["Target"]["additionalProperties"] is False
    assert out["$defs"]["Target"]["required"] == ["name"]
    assert sorted(out["required"]) == sorted(props)
