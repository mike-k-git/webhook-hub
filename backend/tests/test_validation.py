from collections.abc import Generator
from typing import cast

import pytest
from fastapi import status
from httpx import AsyncClient
from pydantic import JsonValue

from app.main import app

DEEP = b'{"a": ' + b"[" * 5_000 + b"]" * 5_000 + b"}"


@pytest.mark.parametrize(
    ("raw", "loc", "content_type"),
    [
        (
            b'{"source_id":"\\ud800","destination_id":"28bc0634-77bf-4b77-a273-5430e2bab891"}',
            ["body", "source_id"],
            "application/json",
        ),
        (b'{"x":"\\ud800"}', ["body", "source_id"], "application/json"),
        (
            b'{"source_id":NaN,"destination_id":"28bc0634-77bf-4b77-a273-5430e2bab891"}',
            ["body", "source_id"],
            "application/json",
        ),
        (b"\xff", ["body"], "text/plain"),
        (DEEP, ["body", "source_id"], "application/json"),
    ],
    ids=[
        "a surrogate in the field",
        "a surrogate beside the failure",
        "NaN in the field",
        "a byte that is not UTF-8",
        "5,000 nested lists",
    ],
)
async def test_422_does_not_copy_input(
    client: AsyncClient, raw: bytes, loc: list[str], content_type: str
):
    headers = {"Content-Type": content_type}
    r = await client.post("/routes", content=raw, headers=headers)
    assert r.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    detail = _obj(cast(JsonValue, r.json()))["detail"]
    assert isinstance(detail, list)
    assert _obj(detail[0])["loc"] == loc
    validation_error = _obj(
        _obj(_obj(_obj(cast(Schema, app.openapi()))["components"])["schemas"])[
            "ValidationError"
        ]
    )
    assert isinstance(validation_error["required"], list)
    for error in detail:
        error = _obj(error)
        assert "input" not in error
        assert set(validation_error["required"]) <= set(error)
        assert set(error) <= set(_obj(validation_error["properties"]))


type Schema = dict[str, JsonValue]


def _obj(value: JsonValue) -> Schema:
    assert isinstance(value, dict)
    return value


def _inputs(doc: Schema) -> Generator[tuple[str, Schema]]:
    components = _obj(doc["components"])
    schemas = _obj(components["schemas"])
    for item in _obj(doc["paths"]).values():
        for operation in _obj(item).values():
            operation = _obj(operation)
            parameters = operation.get("parameters", [])
            assert isinstance(parameters, list)
            for parameter in parameters:
                parameter = _obj(parameter)
                name = parameter["name"]
                assert isinstance(name, str)
                yield name, _obj(parameter["schema"])
            if "requestBody" in operation:
                request_body = _obj(operation["requestBody"])
                content = _obj(request_body["content"])
                content_type = _obj(content["application/json"])
                schema = _obj(content_type["schema"])
                ref = schema["$ref"]
                assert isinstance(ref, str)
                name = ref.rsplit("/", 1)[-1]
                component_schema = _obj(schemas[name])
                props = component_schema["properties"]
                assert isinstance(props, dict)
                for prop_name, schema in props.items():
                    yield prop_name, _obj(schema)


def _variants(schema: Schema) -> list[Schema]:
    members = schema.get("anyOf", [schema])
    assert isinstance(members, list)
    return [_obj(member) for member in members]


def test_each_string_input_holds_the_pattern():
    doc = cast(Schema, app.openapi())
    strings = [
        (name, schema)
        for name, schema in _inputs(doc)
        if any(
            variant.get("type") == "string"
            and variant.get("format") is None
            and variant.get("enum") is None
            for variant in _variants(schema)
        )
    ]
    exempt = {"x-webhook-signature", "idempotency-key", "cursor"}
    missing = [
        name
        for name, schema in strings
        if name not in exempt
        and not any("pattern" in variant for variant in _variants(schema))
    ]
    assert missing == []
    assert exempt <= {name for name, _ in strings}


def test_each_integer_parameter_holds_a_minimum():
    doc = cast(Schema, app.openapi())
    integers = [
        (name, schema)
        for name, schema in _inputs(doc)
        if any(variant.get("type") == "integer" for variant in _variants(schema))
    ]
    missing = [
        name
        for name, schema in integers
        if not any("minimum" in variant for variant in _variants(schema))
    ]
    assert missing == []
    assert len(integers) > 0
