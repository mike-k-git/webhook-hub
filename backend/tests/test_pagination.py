import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.pagination import CursorError, decode_cursor, encode_cursor

RECEIVED_AT = datetime(2026, 12, 6, 12, 0, 5, tzinfo=timezone.utc)
EVENT_ID = uuid.UUID("e43109e8-dc22-4d3d-94fd-a9d116120475")
TOKEN = encode_cursor(RECEIVED_AT, EVENT_ID)


def test_cursor_round_trip():
    ts = datetime.now(timezone.utc)
    id = uuid.uuid4()
    assert decode_cursor(encode_cursor(ts, id)) == (ts, id)


def test_decode_empty_string():
    with pytest.raises(CursorError):
        _ = decode_cursor("")


def test_decode_invalid_base64():
    with pytest.raises(CursorError):
        _ = decode_cursor(
            "2019-05-18T15:17:08.132263+00:00%|e43109e8-dc22-4d3d-94fd-a9d116120475"
        )


def test_decode_no_separator():
    with pytest.raises(CursorError):
        _ = decode_cursor(
            "2019-05-18T15:17:08.132263+00:00e43109e8-dc22-4d3d-94fd-a9d116120475"
        )


def test_decode_invalid_character():
    with pytest.raises(CursorError):
        _ = decode_cursor(TOKEN[:8] + "!" + TOKEN[8:])


def test_decode_missing_padding():
    with pytest.raises(CursorError):
        _ = decode_cursor(TOKEN.rstrip("="))


def test_decode_standard_alphabet():
    with pytest.raises(CursorError):
        _ = decode_cursor("+" + TOKEN[1:])


@pytest.mark.parametrize(
    "ts",
    [
        datetime(1, 1, 1, tzinfo=timezone(timedelta(hours=23, minutes=59))),
        datetime(
            9999, 12, 31, 23, 59, 59, tzinfo=timezone(-timedelta(hours=23, minutes=59))
        ),
    ],
    ids=["year 1 +23:59", "year 9999 -23:59"],
)
def test_decode_timestamp_outside_utc_range(ts: datetime):
    with pytest.raises(CursorError):
        _ = decode_cursor(encode_cursor(ts, EVENT_ID))


def test_decode_timestamp_without_offset():
    with pytest.raises(CursorError):
        _ = decode_cursor(encode_cursor(datetime(2026, 1, 1), EVENT_ID))
