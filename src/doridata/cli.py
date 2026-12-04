"""JSON CLI for capability discovery, offline configuration and explicit live probes."""

import argparse
import json
import os
import sys
from contextlib import redirect_stdout
from dataclasses import asdict, is_dataclass
from typing import get_args

from .access_observations import ObservationStore
from .config.profile import Configuration, ConfigurationError, Profile
from .contracts.records import DataQuery
from .direct import read, single_source_profile
from .model import Asset, Query
from .provider_catalog import provider_catalog
from .providers.registry import ProviderRegistry
from .routing.plan import describe
from .runtime import ConfiguredClient


def _observation_store(args):
    if args.environment and not args.observations:
        raise ValueError("--environment requires --observations PATH")
    return ObservationStore(args.observations, args.environment or "local") if args.observations else None


def _store_options(parser):
    parser.add_argument("--observations", metavar="PATH", help="Host-local SQLite access observations")
    parser.add_argument("--environment", help="Nonsecret account or terminal label, default: local")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="doridata")
    commands = parser.add_subparsers(dest="command", required=True)
    info = commands.add_parser("describe")
    info.add_argument("--source")
    catalog = commands.add_parser(
        "catalog", help="Read the bundled upstream and installed capability catalog"
    )
    catalog.add_argument("--source")
    catalog.add_argument("--dataset")
    catalog.add_argument("--search")
    _store_options(catalog)
    for command in ("validate", "plan", "doctor", "read"):
        p = commands.add_parser(command)
        if command == "doctor":
            _store_options(p)
        p.add_argument("--config", required=command == "validate")
        p.add_argument("--profile", default="free")
        if command != "validate":
            p.add_argument("--source", required=command in ("doctor", "read"))
            p.add_argument("--symbol", help="Instrument identifier, optional for a directory dataset")
            p.add_argument("--asset", choices=get_args(Asset), required=True)
            p.add_argument("--start", required=True)
            p.add_argument("--end", required=True)
            p.add_argument("--dataset")
            p.add_argument("--basis", choices=("unadjusted", "yahoo_native"))
            p.add_argument("--fields", nargs="+")
    for subcommand in commands.choices.values():
        subcommand.add_argument(
            "--plugin",
            action="append",
            default=[],
            metavar="NAME",
            help="Explicitly enable an installed provider entry point (repeatable)",
        )
    args = parser.parse_args(argv)
    try:
        registry = ProviderRegistry.builtin()
        for name in args.plugin:
            registry.enable_plugin(name)
        if args.command == "describe":
            out = describe(registry, args.source)
        elif args.command == "catalog":
            out = provider_catalog(
                args.source,
                dataset=args.dataset,
                search=args.search,
                observations=_observation_store(args),
                registry=registry,
            )
        else:
            if args.config:
                profile = Configuration.load(args.config).profiles[args.profile]
            elif args.command in ("doctor", "read"):
                profile = single_source_profile(args.source, os.environ)
            else:
                profile = Profile()
            if args.command != "read":
                client = ConfiguredClient(
                    profile,
                    registry=registry,
                    observations=_observation_store(args) if args.command == "doctor" else None,
                )
            if args.command == "validate":
                out = {"status": "ok", "revision": profile.revision}
            else:
                symbol = args.symbol
                if args.asset == "directory":
                    if not args.dataset:
                        raise ValueError("Supply the directory dataset")
                    symbol = symbol or args.dataset.split(".", 1)[0]
                elif not symbol:
                    raise ValueError("Supply the instrument symbol")
                q = Query.daily(
                    symbol,
                    args.start,
                    args.end,
                    asset=args.asset,
                    basis=args.basis
                    or (
                        "yahoo_native"
                        if args.source == "yahoo" and args.asset not in ("rate", "directory")
                        else "unadjusted"
                    ),
                )
                default_dataset = (
                    f"us.{q.asset}.quote_history"
                    if q.market == "US" and q.asset in ("etf", "index")
                    else f"{q.region}.{q.asset}.daily"
                )
                request = DataQuery(q, args.dataset or default_dataset, tuple(args.fields or ()))
                if args.command == "read":
                    with redirect_stdout(sys.stderr):
                        result = read(
                            request.dataset,
                            source=args.source,
                            symbol=q.symbol,
                            start=q.start,
                            end=q.end,
                            basis=q.basis,
                            fields=request.fields,
                            registry=registry,
                            profile=profile,
                        )
                    out = {
                        "status": result.status,
                        "source": result.source,
                        "dataset": result.dataset,
                        "run_id": result.run_id,
                        "rows": result.rows,
                        "attempts": result.attempts,
                    }
                elif args.command == "doctor":
                    # Vendor SDKs may print session banners. Preserve JSON-only stdout for CLI consumers.
                    with redirect_stdout(sys.stderr):
                        out = client.doctor(request, args.source)
                else:
                    out = client.plan(request, sources=(args.source,) if args.source else None)
    except ConfigurationError as exc:
        print(json.dumps({"status": "invalid", "issues": [asdict(i) for i in exc.issues]}), file=sys.stderr)
        return 2
    except (ValueError, KeyError, OSError) as exc:
        print(json.dumps({"status": "invalid", "message": str(exc)}), file=sys.stderr)
        return 2
    print(json.dumps(out, ensure_ascii=True, default=lambda v: asdict(v) if is_dataclass(v) else str(v)))
    return 0 if args.command not in ("doctor", "read") or out["status"] in ("ok", "observed_empty") else 1


if __name__ == "__main__":
    sys.exit(main())
