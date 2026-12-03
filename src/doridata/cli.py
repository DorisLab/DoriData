"""JSON CLI for capability discovery, offline configuration and explicit live probes."""

import argparse
import json
import sys
from contextlib import redirect_stdout
from dataclasses import asdict, is_dataclass

from .config.profile import Configuration, ConfigurationError, Profile
from .contracts.records import DataQuery
from .model import Query
from .providers.registry import ProviderRegistry
from .routing.plan import describe
from .runtime import ConfiguredClient


def main(argv=None):
    parser = argparse.ArgumentParser(prog="doridata")
    commands = parser.add_subparsers(dest="command", required=True)
    info = commands.add_parser("describe")
    info.add_argument("--source")
    catalog = commands.add_parser(
        "catalog", help="Read the bundled upstream and installed capability catalog"
    )
    catalog.add_argument("--source")
    for command in ("validate", "plan", "doctor"):
        p = commands.add_parser(command)
        p.add_argument("--config", required=command == "validate")
        p.add_argument("--profile", default="free")
        if command != "validate":
            p.add_argument("--source", required=command == "doctor")
            p.add_argument("--symbol", required=True)
            p.add_argument("--asset", choices=("stock", "etf", "index"), required=True)
            p.add_argument("--start", required=True)
            p.add_argument("--end", required=True)
            p.add_argument("--dataset")
            p.add_argument("--fields", nargs="+")
    args = parser.parse_args(argv)
    try:
        if args.command == "describe":
            out = describe(ProviderRegistry.builtin(), args.source)
        elif args.command == "catalog":
            from .discovery import baseline, implemented

            snapshot, installed = baseline(), implemented()
            names = (args.source,) if args.source else sorted(installed)
            out = {
                "revision": snapshot["revision"],
                "providers": {
                    name: {
                        "installed": installed[name],
                        "upstream": snapshot["sources"].get(name, {"state": "registered_only"}),
                    }
                    for name in names
                },
            }
        else:
            profile = Configuration.load(args.config).profiles[args.profile] if args.config else Profile()
            client = ConfiguredClient(profile)
            if args.command == "validate":
                out = {"status": "ok", "revision": profile.revision}
            else:
                q = Query.daily(args.symbol, args.start, args.end, asset=args.asset)
                default_dataset = (
                    f"us.{q.asset}.quote_history" if q.market == "US" else f"cn.{q.asset}.daily"
                )
                request = DataQuery(q, args.dataset or default_dataset, tuple(args.fields or ()))
                if args.command == "doctor":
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
    return 0 if args.command != "doctor" or out["status"] in ("ok", "observed_empty") else 1


if __name__ == "__main__":
    sys.exit(main())
