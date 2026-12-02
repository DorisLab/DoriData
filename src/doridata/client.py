"""Select whole-source windows and expose the evidence behind each decision."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from .model import Bar, Query, SourceError, number
from .sdk import QMT, AKShare, BaoStock
from .selection import FallbackState
from .source import Artifact, Capture, EvidenceError, Provider, Sink
from .tdx import TongdaXin
from .tushare import Tushare
from .web import Eastmoney, Sina, Tencent, Yahoo


@dataclass(frozen=True)
class Policy:
    sources: tuple[str, ...] = ("baostock", "sina", "tencent", "eastmoney")
    references: tuple[str, ...] = ()
    price_tolerance: Decimal = Decimal("0.000001")
    volume_tolerance: int | None = None
    require_volume: bool = True
    unavailable_only: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for key in ("sources", "references", "unavailable_only"):
            names = getattr(self, key)
            if isinstance(names, str) or len(set(names)) != len(names):
                raise ValueError("Sources and references must be sequences of unique names")
            object.__setattr__(self, key, tuple(names))
        if not self.sources or (
            self.volume_tolerance is not None
            and (type(self.volume_tolerance) is not int or self.volume_tolerance < 0)
        ):
            raise ValueError("Invalid selection policy")
        tolerance = number(self.price_tolerance)
        if tolerance < 0:
            raise ValueError("Negative price tolerance")
        object.__setattr__(self, "price_tolerance", tolerance)
        if set(self.unavailable_only) - set(self.sources[1:]):
            raise ValueError("An unavailable-only source must be a backup candidate")


@dataclass(frozen=True)
class Attempt:
    source: str
    origin: str
    role: str
    status: str
    message: str
    started_at: datetime
    elapsed_ms: int
    rows: int
    artifacts: tuple[Artifact, ...]
    missing: tuple[date, ...] = ()
    retry_after: float | None = None
    extra: tuple[date, ...] = ()
    reused: bool = False
    first_session: date | None = None
    last_session: date | None = None

    @property
    def next_attempt_at(self) -> datetime | None:
        if self.retry_after is None:
            return None
        return self.started_at + timedelta(milliseconds=self.elapsed_ms, seconds=self.retry_after)


@dataclass(frozen=True)
class Observation:
    bars: tuple[Bar, ...]
    attempt: Attempt


@dataclass(frozen=True)
class Difference:
    reference: str
    session: date
    field: str
    candidate_value: Decimal | int | None
    reference_value: Decimal | int | None
    blocking: bool


@dataclass(frozen=True)
class Result:
    query: Query
    status: str
    selected: str | None
    bars: tuple[Bar, ...]
    attempts: tuple[Attempt, ...]
    differences: tuple[Difference, ...] = ()

    @property
    def calendar_verified(self) -> bool:
        return self.status == "ok" and self.query.expected_sessions is not None


def _compare(candidate: tuple[Bar, ...], reference: Observation, policy: Policy) -> list[Difference]:
    ref = {b.session: b for b in reference.bars}
    result = []
    for bar in candidate:
        other = ref[bar.session]
        fields = ("open", "high", "low", "close", "volume")
        for field in fields:
            a, b = getattr(bar, field), getattr(other, field)
            if a == b:
                continue
            threshold = policy.volume_tolerance if field == "volume" else policy.price_tolerance
            blocking = threshold is not None and (a is None or b is None or abs(a - b) > threshold)
            result.append(Difference(reference.attempt.source, bar.session, field, a, b, blocking))
    return result


class Client:
    """Host-configured adapters and optional evidence sink. The default policy uses free sources."""

    def __init__(self, providers: Iterable[Provider] | None = None, *, evidence: Sink | None = None):
        if providers is None:
            providers = (
                BaoStock(),
                Sina(),
                Tencent(),
                Eastmoney(),
                AKShare(),
                Yahoo(),
                TongdaXin(),
                Tushare(),
                QMT(),
            )
        self.providers = {}
        for provider in providers:
            if provider.name in self.providers:
                raise ValueError(f"Duplicate provider {provider.name}")
            self.providers[provider.name] = provider
        self.evidence = evidence

    def observe(
        self,
        query: Query,
        source: str,
        *,
        role: str = "candidate",
        require_volume: bool = True,
        capture: Capture | None = None,
    ) -> Observation:
        provider = self.providers[source]
        started, clock = datetime.now(UTC), time.monotonic()
        capture = Capture(source, query.symbol, self.evidence) if capture is None else capture
        if (capture.provider, capture.symbol) != (source, query.symbol):
            raise ValueError("Capture identity differs from the request")
        bars: tuple[Bar, ...] = ()
        missing: tuple[date, ...] = ()
        extra: tuple[date, ...] = ()
        retry = None
        try:
            if query.basis != provider.basis:
                raise SourceError("unsupported", f"Channel supplies {provider.basis} prices")
            bars = tuple(sorted(provider.read(query, capture), key=lambda b: b.session))
            capture.finish()
            sessions = {b.session for b in bars}
            if len(sessions) != len(bars) or any(not query.start <= d <= query.end for d in sessions):
                raise SourceError("invalid", "Duplicate or out-of-range sessions")
            if query.expected_sessions is not None:
                expected = set(query.expected_sessions)
                missing = tuple(sorted(expected - sessions))
                extra = tuple(sorted(sessions - expected))
                if extra:
                    raise SourceError("invalid", "Rows fall outside the supplied expected sessions")
                if missing:
                    raise SourceError("incomplete", "Expected sessions are missing")
            if not bars:
                raise SourceError("incomplete", "No bars returned in the requested range")
            if require_volume and any(b.volume is None for b in bars):
                raise SourceError("incomplete", "Volume in shares or ETF units is unavailable")
            status, message = "ok", ""
        except EvidenceError:
            raise
        except SourceError as exc:
            status, message, retry = exc.status, str(exc), exc.retry_after
        except (KeyError, ValueError, TypeError, IndexError, AttributeError) as exc:
            status, message = "invalid", f"Unexpected source schema ({type(exc).__name__})"
        except Exception as exc:  # noqa: BLE001 -- isolate third-party SDK errors and redact credentials
            # SDK exceptions may contain credentials or a complete request URL.
            status, message = "unavailable", f"Provider request failed ({type(exc).__name__})"
        attempt = Attempt(
            source,
            provider.origin,
            role,
            status,
            message,
            started,
            round((time.monotonic() - clock) * 1000),
            len(bars),
            tuple(capture.artifacts),
            missing,
            retry,
            extra,
            first_session=bars[0].session if bars else None,
            last_session=bars[-1].session if bars else None,
        )
        return Observation(bars, attempt)

    def fetch(self, query: Query, policy: Policy | None = None) -> Result:
        origins = {name: p.origin for name, p in self.providers.items()}
        return select(
            query, policy or Policy(), origins, lambda name: self.observe(query, name, require_volume=False)
        )


def select(
    query: Query, policy: Policy, origins: Mapping[str, str], observe: Callable[[str], Observation]
) -> Result:
    """Run the same decision for live or archived, query-bound observations."""
    unknown = (set(policy.sources) | set(policy.references)) - origins.keys()
    if unknown:
        raise ValueError(f"Unregistered providers: {', '.join(sorted(unknown))}")
    if query.expected_sessions == ():
        return Result(query, "no_sessions", None, (), ())
    attempts: list[Attempt] = []
    differences: list[Difference] = []
    observations: dict[str, Observation] = {}

    def load(name: str, role: str, require_volume: bool) -> Observation:
        reused = name in observations
        if not reused:
            observations[name] = observe(name)
        original = observations[name]
        attempt = replace(original.attempt, role=role, reused=reused)
        if attempt.status == "ok" and require_volume and any(b.volume is None for b in original.bars):
            attempt = replace(attempt, status="incomplete", message="Comparable volume is unavailable")
        return Observation(original.bars, attempt)

    had_candidate = False
    gate = FallbackState()
    for name in policy.sources:
        if name in policy.unavailable_only and not gate.permits_backup:
            attempts.append(
                Attempt(
                    name,
                    origins[name],
                    "candidate",
                    "ineligible",
                    "Reserved for primary-source unavailability",
                    attempts[-1].started_at + timedelta(milliseconds=attempts[-1].elapsed_ms),
                    0,
                    0,
                    (),
                )
            )
            continue
        observation = load(name, "candidate", policy.require_volume)
        attempts.append(observation.attempt)
        gate.observe(observation.attempt.status, primary=name == policy.sources[0])
        if observation.attempt.status in ("invalid", "conflict"):
            return Result(query, observation.attempt.status, None, (), tuple(attempts))
        if observation.attempt.status != "ok":
            continue
        had_candidate = True
        checked_origins: set[str] = set()
        dates = {b.session for b in observation.bars}
        for ref_name in policy.references:
            ref_origin = origins[ref_name]
            if observation.attempt.origin == ref_origin or ref_origin in checked_origins:
                attempts.append(
                    Attempt(
                        ref_name,
                        ref_origin,
                        "reference",
                        "shared_origin",
                        "Upstream already represented",
                        observation.attempt.started_at
                        + timedelta(milliseconds=observation.attempt.elapsed_ms),
                        0,
                        0,
                        (),
                    )
                )
                continue
            reference = load(ref_name, "reference", policy.volume_tolerance is not None)
            attempts.append(reference.attempt)
            if reference.attempt.status in ("invalid", "conflict"):
                return Result(
                    query, reference.attempt.status, None, (), tuple(attempts), tuple(differences)
                )
            if reference.attempt.status != "ok":
                continue
            ref_dates = {b.session for b in reference.bars}
            if dates != ref_dates:
                attempts[-1] = replace(
                    reference.attempt,
                    status="window_mismatch",
                    message="Candidate and reference cover different dates",
                    missing=tuple(sorted(dates - ref_dates)),
                    extra=tuple(sorted(ref_dates - dates)),
                )
                continue
            checked_origins.add(ref_origin)
            differences.extend(_compare(observation.bars, reference, policy))
            if any(d.blocking for d in differences):
                return Result(query, "conflict", None, (), tuple(attempts), tuple(differences))
        if policy.references and not checked_origins:
            continue
        return Result(query, "ok", name, observation.bars, tuple(attempts), tuple(differences))
    return Result(query, "unconfirmed" if had_candidate else "no_candidate", None, (), tuple(attempts))
