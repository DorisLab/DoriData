"""Offline query of public declarations, installed adapters, and optional host-local observations."""

from __future__ import annotations

import json
from collections import defaultdict

from .access_observations import ObservationStore
from .discovery import baseline, implemented, public_scope, source_declarations
from .version import __version__


def provider_catalog(
    source: str | None = None,
    *,
    dataset: str | None = None,
    search: str | None = None,
    observations: ObservationStore | None = None,
) -> dict:
    """Query bundled public metadata and, optionally, private samples from one named environment."""
    snapshot, installed, scopes = baseline(), implemented(), source_declarations()
    samples = observations.latest() if observations else {}
    needle = (search or "").strip().casefold()
    providers = {}
    for name in [source] if source else sorted(installed):
        products = installed[name]
        spec = scopes[name]
        upstream = snapshot["sources"].get(name, {"state": "registered_only", "entries": {}})
        matches = defaultdict(list)
        entries = {}
        endpoints = {v.get("endpoint", key): key for key, v in upstream["entries"].items()}
        for ds, product in products.items():
            endpoint = product["endpoint"]
            key = spec.get("bindings", {}).get(endpoint, endpoints.get(endpoint))
            if key is not None:
                matches[key].append(ds)
        selected = set()
        for key, value in upstream["entries"].items():
            linked = sorted(matches.get(key, ()))
            topics = set(linked)
            topics.update(ds for ds, keys in spec.get("topics", {}).items() if key in keys)
            if dataset and dataset not in topics:
                continue
            if (
                needle
                and needle
                not in (
                    key + " " + json.dumps(value, ensure_ascii=False) + " " + " ".join(topics)
                ).casefold()
            ):
                continue
            entries[key] = {
                **value,
                "adapter_status": "installed" if linked else "upstream_only",
                "installed_datasets": linked,
                "related_datasets": sorted(topics),
            }
            selected.update(linked)
        supported = {
            ds: product
            for ds, product in products.items()
            if (not dataset or ds == dataset)
            and (
                not needle
                or ds in selected
                or needle in (ds + " " + json.dumps(product, ensure_ascii=False)).casefold()
            )
        }
        if (dataset or needle) and not source and not (entries or supported):
            continue
        local = {}
        for ds, product in supported.items():
            sample = samples.get((name, ds, product["endpoint"]), {})
            local[ds] = {"status": sample.get("latest", {}).get("status", "untested"), **sample}
        providers[name] = {
            "scope": public_scope(spec),
            "installed": supported,
            "upstream": {**upstream, "entries": entries},
            "local": {"environment": observations.environment if observations else None, "products": local},
        }
    return {"version": __version__, "revision": snapshot["revision"], "providers": providers}
