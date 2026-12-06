"""Configured collection and operational introspection for library callers and hosts."""

from __future__ import annotations

import logging
import os
from contextvars import ContextVar
from datetime import UTC, datetime
from functools import partial

import anyio

from .access_observations import observed_bounds
from .client import Client, run_context
from .config.profile import ConfigurationError, Profile
from .contracts.records import DataResult, is_price_bar_dataset
from .provider_catalog import provider_catalog
from .providers.registry import ProviderRegistry
from .providers.tushare.account import TushareAccount
from .quota import PROCESS_LIMITER
from .routing.collect import collect_bars
from .routing.facts import collect_facts
from .routing.plan import Planner, describe
from .source import Capture
from .transport.http import HttpTransport

logger = logging.getLogger("doridata")
_async_worker = ContextVar("doridata_async_worker", default=False)


class ConfiguredClient:
    """A single immutable acquisition profile. One account limiter can serve many such clients."""

    def __init__(
        self,
        profile: Profile,
        *,
        registry=None,
        env=None,
        limiter=None,
        http=None,
        evidence=None,
        journal=None,
        observations=None,
        provider_options=None,
    ):
        self._profile = profile.model_copy(deep=True)
        profile = self._profile
        env = os.environ if env is None else env
        self.registry = registry if registry is not None else ProviderRegistry.builtin()
        issues = profile.missing(env)
        if issues:
            raise ConfigurationError(issues)
        ts, tdx, fuyao = profile.providers.tushare, profile.providers.tdx, profile.providers.fuyao
        limiter = PROCESS_LIMITER if limiter is None else limiter
        options = {
            "tushare": {
                "account": TushareAccount(
                    env.get(ts.token_env, ""),
                    ts.points,
                    dict(ts.budgets),
                    ts.account_budget,
                    None if ts.endpoints is None else frozenset(ts.endpoints),
                    ts.expires_on,
                ),
                "limiter": limiter,
                "max_wait": ts.max_wait,
            },
            "fuyao": {
                "api_key": env.get(fuyao.api_key_env, ""),
                "account_budget": fuyao.account_budget,
                "limiter": limiter,
                "max_wait": fuyao.max_wait,
            },
            "tdx": {
                "vipdoc": tdx.vipdoc or env.get(tdx.vipdoc_env),
                "etf_price_divisor": tdx.etf_price_divisor,
                "etf_volume_unit": tdx.etf_volume_unit,
            },
            "qmt": {"download": profile.providers.qmt.download},
        }
        for name, opts in (provider_options or {}).items():
            options.setdefault(name, {}).update(opts)
        providers = [
            self.registry.create(d.name, **options.get(d.name, {}))
            for d in self.registry.definitions
            if getattr(profile.providers, d.name, None) is None
            or getattr(profile.providers, d.name).enabled is not False
        ]
        self.http = http or HttpTransport(
            timeout=profile.runtime.timeout, attempts=profile.runtime.attempts
        )
        self._client = Client(providers, evidence=evidence, registry=self.registry, http=self.http)
        self.providers = self._client.providers
        self.observations = observations
        self.evidence, self.journal = evidence, journal
        self.planner = Planner(profile, self.registry, self.providers)

    @property
    def profile(self):
        return self._profile.model_copy(deep=True)

    def observe(self, query, source, **kwargs):
        if _async_worker.get() and hasattr(self.providers[source], "aread"):
            return anyio.from_thread.run(partial(self._client.aobserve, query, source, **kwargs))
        return self._client.observe(query, source, **kwargs)

    def catalog(self, source=None, *, dataset=None, search=None):
        """Describe the exact registry used by this client, including its optional local observations."""
        return provider_catalog(
            source, dataset=dataset, search=search, registry=self.registry, observations=self.observations
        )

    def describe(self, source=None):
        return describe(self.registry, source)

    def plan(self, request, *, sources=None):
        return self.planner.plan(request, sources=sources)

    def collect(self, request, *, sources=None):
        """Execute the declared route. Historical cutoffs consult locally retained observations only."""
        return self._collect(request, sources=sources)

    def _collect(self, request, *, sources=None, single_source_read=False):
        if isinstance(sources, str):
            raise ValueError("Use a sequence of source names")
        restriction = None if sources is None else tuple(sources)
        plan = self.plan(request, sources=restriction)
        if request.as_of is not None:
            if self.journal is None:
                return DataResult(request, (), (), "not_observed_as_of", plan["revision"], "")
            return self.journal.at(request, plan["revision"], restriction)
        with run_context() as run_id, self.http.session():
            if not plan["candidates"]:
                result = DataResult(
                    request, (), (), "no_candidate", plan["revision"], run_id, observed_at=datetime.now(UTC)
                )
            elif is_price_bar_dataset(request.dataset):
                result = collect_bars(self, request, plan, run_id, allow_missing_volume=single_source_read)
            else:
                result = collect_facts(self, request, plan, run_id)
        logger.info(
            "collection result",
            extra={
                "run_id": run_id,
                "dataset": request.dataset,
                "symbol": request.instrument.symbol,
                "revision": plan["revision"],
                "status": result.status,
                "rows": len(result.rows),
            },
        )
        if self.journal is not None:
            self.journal.remember(result, restriction)
        if self.observations is not None:
            self.observations.remember_result(result)
        return result

    async def acollect(self, request, *, sources=None):
        """SDK operations finish and release their session before cancellation exits the worker."""
        token = _async_worker.set(True)
        try:
            async with self.http.asession():
                return await anyio.to_thread.run_sync(
                    partial(self.collect, request, sources=sources), abandon_on_cancel=False
                )
        finally:
            _async_worker.reset(token)

    async def collect_many(self, requests, *, progress=None, timeout=None, batch_id=None):
        if batch_id is not None:
            if self.journal is None:
                raise ValueError("A fact journal is required to resume a named batch")
            requests = tuple(requests)
            self.journal.bind_batch(batch_id, requests, self._profile.revision)
        iterator = iter(requests)
        results = []

        async def worker():
            for request in iterator:
                index = len(results)
                results.append(None)
                saved = self.journal.completed(batch_id, index) if batch_id is not None else None
                if saved is None:
                    saved = await self.acollect(request)
                    if batch_id is not None:
                        saved = self.journal.checkpoint(batch_id, index, saved)
                results[index] = saved
                if progress is not None:
                    progress(index, results[index])

        import time

        token = self.http.deadline.set(None if timeout is None else time.monotonic() + timeout)
        try:
            with anyio.fail_after(timeout):
                async with self.http.asession(), anyio.create_task_group() as group:
                    for _ in range(self._profile.runtime.concurrency):
                        group.start_soon(worker)
        finally:
            self.http.deadline.reset(token)
        return tuple(results)

    def doctor(self, request, source):
        """Explicitly probe one source and return its actual receipts, independently of production selection."""
        name, product = self.planner.resolve(source, request.dataset) or (None, None)
        if product is None:
            raise ValueError("No such product")
        eligibility = self.planner.eligibility(name, product, request.instrument)
        with run_context() as run_id:
            attempts, rows, status = (), 0, eligibility
            first = last = None
            if eligibility == "eligible":
                if is_price_bar_dataset(request.dataset):
                    attempt = self.observe(request.instrument, name, require_volume=False).attempt
                    attempts, rows, status = (attempt,), attempt.rows, attempt.status
                    first = attempt.first_session.isoformat() if attempt.first_session else None
                    last = attempt.last_session.isoformat() if attempt.last_session else None
                else:
                    plan = self.planner.plan(request)
                    plan.update(
                        candidates=[
                            {
                                "source": name,
                                "origin": self.registry.get(name).origin,
                                "endpoint": product.endpoint,
                                "eligibility": eligibility,
                            }
                        ],
                        field_routes={},
                    )
                    result = collect_facts(self, request, plan, run_id)
                    attempts, rows, status = result.attempts, len(result.rows), result.status
                    first, last = observed_bounds(result.rows)
            receipt = {
                "run_id": run_id,
                "preflight": eligibility,
                "attempts": attempts,
                "rows": rows,
                "status": status,
                "observed_at": datetime.now(UTC).isoformat(),
                "observed_from": first,
                "observed_to": last,
            }
            if (
                name == "tushare"
                and eligibility == "not_entitled"
                and not self.providers[name].account.token
            ):
                receipt["access_reason"] = "missing_credential"
            if self.observations is not None:
                self.observations.remember_probe(
                    request, name, product.endpoint, receipt, self._profile.revision
                )
            return receipt

    def pro_bar(self, instrument, *, adjustment):
        """Run the vendor SDK's stock daily calculation and return (frame, original-input receipts)."""
        from .model import SourceError
        from .providers.tushare.sdk import pro_bar

        if "tushare" not in self.providers:
            raise SourceError("disabled", "Tushare is disabled")
        capture = Capture("tushare", instrument.symbol, self.evidence, http=self.http)
        with self.http.session():
            frame = pro_bar(self.providers["tushare"], instrument, capture, adjustment=adjustment)
        return frame, tuple(capture.artifacts)
