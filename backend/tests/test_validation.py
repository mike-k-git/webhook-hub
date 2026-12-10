import pytest
from httpx import AsyncClient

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
    assert r.status_code == 422
    detail = r.json()["detail"]
    assert detail[0]["loc"] == loc
    schema = app.openapi()["components"]["schemas"]["ValidationError"]
    for error in detail:
        assert "input" not in error
        assert set(schema["required"]) <= set(error)
        assert set(error) <= set(schema["properties"])
