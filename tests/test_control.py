import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

from doridata import (
    Budget,
    ConfigStore,
    Configuration,
    ConfigurationError,
    ConfiguredClient,
    DataQuery,
    Profile,
    Query,
    RevisionConflict,
    SourceError,
    SQLiteRateLimiter,
)


class ControlTests(unittest.TestCase):
    def test_toml_json_schema_and_error_paths_exclude_secrets(self):
        secret = "made-up-only-for-this-test"
        profile = '[profiles.research.providers.tushare]\nenabled=true\ntoken_env="ACCT"\npoints=2000\n'
        data = Configuration.parse(profile)
        self.assertEqual(data, Configuration.parse(data.to_toml()))
        with self.assertRaises(ConfigurationError) as exc:
            ConfiguredClient(data.profiles["research"], env={})
        self.assertEqual(exc.exception.issues[0].path, ("providers", "tushare", "token_env"))
        c = ConfiguredClient(data.profiles["research"], env={"ACCT": secret})
        self.assertNotIn(secret, json.dumps(c.describe(), default=str))
        self.assertNotIn(secret, data.to_toml())
        with self.assertRaises(ConfigurationError) as exc:
            Configuration.parse(profile + 'token="' + secret + '"\n')
        self.assertNotIn(secret, str(exc.exception))
        self.assertEqual(exc.exception.issues[0].path[-1], "token")

    def test_concurrent_edit_stale_worker_rollback_and_idempotent_retry(self):
        with TemporaryDirectory() as tmp:
            store = ConfigStore(Path(tmp) / "config.db")
            old = Profile()
            a = store.activate(old, base=0, actor="operator", reason="initial", operation="one")
            self.assertEqual(
                a, store.activate(old, base=0, actor="operator", reason="initial", operation="one")
            )
            store.acknowledge("a", a)
            updated = Profile.model_validate({"providers": {"sina": {"enabled": False}}})
            q = DataQuery(
                Query.daily("600519.SH", "2025-06-17", "2025-06-17", asset="stock"), "cn.stock.daily"
            )
            preview = store.preview(updated, [q], env={})
            self.assertEqual(preview["upstream_calls"], 0)
            self.assertTrue(preview["plans"][0]["changes"])

            def activate(label):
                try:
                    return store.activate(updated, base=a, actor=label, reason="source change")
                except RevisionConflict:
                    return 0

            with ThreadPoolExecutor(2) as pool:
                self.assertEqual(sorted(pool.map(activate, ("first", "second"))), [0, 2])
            self.assertEqual(store.status(["b"])["nodes"]["b"]["state"], "unknown")
            self.assertEqual(store.status()["nodes"]["a"]["state"], "pending")
            r = store.rollback(a, base=2, actor="operator", reason="restore")
            self.assertEqual(r, 3)
            store.acknowledge("a", r)
            store.acknowledge("a", a)
            self.assertEqual(store.status()["nodes"]["a"]["revision"], 3)
            self.assertEqual([e["parent"] for e in store.history()], [0, 1, 2])

    def test_shared_quota_admits_atomically_and_lower_limit_applies_to_old_worker(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "limiter.db"
            a, b = SQLiteRateLimiter(path), SQLiteRateLimiter(path)

            def admit(index):
                try:
                    (a, b)[index % 2].acquire("opaque-account", {"account": Budget(3), "daily": Budget(5)})
                    return True
                except SourceError as exc:
                    self.assertEqual(exc.status, "rate_limited")
                    return False

            with ThreadPoolExecutor(6) as pool:
                self.assertEqual(sum(pool.map(admit, range(8))), 3)
            a.apply_budget("opaque-account", "daily", Budget(2), 4)
            with self.assertRaises(SourceError):
                b.acquire("opaque-account", {"daily": Budget(50), "unspent": Budget(1)})
            b.acquire("opaque-account", {"unspent": Budget(1)})
            b.cooldown("other", "daily", 5)
            with self.assertRaises(SourceError) as wait:
                a.acquire("other", {"daily": Budget(5)})
            self.assertGreater(wait.exception.retry_after, 0)
            with self.assertRaises(ValueError):
                a.apply_budget("opaque-account", "daily", Budget(5), 3)
