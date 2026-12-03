"""Optional host-local access receipts. Keep the latest attempt and latest successful sample per product."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from .version import __version__

EMPTY_REASONS = {"No bars returned in the requested range", "Source returned no observations"}


def _outcome(status, message, preflight):
    if preflight and status == "not_entitled":
        return "declared_restriction"
    if status == "not_entitled":
        return "provider_denied"
    if status == "observed_empty" or (status == "incomplete" and message in EMPTY_REASONS):
        return "observed_empty"
    if message == "The requested daily file is absent from vipdoc":
        return "missing_file"
    return status


def observed_bounds(rows):
    values = [row.values.get("timestamp") or row.session for row in rows]
    if not values:
        return None, None
    return min(values).isoformat(), max(values).isoformat()


class ObservationStore:
    """A caller-owned SQLite file and an explicit, nonsecret account or terminal label."""

    def __init__(self, path: str | Path, environment: str):
        if not environment.strip():
            raise ValueError("Supply a nonsecret account or terminal label")
        self.path = Path(path)
        self.environment = environment

    def _write(self, query, source, endpoint, *, run_id, revision, at, status, phase, rows, bounds):
        stamp = at.astimezone(UTC).isoformat(timespec="microseconds")
        instrument = query.instrument
        body = json.dumps(
            {
                "source": source,
                "endpoint": endpoint,
                "dataset": query.dataset,
                "symbol": instrument.symbol,
                "requested_start": str(instrument.start),
                "requested_end": str(instrument.end),
                "fields": list(query.fields),
                "basis": instrument.basis,
                "observed_from": bounds[0],
                "observed_to": bounds[1],
                "rows": rows,
                "status": status,
                "phase": phase,
                "observed_at": stamp,
                "run_id": run_id,
                "profile_revision": revision,
                "package_version": __version__,
            }
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        slots = ("latest", "last_success") if rows and status == "ok" else ("latest",)
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS catalog_samples(
                environment TEXT, source TEXT, dataset TEXT, endpoint TEXT, slot TEXT,
                observed TEXT NOT NULL, run TEXT NOT NULL, body TEXT NOT NULL,
                PRIMARY KEY(environment,source,dataset,endpoint,slot))""")
            db.executemany(
                """INSERT INTO catalog_samples VALUES (?,?,?,?,?,?,?,?)
                ON CONFLICT(environment,source,dataset,endpoint,slot) DO UPDATE SET
                    observed=excluded.observed, run=excluded.run, body=excluded.body
                WHERE (excluded.observed,excluded.run) >= (catalog_samples.observed,catalog_samples.run)""",
                [
                    (self.environment, source, query.dataset, endpoint, slot, stamp, run_id, body)
                    for slot in slots
                ],
            )

    def remember_probe(self, query, source, endpoint, receipt, revision):
        attempts = receipt["attempts"]
        preflight = receipt["preflight"] != "eligible"
        message = attempts[-1].message if attempts else ""
        status = receipt.get("access_reason") or _outcome(receipt["status"], message, preflight)
        self._write(
            query,
            source,
            endpoint,
            run_id=receipt["run_id"],
            revision=revision,
            at=datetime.fromisoformat(receipt["observed_at"]),
            status=status,
            phase="preflight" if preflight else "sample",
            rows=receipt["rows"],
            bounds=(receipt.get("observed_from"), receipt.get("observed_to")),
        )

    def remember_result(self, result):
        """Import fresh typed collection attempts without copying raw prices, credentials or requests."""
        if result.query.as_of is not None or not result.observed_at or not result.run_id:
            raise ValueError("Only fresh observations with a run and observation time can be recorded")
        for attempt in result.attempts:
            rows = [
                r
                for r in result.rows
                if any(
                    o.source == attempt.source and o.endpoint == attempt.endpoint
                    for o in r.origins.values()
                )
            ]
            start, end = observed_bounds(rows)
            if end is None and attempt.last_session is not None:
                end = attempt.last_session.isoformat()
            preflight = attempt.message == "Source preflight"
            self._write(
                result.query,
                attempt.source,
                attempt.endpoint,
                run_id=result.run_id,
                revision=result.revision,
                at=attempt.observed_at,
                status=_outcome(attempt.status, attempt.message, preflight),
                phase="preflight" if preflight else "sample",
                rows=attempt.rows,
                bounds=(start, end),
            )

    def latest(self):
        if not self.path.exists():
            return {}
        samples = {}
        with closing(
            sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
        ) as db:
            if not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='catalog_samples'"
            ).fetchone():
                return {}
            rows = db.execute(
                "SELECT source,dataset,endpoint,slot,body FROM catalog_samples WHERE environment=?",
                (self.environment,),
            )
            for source, dataset, endpoint, slot, body in rows:
                samples.setdefault((source, dataset, endpoint), {})[slot] = json.loads(body)
        return samples
