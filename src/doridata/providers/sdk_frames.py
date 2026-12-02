"""Read optional vendor modules and replay their tabular snapshots."""

from __future__ import annotations

import importlib
import json
from collections.abc import Iterator
from datetime import date, datetime

from ..model import SourceError, day
from ..quota import CHINA


def module(name: str, hint: str):
    try:
        return importlib.import_module(name)
    except (ImportError, OSError):
        raise SourceError("unsupported", hint) from None


def session_date(value: object) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value)
    if len(text) == 13 and text.isdigit():
        return datetime.fromtimestamp(int(text) / 1000, CHINA).date()
    if " " in text or "T" in text:
        return datetime.fromisoformat(text).date()
    return day(text)


def _encode(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str).encode()


def _rows(payload: bytes) -> Iterator[tuple[object, dict]]:
    table = json.loads(payload)
    for index, cells in zip(table["index"], table["data"], strict=True):
        yield index, dict(zip(table["columns"], cells, strict=True))
