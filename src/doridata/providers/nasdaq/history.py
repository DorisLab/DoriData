"""Nasdaq history request boundaries and strict decoding of the original response."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ...transport.http import Request

QUOTE_ROOT = "https://api.nasdaq.com/api/quote"
GIW_HISTORY = "https://indexes.nasdaq.com/Index/HistoryData"
QUOTE_LIMIT = 5000


class HistoryProduct(StrEnum):
    QUOTE_ETF = "quote_etf"
    QUOTE_INDEX = "quote_index"
    GIW = "giw"


class OfficialBar(BaseModel):
    """Vendor price units. GIW publishes HLC only."""

    model_config = ConfigDict(frozen=True)
    market_date: date
    close: float = Field(gt=0, allow_inf_nan=False)
    high: float = Field(gt=0, allow_inf_nan=False)
    low: float = Field(gt=0, allow_inf_nan=False)
    open: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    volume: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class ETFRow(BaseModel):
    date: str
    close: float
    open: float
    high: float
    low: float
    volume: float | None = None

    @field_validator("close", "open", "high", "low", "volume", mode="before")
    @classmethod
    def parse_number(cls, value: object) -> object:
        if isinstance(value, str):
            return None if value in {"", "--", "N/A"} else value.replace(",", "").replace("$", "").strip()
        return value


class ETFTable(BaseModel):
    rows: list[ETFRow]


class ETFData(BaseModel):
    symbol: str
    totalRecords: int
    tradesTable: ETFTable


class ETFResponse(BaseModel):
    data: ETFData


class IndexRow(BaseModel):
    TimeStamp: str
    TradeDate: str | None = None
    Value: float
    High: float
    Low: float


class IndexResponse(BaseModel):
    iTotalRecords: int
    aaData: list[IndexRow]


def giw_session(value: str, trade_date: str | None = None) -> date:
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}T00:00:00", value):
        if trade_date != value:
            raise ValueError("Nasdaq ISO日期标签缺少一致的TradeDate")
        return date.fromisoformat(value[:10])
    match = re.fullmatch(r"/Date\((\d+)\)/", value)
    if match is None:
        raise ValueError("Nasdaq 指数历史日期格式改变")
    return datetime.fromtimestamp(int(match[1]) / 1000, tz=ZoneInfo("America/New_York")).date()


@dataclass(frozen=True)
class HistoryQuery:
    """One named Nasdaq product, with inclusive trading-date bounds for every product."""

    product: HistoryProduct
    symbol: str
    start: date
    end: date

    def __post_init__(self):
        if not isinstance(self.product, HistoryProduct) or not re.fullmatch(
            r"[A-Z][A-Z0-9.-]{0,14}", self.symbol
        ):
            raise ValueError("Expected a Nasdaq product and its native ticker")
        if type(self.start) is not date or type(self.end) is not date or self.end < self.start:
            raise ValueError("Expected inclusive, ordered session dates")

    def request(self) -> Request:
        if self.product == HistoryProduct.GIW:
            return Request(
                GIW_HISTORY,
                form={
                    "id": self.symbol,
                    "startDate": self.start.isoformat(),
                    "endDate": self.end.isoformat(),
                    "timeOfDay": "EOD",
                },
                headers={"Referer": f"https://indexes.nasdaq.com/Index/History/{self.symbol}"},
                idempotent=True,
            )
        index = self.product == HistoryProduct.QUOTE_INDEX
        end = self.end + timedelta(days=1) if index else self.end
        return Request(
            f"{QUOTE_ROOT}/{self.symbol}/historical",
            params={
                "assetclass": "index" if index else "etf",
                "fromdate": self.start.isoformat(),
                "todate": end.isoformat(),
                "limit": QUOTE_LIMIT,
            },
        )

    def parse(self, body: bytes | dict) -> tuple[OfficialBar, ...]:
        """Parse archived bytes or a decoded HTTP response, retaining the original order."""
        if self.product == HistoryProduct.GIW:
            table = (
                IndexResponse.model_validate_json(body)
                if isinstance(body, bytes)
                else IndexResponse.model_validate(body)
            )
            if table.iTotalRecords != len(table.aaData):
                raise ValueError("Nasdaq 指数历史记录数量不完整")
            bars = tuple(
                OfficialBar(
                    market_date=giw_session(row.TimeStamp, row.TradeDate),
                    close=row.Value,
                    high=row.High,
                    low=row.Low,
                )
                for row in table.aaData
            )
        else:
            table = (
                ETFResponse.model_validate_json(body)
                if isinstance(body, bytes)
                else ETFResponse.model_validate(body)
            )
            data = table.data
            if data.symbol != self.symbol or data.totalRecords != len(data.tradesTable.rows):
                raise ValueError("Nasdaq ETF 返回标的错误或历史分页不完整")
            bars = tuple(
                OfficialBar(
                    market_date=datetime.strptime(row.date, "%m/%d/%Y").date(),
                    close=row.close,
                    high=row.high,
                    low=row.low,
                    open=row.open,
                    volume=row.volume,
                )
                for row in data.tradesTable.rows
            )
        if len({bar.market_date for bar in bars}) != len(bars):
            raise ValueError("Nasdaq 官方历史返回重复交易日")
        for bar in bars:
            if (
                not self.start <= bar.market_date <= self.end
                or not bar.low <= bar.close <= bar.high
                or (bar.open is not None and not bar.low <= bar.open <= bar.high)
            ):
                raise ValueError("Nasdaq 官方历史日期或价格范围无效")
        return bars
