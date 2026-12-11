"""Read one named source without routing configuration or an evidence database."""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import get_args

from .config.profile import Profile
from .contracts.records import DataAttempt, DataQuery, Fact
from .model import Asset, Basis, Query
from .providers.qmt.minute import timestamp
from .providers.registry import ProviderRegistry
from .providers.tdx.daily import native_day_records
from .runtime import ConfiguredClient
from .source import Artifact


@dataclass(frozen=True)
class NativePage:
    """The original HTTP parser bytes, SDK snapshot or local file delivered for one page."""

    page: int
    artifact: Artifact
    body: bytes = field(repr=False)
    decoder: Callable[[bytes], Iterable[object]] | None = field(default=None, repr=False, compare=False)

    @property
    def records(self) -> tuple:
        """Expose source rows in original units. The body also survives malformed schemas."""
        if self.decoder is not None:
            return tuple(self.decoder(self.body))
        source, kind = self.artifact.provider, self.artifact.kind
        if kind == "tdx-day-file":
            return tuple(native_day_records(self.body))
        data = json.loads(self.body, parse_float=Decimal)
        if kind in {"sdk-frame", "sdk-minute-frame"}:
            return tuple(
                {"index": idx, **dict(zip(data["columns"], cells, strict=True))}
                for idx, cells in zip(data["index"], data["data"], strict=True)
            )
        if kind in {"sdk-rows", "sdk-event-rows"}:
            return tuple(dict(zip(data["fields"], row, strict=True)) for row in data["rows"])
        if source == "tushare":
            table = data.get("data") or {}
            return tuple(dict(zip(table["fields"], row, strict=True)) for row in table.get("items", ()))
        if source == "sina":
            return tuple(data or ())
        if source == "nasdaq":
            if "aaData" in data:
                return tuple(data["aaData"])
            return tuple(data["data"]["tradesTable"]["rows"])
        if source == "tencent":
            code, market = self.artifact.symbol.lower().split(".")
            series = (data.get("data") or {}).get(market + code) or {}
            return tuple(series.get("day") or series.get("qfqday") or series.get("hfqday") or ())
        if source == "eastmoney":
            return tuple((data.get("data") or {}).get("klines") or ())
        if source == "yahoo":
            rows = []
            for series in data["chart"].get("result") or ():
                quotes = series["indicators"]["quote"][0]
                for idx, quote_time in enumerate(series.get("timestamp") or ()):
                    rows.append(
                        {"timestamp": quote_time, **{key: values[idx] for key, values in quotes.items()}}
                    )
            return tuple(rows)
        raise ValueError(f"No record decoder for {source}/{kind}; original bytes are available in body")


@dataclass(frozen=True)
class ReadResult:
    source: str
    dataset: str
    status: str
    rows: tuple[Fact, ...]
    attempts: tuple[DataAttempt, ...]
    raw_pages: tuple[NativePage, ...]
    run_id: str

    @property
    def raw_records(self) -> tuple:
        return tuple(row for page in self.raw_pages for row in page.records)


def read(
    dataset: str,
    *,
    source: str,
    symbol: str | None = None,
    start: str | date | None = None,
    end: str | date | None = None,
    report_period: str | date | None = None,
    fields: Sequence[str] = (),
    include_raw: bool = False,
    expected_sessions: Sequence[str | date] | None = None,
    basis: Basis | None = None,
    profile: Profile | None = None,
    registry: ProviderRegistry | None = None,
) -> ReadResult:
    """Read a registered product from exactly one channel, with optional same-call native pages."""
    return _read(
        dataset,
        source=source,
        symbol=symbol,
        start=start,
        end=end,
        report_period=report_period,
        fields=fields,
        include_raw=include_raw,
        expected_sessions=expected_sessions,
        basis=basis,
        profile=profile,
        env=os.environ,
        registry=registry,
    )


def single_source_profile(source, env):
    provider_settings = {}
    if source == "tushare":
        ts = {"points": int(env.get("TUSHARE_POINTS", "120"))}
        if env.get("TUSHARE_ENDPOINTS"):
            ts["endpoints"] = tuple(
                name.strip() for name in env["TUSHARE_ENDPOINTS"].split(",") if name.strip()
            )
        provider_settings["tushare"] = ts
    elif source == "fuyao":
        # This explicit source selection can report a missing credential without a live call.
        provider_settings["fuyao"] = {"enabled": None}
    return Profile.model_validate({"providers": provider_settings})


def _read(
    dataset,
    *,
    source,
    symbol,
    start=None,
    end=None,
    report_period=None,
    fields=(),
    include_raw=False,
    expected_sessions=None,
    basis=None,
    profile=None,
    env,
    **client_options,
):
    parts = dataset.split(".")
    if len(parts) != 3 or not parts[2] or parts[1] not in get_args(Asset):
        raise ValueError("Expected a registered dataset with region, asset and product")
    if symbol is None:
        if parts[1] != "directory":
            raise ValueError("Supply the instrument symbol")
        symbol = parts[0].upper()
    if isinstance(fields, str) or isinstance(expected_sessions, str):
        raise ValueError("Fields and expected sessions must be sequences")
    if report_period is not None:
        if parts[2] != "financials" or start is not None or end is not None:
            raise ValueError("A financial report period replaces the date range")
        start = end = report_period
    if start is None or end is None:
        raise ValueError("Supply start and end, or a financial report_period")
    if profile is None:
        profile = single_source_profile(source, env)
    elif profile.datasets or profile.scopes:
        raise ValueError(
            "For governed selection use ConfiguredClient.collect; read accepts provider settings only"
        )
    raw = []

    def keep(artifact, body):
        if artifact.kind in decoders or artifact.kind in {
            "http-response",
            "redacted-http-response",
            "sdk-frame",
            "sdk-minute-frame",
            "sdk-rows",
            "sdk-event-rows",
            "tdx-day-file",
        }:
            raw.append(NativePage(len(raw) + 1, artifact, body, decoders.get(artifact.kind)))

    client = ConfiguredClient(profile, env=env, evidence=keep if include_raw else None, **client_options)
    spec = client.planner.resolve(source, dataset)
    if spec is None or source != spec[0]:
        raise ValueError(f"No registered {dataset} product for {source}")
    decoders = client.registry.get(source).native_decoders
    first = last = None
    if parts[2] == "minute":
        first = (
            timestamp(start)
            if isinstance(start, datetime) or isinstance(start, str) and len(start) > 10
            else None
        )
        last = (
            timestamp(end) if isinstance(end, datetime) or isinstance(end, str) and len(end) > 10 else None
        )
        if first and last and first > last:
            raise ValueError("Minute bounds must be ordered")
        start, end = first.date() if first else start, last.date() if last else end
    query = Query.daily(
        symbol,
        start,
        end,
        asset=parts[1],
        expected_sessions=expected_sessions,
        basis=basis
        or (
            "yahoo_native" if source == "yahoo" and parts[1] not in ("rate", "directory") else "unadjusted"
        ),
    )
    if report_period is not None and (query.start.month, query.start.day) not in (
        (3, 31),
        (6, 30),
        (9, 30),
        (12, 31),
    ):
        raise ValueError("Expected a quarter-end report period")
    request = DataQuery(query, dataset, tuple(fields))
    result = client._collect(request, sources=(source,), single_source_read=True)
    status = result.status
    if status == "no_candidate" and result.attempts:
        status = result.attempts[-1].status
    if (
        status == "incomplete"
        and not result.rows
        and any(
            a.message in {"No bars returned in the requested range", "Source returned no observations"}
            for a in result.attempts
        )
        and expected_sessions is None
    ):
        status = "observed_empty"
    rows = result.rows
    if first or last:
        rows = tuple(
            row
            for row in rows
            if (not first or timestamp(row.key[1]) >= first) and (not last or timestamp(row.key[1]) <= last)
        )
        if not rows and status == "ok":
            status = "observed_empty"
    return ReadResult(source, dataset, status, rows, result.attempts, tuple(raw), result.run_id)
