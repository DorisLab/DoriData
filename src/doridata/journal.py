"""Local, immutable observation history for point-in-time reads of a matching request."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import asdict, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from pydantic import TypeAdapter

from .client import Difference
from .contracts.records import DataResult
from .quota import CHINA
from .source import EvidenceError


def tagged(value):
    if isinstance(value, (Decimal, datetime, date)):
        return {"$type": type(value).__name__, "value": str(value)}
    raise TypeError(f"Unsupported evidence type {type(value).__name__}")


def untag(value):
    if set(value) == {"$type", "value"}:
        return {"Decimal": Decimal, "date": date.fromisoformat, "datetime": datetime.fromisoformat}[
            value["$type"]
        ](value["value"])
    return value


def encode(value):
    return json.dumps(
        value, default=tagged, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode()


class FactJournal:
    """Require an observed version of the same scope and policy, including source restriction."""

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS observations(scope TEXT, observed TEXT, run_id TEXT UNIQUE, digest TEXT, body BLOB, PRIMARY KEY(scope,observed,run_id))"
            )

            db.executescript("""
                CREATE TABLE IF NOT EXISTS batches(id TEXT PRIMARY KEY, digest TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS checkpoints(batch TEXT, idx INTEGER, run_id TEXT NOT NULL,PRIMARY KEY(batch,idx));
            """)

    def bind_batch(self, batch, requests, revision):
        if not isinstance(batch, str) or not batch or any(q.as_of is not None for q in requests):
            raise ValueError("Checkpointed batches require a name and live requests")
        digest = hashlib.sha256(encode([revision, [asdict(q) for q in requests]])).hexdigest()
        with self._connect() as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT OR IGNORE INTO batches VALUES (?,?)", (batch, digest))
            if db.execute("SELECT digest FROM batches WHERE id=?", (batch,)).fetchone()[0] != digest:
                raise ValueError("Batch identity already has a different policy or request list")

    def checkpoint(self, batch, index, result):
        if result.status not in ("ok", "observed_empty", "no_sessions"):
            return result
        with self._connect() as db:
            db.execute("INSERT OR IGNORE INTO checkpoints VALUES (?,?,?)", (batch, index, result.run_id))
        return self.completed(batch, index)

    def completed(self, batch, index):
        with self._connect() as db:
            row = db.execute(
                """SELECT o.digest,o.body FROM checkpoints c JOIN observations o ON o.run_id=c.run_id
                              WHERE c.batch=? AND c.idx=?""",
                (batch, index),
            ).fetchone()
        return self._decode(row) if row is not None else None

    def _connect(self):
        from contextlib import closing

        return closing(sqlite3.connect(self.path, timeout=10, isolation_level=None))

    @staticmethod
    def scope(query, revision, sources):
        value = {"request": asdict(replace(query, as_of=None)), "revision": revision, "sources": sources}
        return hashlib.sha256(encode(value)).hexdigest()

    def remember(self, result, sources=None):
        if result.observed_at is None or result.query.as_of is not None:
            raise ValueError("Only fresh observations can be recorded")
        body = encode(asdict(result))
        digest = hashlib.sha256(body).hexdigest()
        stamp = result.observed_at.astimezone(UTC).isoformat(timespec="microseconds")
        scope = self.scope(result.query, result.revision, sources)
        with self._connect() as db, db:
            db.execute(
                "INSERT INTO observations VALUES (?,?,?,?,?) ON CONFLICT(run_id) DO NOTHING",
                (scope, stamp, result.run_id, digest, body),
            )
            found = db.execute(
                "SELECT digest,scope FROM observations WHERE run_id=?", (result.run_id,)
            ).fetchone()
            if found != (digest, scope):
                raise EvidenceError("Run identity already has different evidence")

    def at(self, request, revision, sources=None):
        if request.as_of is None:
            raise ValueError("A journal cutoff is required")
        stamp = request.as_of.astimezone(UTC).isoformat(timespec="microseconds")
        with self._connect() as db:
            entry = db.execute(
                "SELECT digest,body FROM observations WHERE scope=? AND observed<=? ORDER BY observed DESC,run_id DESC LIMIT 1",
                (self.scope(request, revision, sources), stamp),
            ).fetchone()
        if entry is None:
            return DataResult(request, (), (), "not_observed_as_of", revision, "")
        snapshot = self._decode(entry)
        cutoff = request.as_of.astimezone(CHINA).date()
        rows = tuple(r for r in snapshot.rows if r.announced_on is None or r.announced_on <= cutoff)
        if request.dataset.endswith(".financials"):
            by_period = {}
            for row in rows:
                if row.announced_on is None:
                    continue
                # Tushare's financial product key contains the fiscal period, announcement and update flag.
                # Preserve any competing versions on the same latest disclosure date for inspection.
                period = by_period.setdefault(row.session, [])
                if not period or row.announced_on > period[0].announced_on:
                    period[:] = [row]
                elif row.announced_on == period[0].announced_on:
                    period.append(row)
            rows = tuple(r for group in by_period.values() for r in group)
        return replace(
            snapshot,
            query=request,
            rows=rows,
            status=snapshot.status if rows or not snapshot.rows else "not_observed_as_of",
        )

    @staticmethod
    def _decode(entry):
        digest, body = entry
        if hashlib.sha256(body).hexdigest() != digest:
            raise EvidenceError("Observation digest mismatch")
        data = json.loads(body, object_hook=untag)
        data["differences"] = tuple(
            TypeAdapter(Difference).validate_python(d) for d in data.get("differences", ())
        )
        return TypeAdapter(DataResult).validate_python(data)
