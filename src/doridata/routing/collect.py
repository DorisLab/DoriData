"""Window selection and per-field receipts over one set of source observations."""

from dataclasses import replace
from datetime import UTC, datetime
from functools import partial

from ..client import Attempt, Difference, Observation, Policy, select
from ..contracts.records import DataAttempt, DataResult, Fact, FieldOrigin
from ..source import Capture
from .plan import PRICES


def unique(entries):
    return tuple(dict.fromkeys(e["source"] for e in entries))


def provenance(definition, product, field, when, artifacts, comparison="single_source"):
    return FieldOrigin(
        definition.name,
        definition.origin,
        product.endpoint,
        field.native,
        field.source_unit,
        field.unit,
        product.schema_version,
        max((a.observed_at for a in artifacts), default=when),
        tuple(a.sha256 for a in artifacts),
        comparison,
        definition.parser_version,
    )


class _FieldBlock(Exception):
    def __init__(self, status, differences=()):
        self.status = status
        self.differences = differences


class _DailyInputs:
    """One physical observation per provider and request, shared by all dates, roles and fields."""

    def __init__(self, client, request, plan, *, allow_missing_volume=False):
        self.client = client
        self.request = request
        self.plan = plan
        self.entries = {
            e["source"]: e
            for group in (plan["candidates"], plan["references"], *plan["field_routes"].values())
            for e in group
        }
        self.origins = {n: e["origin"] for n, e in self.entries.items()}
        self.products = {n: client.planner.products[n, request.dataset] for n in self.entries}
        self.fields = {n: {f.name: f for f in p.fields} for n, p in self.products.items()}
        rules = client.profile.datasets.get(request.dataset)
        self.field_rules = rules.fields if rules else {}
        self.observations = {}
        self.bars_by_date = {}
        self.physical_requests = {}
        self.attempts = {}
        sources = unique(plan["candidates"])
        self.policy = Policy(
            sources,
            unique(plan["references"]),
            price_tolerance=plan["price_tolerance"],
            volume_tolerance=plan["volume_tolerance"],
            require_volume=not allow_missing_volume
            and "volume" in plan["fields"]
            and "volume" not in plan["field_routes"],
            unavailable_only=tuple(n for n in plan["unavailable_only"] if n in sources[1:]),
        )

    def load(self, name):
        if name in self.observations:
            return self.observations[name]
        entry = self.entries[name]
        q = self.request.instrument
        capture = Capture(name, q.symbol, self.client.evidence, http=self.client.http)
        if entry["eligibility"] == "eligible":
            obs = self.client.observe(q, name, require_volume=False, capture=capture)
        else:
            obs = Observation(
                (),
                Attempt(
                    name,
                    entry["origin"],
                    "candidate",
                    entry["eligibility"],
                    "Source preflight",
                    datetime.now(UTC),
                    0,
                    0,
                    (),
                ),
            )
        self.observations[name] = obs
        self.physical_requests[name] = tuple(capture.requests)
        self.bars_by_date[name] = {b.session: b for b in obs.bars}
        return obs

    def window(self, window, name):
        obs = self.load(name)
        if window == self.request.instrument or obs.attempt.status not in ("ok", "incomplete"):
            return obs
        bar = self.bars_by_date[name].get(window.start)
        if bar is None:
            return Observation(
                (),
                replace(
                    obs.attempt,
                    status="incomplete",
                    message="No session",
                    rows=0,
                    first_session=None,
                    last_session=None,
                    missing=window.expected_sessions,
                ),
            )
        return Observation(
            (bar,),
            replace(
                obs.attempt,
                status="ok",
                message="",
                rows=1,
                first_session=bar.session,
                last_session=bar.session,
                missing=(),
            ),
        )

    def record(self, a):
        key = (a.source, a.role, a.status, a.missing, a.last_session)
        if key in self.attempts:
            return
        when = max((r.observed_at for r in a.artifacts), default=a.started_at)
        self.attempts[key] = DataAttempt(
            a.source,
            a.origin,
            self.entries[a.source]["endpoint"],
            a.status,
            a.message,
            a.rows,
            when,
            a.artifacts,
            a.retry_after,
            self.physical_requests.pop(a.source, ()),
            a.role,
            self.client.registry.get(a.source).parser_version,
            a.missing,
            a.last_session,
        )

    def field(self, window, bar, decision, field):
        base = decision.selected
        route = self.plan["field_routes"].get(field)
        candidates = unique(route) if route is not None else (base,)
        reason = "field_unavailable"
        for name in candidates:
            meta = self.fields[name].get(field)
            if meta is None:
                continue
            if name != base and not self.field_rules[field].comparability:
                reason = "unverified_cross_source_scope"
                continue
            obs = self.window(window, name)
            if name != base:
                self.record(replace(obs.attempt, role="field"))
            if obs.attempt.status in ("invalid", "conflict"):
                raise _FieldBlock(obs.attempt.status)
            if obs.attempt.status != "ok":
                reason = obs.attempt.status
                continue
            row = bar if name == base else self.bars_by_date[name].get(bar.session)
            if row is None:
                reason = "missing_session"
                continue
            if name != base:
                conflicts = [
                    Difference(name, bar.session, f, getattr(bar, f), getattr(row, f), True)
                    for f in PRICES
                    if abs(getattr(bar, f) - getattr(row, f)) > self.policy.price_tolerance
                ]
                if conflicts:
                    raise _FieldBlock("conflict", conflicts)
            value = getattr(row, field, None)
            if value is None or field == "state" and value == "unknown":
                reason = "source_null"
                continue
            independent = (
                (field in PRICES or field == "volume" and self.policy.volume_tolerance is not None)
                and name == base
                and any(a.role == "reference" and a.status == "ok" for a in decision.attempts)
            )
            origin = provenance(
                self.client.registry.get(name),
                self.products[name],
                meta,
                obs.attempt.started_at,
                obs.attempt.artifacts,
                "independent" if independent else "single_source",
            )
            return value, origin, None
        return None, None, reason

    def project(self, window, bar, decision):
        values, origins, missing = {}, {}, {}
        for field in self.plan["fields"]:
            value, origin, reason = self.field(window, bar, decision, field)
            values[field] = value
            if reason:
                missing[field] = reason
            else:
                origins[field] = origin
        return Fact(
            (window.symbol, str(bar.session)), bar.session, values, origins=origins, missing=missing
        )


def collect_bars(client, request, plan, run_id, *, allow_missing_volume=False):
    q = request.instrument
    inputs = _DailyInputs(client, request, plan, allow_missing_volume=allow_missing_volume)
    facts, differences = [], []
    selected, missing = set(), set()

    def result(status):
        return DataResult(
            request,
            tuple(facts),
            tuple(inputs.attempts.values()),
            status,
            plan["revision"],
            run_id,
            next(iter(selected)) if len(selected) == 1 and facts else None,
            datetime.now(UTC),
            tuple(differences),
            tuple(sorted(missing)),
        )

    if q.expected_sessions == ():
        return result("no_sessions")
    if plan["selection"] == "per_session":
        if q.expected_sessions is None:
            raise ValueError("Per-session selection requires expected_sessions")
        windows = [replace(q, start=d, end=d, expected_sessions=(d,)) for d in q.expected_sessions]
    else:
        windows = [q]
    for window in windows:
        decision = select(window, inputs.policy, inputs.origins, partial(inputs.window, window))
        for attempt in decision.attempts:
            inputs.record(attempt)
        differences.extend(decision.differences)
        if decision.status in ("invalid", "conflict"):
            facts.clear()
            return result(decision.status)
        if decision.status != "ok":
            if plan["selection"] == "per_session":
                missing.add(window.start)
            else:
                missing.update(d for a in decision.attempts if a.role == "candidate" for d in a.missing)
            if len(windows) == 1:
                return result(decision.status)
            continue
        selected.add(decision.selected)
        try:
            facts.extend(inputs.project(window, bar, decision) for bar in decision.bars)
        except _FieldBlock as exc:
            facts.clear()
            differences.extend(exc.differences)
            return result(exc.status)
    return result("incomplete" if missing or any(f.missing for f in facts) else "ok")
