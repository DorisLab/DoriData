"""Read user-owned TongdaXin vipdoc daily files without a running terminal."""

from __future__ import annotations

import os
import struct
from decimal import Decimal
from pathlib import Path
from typing import Literal

from ...model import Bar, Basis, Query, SourceError, day
from ...source import Capture

_RECORD = struct.Struct("<IIIIIfII")


def native_day_records(body: bytes):
    if len(body) % _RECORD.size:
        raise SourceError("invalid", "Truncated TongdaXin daily file")
    return _RECORD.iter_unpack(body)


class TongdaXin:
    name, origin = "tdx", "tdx"
    basis: Basis = "unadjusted"

    def __init__(
        self,
        vipdoc: str | Path | None = None,
        *,
        etf_price_divisor: int | None = None,
        etf_volume_unit: Literal["shares", "lots"] | None = None,
    ):
        if etf_price_divisor not in (None, 100, 1000):
            raise ValueError("Expected an ETF price divisor of 100 or 1000")
        if etf_volume_unit not in (None, "shares", "lots"):
            raise ValueError("Unknown ETF volume convention")
        self.vipdoc = vipdoc
        self.etf_price_divisor = etf_price_divisor
        self.etf_volume_unit = etf_volume_unit

    def replay_options(self) -> dict:
        return {"etf_price_divisor": self.etf_price_divisor, "etf_volume_unit": self.etf_volume_unit}

    def read(self, query: Query, capture: Capture) -> list[Bar]:
        root = self.vipdoc or os.environ.get("DORIDATA_TDX_VIPDOC")
        if not root and not capture.replaying:
            raise SourceError("unsupported", "Set DORIDATA_TDX_VIPDOC to your vipdoc directory")
        if query.asset == "etf" and self.etf_price_divisor is None:
            raise SourceError("unsupported", "Set the confirmed ETF price divisor for your daily files")

        def read_file() -> bytes:
            path = Path(root) / query.market.lower() / "lday" / (query.prefixed + ".day")
            if not path.is_file():
                raise SourceError("unavailable", "The requested daily file is absent from vipdoc")
            return path.read_bytes()

        body = capture.payload("tdx-day-file", read_file)
        price_divisor = Decimal(100 if query.asset == "stock" else self.etf_price_divisor)
        bars = []
        for stamp, opening, high, low, close, amount, raw_volume, _ in native_day_records(body):
            session = day(str(stamp))
            if query.start <= session <= query.end:
                volume = raw_volume if query.asset == "stock" or self.etf_volume_unit else None
                factor = 100 if query.asset == "etf" and self.etf_volume_unit == "lots" else 1
                bars.append(
                    Bar.parse(
                        session,
                        opening / price_divisor,
                        high / price_divisor,
                        low / price_divisor,
                        close / price_divisor,
                        volume,
                        volume_scale=factor,
                        amount=amount,
                    )
                )
        return bars
