"""SQLite reference control store. A host supplies actor identity, permissions and node identity."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from .profile import Profile


class RevisionConflict(ValueError):
    pass


def config_diff(before, after, path=()):
    if before == after:
        return []
    if isinstance(before, dict) and isinstance(after, dict):
        return [
            d
            for key in sorted(before.keys() | after.keys())
            for d in config_diff(before.get(key), after.get(key), (*path, key))
        ]
    return [{"path": list(path), "before": before, "after": after}]


class ConfigStore:
    """Append-only activated revisions and per-node load receipts with optimistic concurrency."""

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS revisions(
                    id INTEGER PRIMARY KEY, parent INTEGER NOT NULL, digest TEXT NOT NULL, body TEXT NOT NULL,
                    actor TEXT NOT NULL, reason TEXT NOT NULL, at TEXT NOT NULL, operation TEXT UNIQUE);
                CREATE TABLE IF NOT EXISTS loads(node TEXT PRIMARY KEY, revision INTEGER NOT NULL, status TEXT NOT NULL, at TEXT NOT NULL);
            """)

    def connect(self):
        return closing(sqlite3.connect(self.path, timeout=15, isolation_level=None))

    def get(self, revision=None):
        with self.connect() as db:
            row = (
                db.execute("SELECT id,body FROM revisions ORDER BY id DESC LIMIT 1").fetchone()
                if revision is None
                else db.execute("SELECT id,body FROM revisions WHERE id=?", (revision,)).fetchone()
            )
        if row is None:
            if revision not in (0, None):
                raise KeyError("Unknown revision")
            return 0, Profile()
        return row[0], Profile.model_validate_json(row[1])

    def preview(self, profile, requests=(), *, env=None):
        from ..runtime import ConfiguredClient

        version, current = self.get()
        old, new = (ConfiguredClient(p, env=env) for p in (current, profile))
        plans = []
        for request in requests:
            before, after = old.plan(request), new.plan(request)
            keys = (
                "candidates",
                "references",
                "field_routes",
                "selection",
                "unavailable_only",
                "price_tolerance",
                "volume_tolerance",
                "potential_channels",
                "max_attempts_per_http_read",
            )
            plans.append(
                {
                    "dataset": request.dataset,
                    "symbol": request.instrument.symbol,
                    "changes": config_diff({k: before[k] for k in keys}, {k: after[k] for k in keys}),
                }
            )
        return {
            "base": version,
            "digest": profile.revision,
            "changes": config_diff(current.model_dump(mode="json"), profile.model_dump(mode="json")),
            "plans": plans,
            "upstream_calls": 0,
        }

    def activate(self, profile, *, base, actor, reason, operation=None, env=None):
        from ..runtime import ConfiguredClient

        if not actor.strip() or not reason.strip():
            raise ValueError("Activation requires actor and reason")
        ConfiguredClient(profile, env=env)
        with self.connect() as db, db:
            db.execute("BEGIN IMMEDIATE")
            if operation is not None:
                previous = db.execute(
                    "SELECT id,parent,digest,actor,reason FROM revisions WHERE operation=?", (operation,)
                ).fetchone()
                if previous:
                    if previous[1:] != (base, profile.revision, actor, reason):
                        raise RevisionConflict("Operation already refers to a different change")
                    return previous[0]
            latest = db.execute("SELECT COALESCE(MAX(id),0) FROM revisions").fetchone()[0]
            if latest != base:
                raise RevisionConflict(f"Expected revision {base}, active revision is {latest}")
            return db.execute(
                "INSERT INTO revisions(parent,digest,body,actor,reason,at,operation) VALUES (?,?,?,?,?,?,?)",
                (
                    base,
                    profile.revision,
                    profile.model_dump_json(),
                    actor,
                    reason,
                    datetime.now(UTC).isoformat(),
                    operation,
                ),
            ).lastrowid

    def rollback(self, target, **activation):
        return self.activate(self.get(target)[1], **activation)

    def acknowledge(self, node, revision, *, status="loaded"):
        if status not in ("loaded", "failed") or not node:
            raise ValueError("Invalid load receipt")
        self.get(revision)
        with self.connect() as db:
            db.execute(
                """INSERT INTO loads VALUES (?,?,?,?) ON CONFLICT(node) DO UPDATE SET
                          revision=excluded.revision,status=excluded.status,at=excluded.at WHERE excluded.revision>=loads.revision""",
                (node, revision, status, datetime.now(UTC).isoformat()),
            )

    def status(self, nodes=()):
        with self.connect() as db, db:
            db.execute("BEGIN")
            active = db.execute("SELECT COALESCE(MAX(id),0) FROM revisions").fetchone()[0]
            loads = {
                n: {"revision": r, "state": s if r == active else "pending", "last_result": s, "at": t}
                for n, r, s, t in db.execute("SELECT node,revision,status,at FROM loads")
            }
        for n in nodes:
            loads.setdefault(n, {"revision": None, "state": "unknown"})
        return {"active": active, "nodes": loads}

    def history(self):
        with self.connect() as db:
            db.row_factory = sqlite3.Row
            return [
                dict(r)
                for r in db.execute("SELECT id,parent,digest,actor,reason,at FROM revisions ORDER BY id")
            ]
