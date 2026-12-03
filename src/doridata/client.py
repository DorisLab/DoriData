"""Select whole-source windows and expose the evidence behind each decision."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Generator, Iterable, Mapping
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from functools import partial
from uuid import uuid4

import anyio

from .model import Bar, Query, SourceError, number
from .providers.registry import ProviderRegistry
from .selection import FallbackState
from .source import Artifact, Capture, EvidenceError, Provider, Sink
from .transport.http import HttpTransport

logger = logging.getLogger("doridata")
_run_id = ContextVar("doridata_run_id", default="")


@contextmanager
def run_context(run_id: str = ""):
    token = _run_id.set(run_id or _run_id.get() or uuid4().hex)
    try:
        yield _run_id.get()
    finally:
        _run_id.reset(token)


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
    """Source adapters, optional evidence sink and reusable sync/async HTTP sessions."""

    def __init__(
        self,
        providers: Iterable[Provider] | None = None,
        *,
        evidence: Sink | None = None,
        registry: ProviderRegistry | None = None,
        http: HttpTransport | None = None,
    ):
        self.registry = registry if registry is not None else ProviderRegistry.builtin()
        if providers is None:
            providers = (self.registry.create(d.name) for d in self.registry.definitions)
        self.providers = {}
        for provider in providers:
            if provider.name in self.providers:
                raise ValueError(f"Duplicate provider {provider.name}")
            self.providers[provider.name] = provider
        self.evidence = evidence
        self.http = http if http is not None else HttpTransport()

    @classmethod
    def from_profile(cls, profile, **options):
        """Build the configured multi-dataset client from a validated Profile."""
        from .runtime import ConfiguredClient

        return ConfiguredClient(profile, **options)

    @contextmanager
    def session(self):
        """Reuse HTTP connections across several synchronous queries."""
        with self.http.session():
            yield self

    @asynccontextmanager
    async def asession(self):
        async with self.http.asession():
            yield self

    def capabilities(self, query: Query | None = None):
        return tuple(cap for cap in self.registry.capabilities(query) if cap.channel in self.providers)

    def _capture(self, query: Query, source: str, capture: Capture | None) -> Capture:
        if capture is None:
            return Capture(source, query.symbol, self.evidence, http=self.http)
        if (capture.provider, capture.symbol) != (source, query.symbol):
            raise ValueError("Capture identity differs from the request")
        return capture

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
        capture = self._capture(query, source, capture)
        rows, failure = (), None
        try:
            if query.market == "US" and not any(c.channel == source for c in self.capabilities(query)):
                raise SourceError("unsupported", "No US daily-bar product for this source and asset")
            if query.basis != provider.basis:
                raise SourceError("unsupported", f"Channel supplies {provider.basis} prices")
            with capture.http.session():
                rows = tuple(provider.read(query, capture))
        except EvidenceError:
            raise
        except Exception as exc:  # noqa: BLE001 -- classified identically for sync and async adapters
            failure = exc
        return self._observed(
            query, source, provider, role, require_volume, capture, started, clock, rows, failure
        )

    async def aobserve(
        self,
        query: Query,
        source: str,
        *,
        role: str = "candidate",
        require_volume: bool = True,
        capture: Capture | None = None,
    ) -> Observation:
        provider = self.providers[source]
        if not hasattr(provider, "aread"):
            return await anyio.to_thread.run_sync(
                partial(
                    self.observe, query, source, role=role, require_volume=require_volume, capture=capture
                ),
                abandon_on_cancel=False,
            )
        started, clock = datetime.now(UTC), time.monotonic()
        capture = self._capture(query, source, capture)
        rows, failure = (), None
        try:
            if query.market == "US" and not any(c.channel == source for c in self.capabilities(query)):
                raise SourceError("unsupported", "No US daily-bar product for this source and asset")
            if query.basis != provider.basis:
                raise SourceError("unsupported", f"Channel supplies {provider.basis} prices")
            async with capture.http.asession():
                rows = await provider.aread(query, capture)
        except EvidenceError:
            raise
        except Exception as exc:  # noqa: BLE001 -- errors do not carry SDK URLs or credentials into results
            failure = exc
        return self._observed(
            query, source, provider, role, require_volume, capture, started, clock, rows, failure
        )

    @staticmethod
    def _observed(query, source, provider, role, require_volume, capture, started, clock, rows, failure):
        bars: tuple[Bar, ...] = ()
        missing: tuple[date, ...] = ()
        extra: tuple[date, ...] = ()
        retry = None
        try:
            if failure is not None:
                raise failure
            bars = tuple(sorted(rows, key=lambda b: b.session))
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
        logger.info(
            "source result",
            extra={
                "run_id": _run_id.get(),
                "source": source,
                "dataset": f"cn.{query.asset}.daily",
                "symbol": query.symbol,
                "role": role,
                "status": status,
                "rows": len(bars),
                "elapsed_ms": attempt.elapsed_ms,
                "requests": len(capture.requests),
                "retry_after": retry,
            },
        )
        return Observation(bars, attempt)

    def fetch(self, query: Query, policy: Policy | None = None) -> Result:
        origins = {name: p.origin for name, p in self.providers.items()}
        with run_context(), self.session():
            return select(
                query,
                policy or Policy(),
                origins,
                lambda name: self.observe(query, name, require_volume=False),
            )

    async def afetch(self, query: Query, policy: Policy | None = None) -> Result:
        origins = {name: p.origin for name, p in self.providers.items()}
        with run_context():
            async with self.asession():
                run = _selection(query, policy or Policy(), origins)
                try:
                    source = next(run)
                    while True:
                        source = run.send(await self.aobserve(query, source, require_volume=False))
                except StopIteration as done:
                    return done.value
                finally:
                    run.close()

    async def fetch_many(
        self,
        queries: Iterable[Query],
        policy: Policy | None = None,
        *,
        concurrency: int = 4,
        timeout: float | None = None,
        progress=None,
    ) -> tuple[Result, ...]:
        """Bound work for independent instruments and return results in input order."""
        if type(concurrency) is not int or concurrency < 1 or concurrency > 256:
            raise ValueError("Expected concurrency between 1 and 256")
        if timeout is not None and not 0 < timeout < float("inf"):
            raise ValueError("Expected a positive finite batch timeout")
        source = iter(queries)
        results = []

        async def worker():
            for query in source:
                index = len(results)
                results.append(None)
                value = await self.afetch(query, policy)
                results[index] = value
                if progress is not None:
                    progress(index, value)

        deadline = None if timeout is None else time.monotonic() + timeout
        token = self.http.deadline.set(deadline)
        try:
            with run_context(), anyio.fail_after(timeout):
                async with self.asession(), anyio.create_task_group() as group:
                    for _ in range(concurrency):
                        group.start_soon(worker)
        finally:
            self.http.deadline.reset(token)
        return tuple(results)


def select(
    query: Query, policy: Policy, origins: Mapping[str, str], observe: Callable[[str], Observation]
) -> Result:
    """Drive exactly the same priority and conflict rules as asynchronous collection and replay."""
    run = _selection(query, policy, origins)
    try:
        source = next(run)
        while True:
            source = run.send(observe(source))
    except StopIteration as done:
        return done.value
    finally:
        run.close()


def _selection(
    query: Query, policy: Policy, origins: Mapping[str, str]
) -> Generator[str, Observation, Result]:
    """Run the same decision for live or archived, query-bound observations."""
    unknown = (set(policy.sources) | set(policy.references)) - origins.keys()
    if unknown:
        raise ValueError(f"Unregistered providers: {', '.join(sorted(unknown))}")
    if query.expected_sessions == ():
        return Result(query, "no_sessions", None, (), ())
    attempts: list[Attempt] = []
    differences: list[Difference] = []
    observations: dict[str, Observation] = {}

    def load(name: str, role: str, require_volume: bool) -> Generator[str, Observation, Observation]:
        reused = name in observations
        if not reused:
            observations[name] = yield name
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
        observation = yield from load(name, "candidate", policy.require_volume)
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
            reference = yield from load(ref_name, "reference", policy.volume_tolerance is not None)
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
