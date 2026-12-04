"""Select a compatible complete native product. Financial nulls remain attributable to the supplier."""

from collections import defaultdict
from dataclasses import replace
from datetime import UTC, datetime

from ..contracts.records import DataAttempt, DataResult
from ..model import SourceError
from ..source import Capture, EvidenceError
from .collect import provenance


def event_versions(native, product):
    """An implemented dividend can have several source rows with the same payment identity."""
    grouped = defaultdict(list)
    for fact in native:
        grouped[fact.key].append(fact)
    for versions in grouped.values():
        first = versions[0]
        missing = {
            field: "native_variants_disagree"
            for field in first.values
            if any(other.values[field] != first.values[field] for other in versions[1:])
        }
        if product.endpoint in {"dividend", "fund_div"} and "" in first.key and len(versions) > 1:
            for field in {"cash_div_tax", "stk_div", "div_cash"}.intersection(first.values):
                missing[field] = "incomplete_payment_identity"
        yield replace(
            first, values={k: None if k in missing else v for k, v in first.values.items()}, missing=missing
        )


def collect_facts(client, request, plan, run_id):
    attempts = []
    q = request.instrument

    def result(status, rows=(), source=None):
        return DataResult(
            request,
            tuple(rows),
            tuple(attempts),
            status,
            plan["revision"],
            run_id,
            source,
            datetime.now(UTC),
        )

    # Observation products declare their own keys (report, event, minute or rate).
    # Join only within the same declared native product and retain every native key.
    entries = plan["candidates"]
    field_routes = plan["field_routes"]
    if field_routes:
        allowed = set.intersection(*({e["source"] for e in group} for group in field_routes.values()))
        entries = [e for e in entries if e["source"] in allowed]
        if len(field_routes) == 1:
            order = [e["source"] for e in next(iter(field_routes.values()))]
            entries = sorted(entries, key=lambda e: order.index(e["source"]))
    if not entries:
        return result("no_compatible_product")
    for e in entries:
        name = e["source"]
        spec = client.planner.products[name, request.dataset]
        meta = {f.name: f for f in spec.fields}
        requested = request.fields or tuple(meta)
        cap = Capture(name, q.symbol, client.evidence, http=client.http)
        started = datetime.now(UTC)
        rows = []
        retry = None
        missing_sessions = ()
        dates = set()
        try:
            if e["eligibility"] != "eligible":
                raise SourceError(e["eligibility"], "Source preflight")
            if set(requested) - meta.keys():
                raise SourceError(
                    "unsupported", "Requested fields not available together from this product"
                )
            with client.http.session():
                native = tuple(client.providers[name].read_facts(request, spec, cap))
            cap.finish()
            keys = set()
            if request.dataset.endswith(".dividends") and name in ("baostock", "tushare"):
                native = event_versions(native, spec)
            for fact in sorted(native, key=lambda f: (f.session, f.key)):
                if (
                    not fact.key
                    or fact.key in keys
                    or not q.start <= fact.session <= q.end
                    or fact.key[0] != q.symbol
                ):
                    raise SourceError("invalid", "Duplicate or out-of-scope observation identity")
                keys.add(fact.key)
                dates.add(fact.session)
                fields = {f: fact.values[f] for f in requested}
                lineage = {
                    f: provenance(client.registry.get(name), spec, meta[f], started, cap.artifacts)
                    for f in fields
                }
                rows.append(
                    replace(
                        fact,
                        values=fields,
                        origins=lineage,
                        missing={k: v for k, v in fact.missing.items() if k in fields},
                    )
                )
            if spec.frequency in ("1d", "1m") and q.expected_sessions is not None:
                expected = set(q.expected_sessions)
                if dates - expected:
                    raise SourceError("invalid", "Observations on unexpected sessions")
                missing_sessions = tuple(sorted(expected - dates))
                if missing_sessions:
                    raise SourceError(
                        "incomplete",
                        "Missing expected sessions: " + ", ".join(map(str, sorted(expected - dates))),
                    )
            if not rows and spec.frequency != "event":
                raise SourceError("incomplete", "Source returned no observations")
            status, message = (
                ("ok", "") if rows else ("observed_empty", "No events returned for this scope")
            )
            if any(row.missing for row in rows):
                status, message = "partial", "Source observations could not establish all requested fields"
        except EvidenceError:
            raise
        except SourceError as exc:
            status, message, retry = exc.status, str(exc), exc.retry_after
        except (ValueError, TypeError, KeyError, IndexError) as exc:
            status, message = "invalid", f"Unexpected source schema ({type(exc).__name__})"
        except Exception as exc:  # noqa: BLE001 -- avoid leaking SDK credentials
            status, message = "unavailable", f"Provider request failed ({type(exc).__name__})"
        attempts.append(
            DataAttempt(
                name,
                e["origin"],
                spec.endpoint,
                status,
                message,
                len(rows),
                max((a.observed_at for a in cap.artifacts), default=started),
                tuple(cap.artifacts),
                retry,
                tuple(cap.requests),
                parser_version=client.registry.get(name).parser_version,
                missing_sessions=missing_sessions,
                last_session=max(dates, default=None),
            )
        )
        if status in ("ok", "partial", "observed_empty"):
            return result(status, rows, name)
        if status in ("invalid", "conflict"):
            return result(status)
    return result(attempts[-1].status)
