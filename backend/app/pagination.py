import base64
import re
import uuid
from datetime import UTC, datetime


class CursorError(Exception):
    pass


def encode_cursor(received_at: datetime, event_id: uuid.UUID) -> str:
    return base64.urlsafe_b64encode(
        f"{received_at.isoformat()}|{event_id}".encode()
    ).decode()


def decode_cursor(token: str) -> tuple[datetime, uuid.UUID]:
    if not re.fullmatch("[A-Za-z0-9_-]*={0,2}", token):
        raise CursorError
    try:
        raw = base64.b64decode(token, altchars=b"-_", validate=True).decode()
        ts_str, id_str = raw.split("|", 1)
        ts = datetime.fromisoformat(ts_str)
        if ts.utcoffset() is None:
            raise CursorError
        cursor_ts, cursor_id = (
            ts.astimezone(UTC),
            uuid.UUID(id_str),
        )
    except (ValueError, OverflowError) as exc:
        raise CursorError from exc
    return cursor_ts, cursor_id
