"""The same configuration model drives Python, TOML, and the host control plane."""

from __future__ import annotations

import hashlib
import json
import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal, Self

import tomli_w
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from ..model import ASIAN_INDEX_MARKETS, Query
from ..providers.fuyao.api import API_KEY_ENV as FUYAO_API_KEY_ENV
from ..quota import Budget

EnvRef = Annotated[
    str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$", json_schema_extra={"sensitive": "reference"})
]
SourceName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)?$")]


@dataclass(frozen=True)
class ConfigIssue:
    path: tuple[str | int, ...]
    code: str
    message: str


class ConfigurationError(ValueError):
    def __init__(self, issues: tuple[ConfigIssue, ...]):
        self.issues = issues
        super().__init__(", ".join(".".join(map(str, i.path)) + " (" + i.code + ")" for i in issues))


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class ProviderSettings(Settings):
    enabled: bool | None = Field(
        None,
        strict=True,
        description="True requires usable configuration, false disables, omitted permits discovery.",
    )


class TushareSettings(ProviderSettings):
    token_env: EnvRef = "TUSHARE_TOKEN"
    points: int = Field(120, ge=0, strict=True, description="Declared Tushare points.")
    endpoints: tuple[str, ...] | None = Field(None, description="Explicit interface entitlements.")
    budgets: dict[str, Budget] = Field(default_factory=dict)
    account_budget: Budget | None = None
    expires_on: date | None = None
    max_wait: float = Field(
        0, ge=0, allow_inf_nan=False, description="Maximum local quota wait in seconds."
    )


class FuyaoSettings(ProviderSettings):
    enabled: bool | None = Field(False, strict=True, description="Enable this opt-in account source.")
    api_key_env: EnvRef = FUYAO_API_KEY_ENV
    account_budget: Budget | None = None
    max_wait: float = Field(
        0, ge=0, allow_inf_nan=False, description="Maximum local quota wait in seconds."
    )


class QmtSettings(ProviderSettings):
    download: bool = Field(
        False, strict=True, description="Request terminal history before reading local bars."
    )


class TdxSettings(ProviderSettings):
    vipdoc: str | None = None
    vipdoc_env: EnvRef = "DORIDATA_TDX_VIPDOC"
    etf_price_divisor: Literal[100, 1000] | None = None
    etf_volume_unit: Literal["shares", "lots"] | None = None


class Providers(Settings):
    tushare: TushareSettings = Field(default_factory=TushareSettings)
    fuyao: FuyaoSettings = Field(default_factory=FuyaoSettings)
    qmt: QmtSettings = Field(default_factory=QmtSettings)
    tdx: TdxSettings = Field(default_factory=TdxSettings)
    baostock: ProviderSettings = Field(default_factory=ProviderSettings)
    sina: ProviderSettings = Field(default_factory=ProviderSettings)
    tencent: ProviderSettings = Field(default_factory=ProviderSettings)
    eastmoney: ProviderSettings = Field(default_factory=ProviderSettings)
    akshare: ProviderSettings = Field(default_factory=ProviderSettings)
    yahoo: ProviderSettings = Field(default_factory=ProviderSettings)
    nasdaq: ProviderSettings = Field(default_factory=ProviderSettings)


class WindowRule(Settings):
    primary: SourceName
    fallback: tuple[SourceName, ...] = ()
    compare: tuple[SourceName, ...] = ()
    unavailable_only: tuple[SourceName, ...] = ()
    price_tolerance: Decimal = Field(Decimal("0.000001"), ge=0, allow_inf_nan=False)
    volume_tolerance: int | None = Field(None, ge=0, strict=True)
    selection: Literal["whole_window", "per_session"] = "whole_window"

    @model_validator(mode="after")
    def unique_sources(self) -> Self:
        if len(set((self.primary, *self.fallback))) != 1 + len(self.fallback) or len(
            set(self.compare)
        ) != len(self.compare):
            raise ValueError("Duplicate route")
        if not set(self.unavailable_only).issubset(self.fallback):
            raise ValueError("Restricted backups must appear in fallback")
        return self


class FieldRule(Settings):
    sources: tuple[SourceName, ...] = Field(min_length=1)
    fill: Literal["missing_only"] = "missing_only"
    comparability: str | None = Field(
        None,
        min_length=1,
        description="Evidence for equal session, units and turnover scope across products.",
    )

    @field_validator("sources")
    @classmethod
    def distinct(cls, value):
        if len(set(value)) != len(value):
            raise ValueError("Repeated field source")
        return value


class DatasetRules(Settings):
    route: WindowRule | None = None
    groups: dict[Literal["ohlc"], WindowRule] = Field(default_factory=dict)
    fields: dict[str, FieldRule] = Field(default_factory=dict)


class Scope(Settings):
    dataset: str
    market: str | None = Field(None, pattern=r"^(?:[A-Z]{2}|CSI)$")
    start: date | None = None
    end: date | None = None
    rule: WindowRule

    @model_validator(mode="after")
    def ordered(self) -> Self:
        if self.market:
            region, _, product = self.dataset.partition(".")
            if product.startswith(("rate.", "directory.", "future.")):
                if region != self.market.lower() or len(self.market) != 2:
                    raise ValueError("Product market must match the two-letter dataset region")
            elif self.market in ASIAN_INDEX_MARKETS:
                if self.market.lower() != region or not product.startswith("index."):
                    raise ValueError("Asian index market must match the dataset region")
            elif self.market not in ("SH", "SZ", "BJ", "US") and not (
                self.market in ("CSI", "SI") and region == "cn" and product.startswith("index.")
            ):
                raise ValueError("Market does not apply to this dataset")
        if self.start and self.end and self.start > self.end:
            raise ValueError("Inverted range")
        return self

    def matches(self, dataset: str, query: Query) -> bool:
        return (
            dataset == self.dataset
            and self.market in (None, query.market)
            and (not self.start or self.start <= query.start)
            and (not self.end or query.end <= self.end)
        )


class Runtime(Settings):
    timeout: float = Field(12, gt=0, allow_inf_nan=False, description="HTTP per-stage timeout in seconds.")
    attempts: int = Field(
        2, ge=1, le=5, strict=True, description="Maximum physical attempts for an idempotent read."
    )
    concurrency: int = Field(
        4, ge=1, le=256, strict=True, description="Maximum simultaneously active independent queries."
    )


class Profile(Settings):
    providers: Providers = Field(default_factory=Providers)
    datasets: dict[str, DatasetRules] = Field(default_factory=dict)
    scopes: tuple[Scope, ...] = ()
    runtime: Runtime = Field(default_factory=Runtime)

    @model_validator(mode="after")
    def compatible_scopes(self) -> Self:
        for index, rule in enumerate(self.scopes):
            for other in self.scopes[:index]:
                if (
                    rule.dataset == other.dataset
                    and rule.market == other.market
                    and max(rule.start or date.min, other.start or date.min)
                    <= min(rule.end or date.max, other.end or date.max)
                    and rule.rule != other.rule
                ):
                    raise ValueError("Contradictory overlapping scopes")
        return self

    @property
    def revision(self) -> str:
        values = self.model_dump(mode="json")
        # Keep older profile IDs when an added provider has no override.
        if self.providers.nasdaq.enabled is None:
            del values["providers"]["nasdaq"]
        if self.providers.fuyao == FuyaoSettings():
            del values["providers"]["fuyao"]
        raw = json.dumps(values, sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(raw).hexdigest()

    def window_rule(self, dataset: str, query: Query) -> WindowRule | None:
        hits = [s for s in self.scopes if s.matches(dataset, query)]
        if hits:
            return max(hits, key=lambda s: s.market is not None).rule
        configured = self.datasets.get(dataset, DatasetRules())
        return configured.groups.get("ohlc") or configured.route

    def missing(self, env: Mapping[str, str] | None = None) -> tuple[ConfigIssue, ...]:
        env = os.environ if env is None else env
        issues = []
        ts, tdx = self.providers.tushare, self.providers.tdx
        if ts.enabled and not env.get(ts.token_env):
            issues.append(
                ConfigIssue(
                    ("providers", "tushare", "token_env"),
                    "missing_credential",
                    "Credential reference is unset",
                )
            )
        fuyao = self.providers.fuyao
        if fuyao.enabled and not env.get(fuyao.api_key_env, "").strip():
            issues.append(
                ConfigIssue(
                    ("providers", "fuyao", "api_key_env"),
                    "missing_credential",
                    "Fuyao credential reference is unset",
                )
            )
        if tdx.enabled and not (tdx.vipdoc or env.get(tdx.vipdoc_env)):
            issues.append(
                ConfigIssue(
                    ("providers", "tdx", "vipdoc"),
                    "missing_directory",
                    "Configure vipdoc or its environment reference",
                )
            )
        return tuple(issues)


class Configuration(Settings):
    profiles: dict[str, Profile] = Field(min_length=1)

    @classmethod
    def parse(cls, data: str) -> Self:
        try:
            return cls.model_validate(tomllib.loads(data))
        except tomllib.TOMLDecodeError:
            raise ConfigurationError((ConfigIssue((), "invalid_toml", "Invalid TOML syntax"),)) from None
        except ValidationError as exc:
            issues = tuple(
                ConfigIssue(tuple(e["loc"]), "invalid_" + e["type"], "Invalid configuration value")
                for e in exc.errors(include_input=False, include_context=False, include_url=False)
            )
            raise ConfigurationError(issues) from None

    @classmethod
    def load(cls, path: str | Path) -> Self:
        return cls.parse(Path(path).read_text(encoding="utf-8-sig"))

    def to_toml(self) -> str:
        return tomli_w.dumps(self.model_dump(mode="json", exclude_none=True))
