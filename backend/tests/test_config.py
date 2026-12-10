import pytest
from fastapi import status
from httpx import AsyncClient


@pytest.mark.parametrize(
    ("path", "body", "field"),
    [
        ("/sources", {"name": "a" * 256, "signing_secret": "sec"}, "name"),
        ("/sources", {"name": "a\x00b", "signing_secret": "sec"}, "name"),
        ("/sources", {"name": "name", "signing_secret": "s\x00"}, "signing_secret"),
        ("/destinations", {"name": "a" * 256, "url": "http://t.test/"}, "name"),
        ("/destinations", {"name": "a\x00b", "url": "http://t.test/"}, "name"),
        ("/destinations", {"name": "name", "url": "http://t.test/\x00"}, "url"),
        (
            "/destinations",
            {"name": "name", "signing_secret": "s\x00", "url": "http://t.test/"},
            "signing_secret",
        ),
    ],
    ids=[
        "source name 256",
        "source name NUL",
        "source secret NUL",
        "destination name 256",
        "destination name NUL",
        "destination url NUL",
        "destination secret NUL",
    ],
)
async def test_create_rejects_string(
    client: AsyncClient, path: str, body: dict[str, str], field: str
):
    r = await client.post(path, json=body)
    assert r.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert r.json()["detail"][0]["loc"] == ["body", field]
    assert (await client.get(path)).json() == []


@pytest.mark.parametrize(
    ("path", "raw", "field"),
    [
        ("/sources", b'{"name": "\\ud800","signing_secret": "sec"}', "name"),
        ("/sources", b'{"name": "name","signing_secret": "\\ud800"}', "signing_secret"),
        (
            "/destinations",
            b'{"name": "name","signing_secret":"\\ud800","url":"http://t.test/"}',
            "signing_secret",
        ),
        (
            "/destinations",
            b'{"name": "name","signing_secret":"sec","url":"\\ud800"}',
            "url",
        ),
        (
            "/destinations",
            b'{"name": "\\ud800","signing_secret":"sec","url":"http://t.test/"}',
            "name",
        ),
    ],
    ids=[
        "surrogate in source name",
        "surrogate in source signing_secret",
        "surrogate in destination signing_secret",
        "surrogate in destination url",
        "surrogate in destination name",
    ],
)
async def test_create_rejects_surrogate(
    client: AsyncClient, path: str, raw: bytes, field: str
):
    r = await client.post(
        path, content=raw, headers={"Content-Type": "application/json"}
    )
    assert r.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert r.json()["detail"][0]["loc"] == ["body", field]
    assert (await client.get(path)).json() == []


@pytest.mark.parametrize(
    ("path", "name"),
    [
        ("/sources", "a" * 255),
        ("/sources", "é" * 255),
        ("/destinations", "a" * 255),
    ],
    ids=["name a sources", "name é sources", "name a destinations"],
)
async def test_create_accepts_name_at_max_length(
    client: AsyncClient, path: str, name: str
):
    r = await client.post(
        path, json={"name": name, "signing_secret": "sec", "url": "http://t.test/"}
    )
    assert r.status_code == status.HTTP_201_CREATED
