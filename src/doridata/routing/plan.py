"""Offline policy resolution. Installed SDKs and credentials are checked without opening a connection."""

from __future__ import annotations

from dataclasses import asdict
from importlib.util import find_spec
from pathlib import Path

from ..client import Policy
from ..config.profile import ConfigIssue, Configuration, ConfigurationError, DatasetRules, WindowRule
from ..contracts.records import is_price_bar_dataset
from ..model import SourceError
from ..version import __version__

PRICES = ("open", "high", "low", "close")
DAILY_FIELDS = (*PRICES, "volume")
OPTIONAL_MODULES = {"baostock": "baostock", "akshare": "akshare", "qmt": "xtquant"}


def describe(registry, source=None):
    definitions = (registry.get(source),) if source else registry.definitions
    return {
        "schema": "doridata.catalog.v1",
        "version": __version__,
        "configuration": Configuration.model_json_schema(),
        "providers": [
            {
                "name": d.name,
                "origin": d.origin,
                "parser_version": d.parser_version,
                "products": [asdict(p) for p in d.products],
                "capabilities": [asdict(c) for c in d.capabilities],
            }
            for d in definitions
        ],
    }


class Planner:
    def __init__(self, profile, registry, providers):
        self.profile, self.registry, self.providers = profile, registry, providers
        self.products = {(d.name, p.dataset): p for d in registry.definitions for p in d.products}
        self._validate()

    def resolve(self, reference, dataset):
        name, sep, endpoint = reference.partition(".")
        spec = self.products.get((name, dataset))
        if spec is None or (sep and endpoint != spec.endpoint):
            return None
        return name, spec

    def _validate(self):
        issues = []

        def issue(path, code):
            issues.append(ConfigIssue(tuple(path), code, "Invalid source or field route"))

        def route(dataset, rule, path):
            if rule is None:
                return
            names = [x.split(".")[0] for x in (rule.primary, *rule.fallback)]
            if len(names) != len(set(names)):
                issue(path, "duplicate_channel")
            for ref in (rule.primary, *rule.fallback, *rule.compare):
                if self.resolve(ref, dataset) is None:
                    issue(path, "product_mismatch")
            if not is_price_bar_dataset(dataset) and (rule.compare or rule.selection == "per_session"):
                issue(path, "unsupported_comparison_or_granularity")

        for ds, rules in self.profile.datasets.items():
            path = ("datasets", ds)
            if not any(dataset == ds for _, dataset in self.products):
                issue(path, "unknown_dataset")
            if rules.groups and not is_price_bar_dataset(ds):
                issue((*path, "groups"), "unsupported_group")
            route(ds, rules.route, (*path, "route"))
            for group, r in rules.groups.items():
                route(ds, r, (*path, "groups", group))
            for field, r in rules.fields.items():
                if is_price_bar_dataset(ds) and field in (*PRICES, "session"):
                    issue((*path, "fields", field), "atomic_price_group")
                for ref in r.sources:
                    product = self.resolve(ref, ds)
                    if not product or field not in {f.name for f in product[1].fields}:
                        issue((*path, "fields", field), "field_product_mismatch")
        for i, s in enumerate(self.profile.scopes):
            route(s.dataset, s.rule, ("scopes", i, "rule"))
        if issues:
            raise ConfigurationError(tuple(issues))

    def eligibility(self, name, product, q):
        if name not in self.providers:
            return "disabled"
        if q.market not in product.markets or q.asset not in product.assets:
            return "market_or_asset"
        provider = self.providers[name]
        if provider.basis != q.basis:
            return "price_basis"
        if name == "tushare":
            try:
                provider.account.budget(product.endpoint)
            except SourceError as exc:
                return exc.status
        if name == "fuyao" and not provider.has_credentials:
            return "missing_credential"
        if name == "tdx":
            if not provider.vipdoc or not Path(provider.vipdoc).is_dir():
                return "missing_directory"
            if q.asset == "etf" and not provider.etf_price_divisor:
                return "missing_price_scale"
        module = OPTIONAL_MODULES.get(name)
        if module and find_spec(module) is None and getattr(provider, "xtdata", None) is None:
            return "sdk_missing"
        return "eligible"

    def plan(self, request, *, sources=None):
        ds, q = request.dataset, request.instrument
        is_daily = is_price_bar_dataset(ds)
        products = {n: p for (n, d), p in self.products.items() if d == ds}
        if not products:
            raise ValueError(f"Unknown dataset {ds}")
        known = {f.name for p in products.values() for f in p.fields}
        if set(request.fields) - known:
            raise ValueError(f"Unregistered field for {ds}")
        for scope in self.profile.scopes:
            if (
                scope.dataset == ds
                and scope.market in (None, q.market)
                and (
                    scope.start
                    and q.start < scope.start <= q.end
                    or scope.end
                    and q.start <= scope.end < q.end
                )
            ):
                raise ValueError("Split the requested window at the configured scope boundary")
        rules = self.profile.datasets.get(ds, DatasetRules())
        rule = self.profile.window_rule(ds, q)
        configured = rule is not None
        if rule is None:
            default = (
                (("yahoo",) if q.basis == "yahoo_native" else Policy().sources)
                if is_daily
                else tuple(products)
            )
            rule = WindowRule(primary=default[0], fallback=default[1:])
        default_candidates = (rule.primary, *rule.fallback)
        fields = request.fields or (
            DAILY_FIELDS
            if is_daily
            else tuple(dict.fromkeys(f.name for p in products.values() for f in p.fields))
        )

        def items(names):
            output = []
            for ref in names:
                resolved = self.resolve(ref, ds)
                if resolved is None:
                    raise ValueError(f"Unknown product {ref} for {ds}")
                n, p = resolved
                output.append(
                    {
                        "source": n,
                        "origin": self.registry.get(n).origin,
                        "endpoint": p.endpoint,
                        "eligibility": self.eligibility(n, p, q),
                    }
                )
            return output

        candidates = items(default_candidates)
        field_routes = {
            field: items(rules.fields[field].sources) for field in fields if field in rules.fields
        }
        if sources is not None:
            allowed = items(tuple(sources))
            permitted = {e["source"] for e in allowed}
            if configured and permitted - {e["source"] for e in candidates}:
                raise ValueError("Requested source is outside the configured candidate policy")
            restricted = {r.split(".")[0] for r in rule.unavailable_only}
            if restricted & permitted and rule.primary.split(".")[0] not in permitted:
                raise ValueError("Restricted backup requires an observed primary attempt")
            candidates = [e for e in candidates if e["source"] in permitted] if configured else allowed
            field_routes = {
                f: [e for e in entries if e["source"] in permitted] for f, entries in field_routes.items()
            }
        return {
            "schema": "doridata.plan.v1",
            "revision": self.profile.revision,
            "dataset": ds,
            "symbol": q.symbol,
            "fields": fields,
            "candidates": candidates,
            "references": items(rule.compare),
            "field_routes": field_routes,
            "selection": rule.selection,
            "unavailable_only": [r.split(".")[0] for r in rule.unavailable_only],
            "price_tolerance": str(rule.price_tolerance),
            "volume_tolerance": rule.volume_tolerance,
            "potential_channels": len(
                {e["source"] for g in (candidates, items(rule.compare), *field_routes.values()) for e in g}
            ),
            "max_attempts_per_http_read": self.profile.runtime.attempts,
            "upstream_calls": 0,
        }
