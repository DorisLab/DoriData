"""Cross-process account admission for workers on a single host and local filesystem."""

import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta
from math import isfinite
from pathlib import Path

from .model import SourceError
from .quota import CHINA, Budget


class SQLiteRateLimiter:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
              CREATE TABLE IF NOT EXISTS uses(identity TEXT, interface TEXT, at REAL);
              CREATE INDEX IF NOT EXISTS minute_usage ON uses(identity,interface,at);
              CREATE INDEX IF NOT EXISTS stale_usage ON uses(at);
              CREATE TABLE IF NOT EXISTS day_counts(identity TEXT,interface TEXT,day TEXT,count INTEGER,PRIMARY KEY(identity,interface));
              CREATE TABLE IF NOT EXISTS cooling(identity TEXT,interface TEXT,until REAL,PRIMARY KEY(identity,interface));
              CREATE TABLE IF NOT EXISTS authority(identity TEXT,interface TEXT,minute INTEGER,day INTEGER,revision INTEGER,PRIMARY KEY(identity,interface));
            """)

    def connect(self):
        return closing(sqlite3.connect(self.path, timeout=15, isolation_level=None))

    def apply_budget(self, identity, interface, budget: Budget, revision: int):
        if not identity or not interface or type(revision) is not int or revision < 1:
            raise ValueError("Invalid scope or revision")
        with self.connect() as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT minute,day,revision FROM authority WHERE identity=? AND interface=?",
                (identity, interface),
            ).fetchone()
            if row and (
                revision < row[2] or revision == row[2] and row[:2] != (budget.per_minute, budget.per_day)
            ):
                raise ValueError("Stale or conflicting budget revision")
            db.execute(
                "INSERT OR REPLACE INTO authority VALUES(?,?,?,?,?)",
                (identity, interface, budget.per_minute, budget.per_day, revision),
            )

    def cooldown(self, identity, interface, seconds):
        if not isfinite(seconds) or seconds < 0:
            raise ValueError("Invalid retry delay")
        with self.connect() as db:
            db.execute(
                "INSERT INTO cooling VALUES(?,?,?) ON CONFLICT(identity,interface) DO UPDATE SET until=MAX(until,excluded.until)",
                (identity, interface, time.time() + seconds),
            )

    def _admit(self, identity, limits):
        with self.connect() as db, db:
            db.execute("BEGIN IMMEDIATE")
            now = time.time()
            local = datetime.fromtimestamp(now, CHINA)
            today = local.date().isoformat()
            midnight = datetime.combine(
                local.date() + timedelta(days=1), datetime.min.time(), CHINA
            ).timestamp()
            db.execute("DELETE FROM uses WHERE at<=?", (now - 60,))
            delay = 0.0
            for name, requested in limits.items():
                key = identity, name
                active = db.execute(
                    "SELECT minute,day FROM authority WHERE identity=? AND interface=?", key
                ).fetchone()
                minute, day = (requested.per_minute, requested.per_day) if active is None else active
                # A node may tighten its own declared limits in addition to the current shared ceiling.
                minute = min(minute, requested.per_minute)
                day = (
                    requested.per_day
                    if day is None
                    else day
                    if requested.per_day is None
                    else min(day, requested.per_day)
                )
                cool = db.execute(
                    "SELECT until FROM cooling WHERE identity=? AND interface=?", key
                ).fetchone()
                if cool:
                    delay = max(delay, cool[0] - now)
                oldest = db.execute(
                    "SELECT at FROM uses WHERE identity=? AND interface=? ORDER BY at DESC LIMIT 1 OFFSET ?",
                    (*key, minute - 1),
                ).fetchone()
                if oldest:
                    delay = max(delay, oldest[0] + 60 - now)
                count = db.execute(
                    "SELECT count FROM day_counts WHERE identity=? AND interface=? AND day=?", (*key, today)
                ).fetchone()
                if day is not None and count and count[0] >= day:
                    delay = max(delay, midnight - now)
            if delay <= 0:
                for name in limits:
                    db.execute("INSERT INTO uses VALUES (?,?,?)", (identity, name, now))
                    db.execute(
                        """INSERT INTO day_counts VALUES(?,?,?,1) ON CONFLICT(identity,interface) DO UPDATE SET
                                  count=CASE WHEN day=excluded.day THEN count+1 ELSE 1 END,day=excluded.day""",
                        (identity, name, today),
                    )
            return delay

    def acquire(self, identity, limits, max_wait=0):
        if not isfinite(max_wait) or max_wait < 0:
            raise ValueError("Invalid maximum wait")
        deadline = time.monotonic() + max_wait
        while (delay := self._admit(identity, limits)) > 0:
            if time.monotonic() + delay > deadline:
                raise SourceError(
                    "rate_limited", "Shared account or interface quota reached", retry_after=delay
                )
            time.sleep(delay)
