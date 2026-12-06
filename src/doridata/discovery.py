"""Compare upstream declarations separately from locally installed adapters and private entitlements."""

from __future__ import annotations

import argparse
import ast
import hashlib
import io
import json
import re
import tomllib
from dataclasses import asdict
from datetime import UTC, datetime
from html.parser import HTMLParser
from importlib.resources import files
from pathlib import Path
from zipfile import BadZipFile, ZipFile

import httpx

from .providers.fuyao.catalog import discover as fuyao
from .providers.registry import ProviderRegistry
from .providers.tushare.directory import DIRECTORY_URL, Directory
from .upstream_pages import eastmoney, sina, tdx

TS_ACCESS = "https://tushare.pro/document/1?doc_id=290"
QMT_DOC = "https://dict.thinktrader.net/nativeApi/xtdata.html"
# Fetch field definitions for installed products and previously tracked reference products.
TS_PRODUCTS = (25, 27, 28, 32, 33, 79, 103, 119, 120, 127, 183, 199)
SCHEMA = "doridata.upstream-catalog.v1"


class Document(HTMLParser):
    def __init__(self, body):
        super().__init__()
        self.headers, self.rows, self.codes, self.texts = [], [], [], []
        self._cell = self._row = self._code = None
        self._header = False
        self.feed(body)

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self._row = []
            self._header = False
        elif tag in ("td", "th"):
            self._cell = []
            self._header = self._header or tag == "th"
        elif tag == "code":
            self._code = []

    def handle_data(self, data):
        self.texts.append(data)
        for buf in (self._cell, self._code):
            if buf is not None:
                buf.append(data)

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append(" ".join("".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            (self.headers if self._header else self.rows).append(self._row)
            self._row = None
        elif tag == "code" and self._code is not None:
            self.codes.append("".join(self._code))
            self._code = None


def _text(client, url):
    response = client.get(url)
    response.raise_for_status()
    return response.content.decode("utf-8-sig")


def _tushare(client):
    entries = Directory(_text(client, DIRECTORY_URL)).entries
    for doc_id in TS_PRODUCTS:
        entry = entries.get("doc:" + str(doc_id))
        if not entry:
            continue
        doc = Document(_text(client, entry["url"]))
        body = "\n".join(doc.texts)
        endpoint = re.search(r"接口\s*[：:]\s*(\w+)", body, re.ASCII)
        if endpoint:
            entry["endpoint"] = endpoint[1]
        entry["fields"] = sorted(
            {row[0] for row in doc.rows if len(row) >= 3 and re.fullmatch(r"[a-z]\w*", row[0])}
        )
        entry["conditions"] = [
            s
            for text in doc.texts
            for s in map(str.strip, text.splitlines())
            if re.match(r"^(权限|积分|限量|数据范围|数据起始|更新频率)[：:]", s)
        ]
    access = Document(_text(client, TS_ACCESS))
    headers = {cell for row in access.headers for cell in row}
    if not {"每分钟频次", "包含数据"}.issubset(headers):
        raise ValueError("Tushare entitlement table not recognized")
    for row in access.rows:
        if len(row) >= 3 and row[0]:
            entries["access:" + row[0]] = {"conditions": row[1:], "url": TS_ACCESS}
    return entries, DIRECTORY_URL


def _sdk_exports(client, package):
    response = client.get(f"https://pypi.org/pypi/{package}/json")
    response.raise_for_status()
    release = response.json()
    wheel = next(f for f in release["urls"] if f["packagetype"] == "bdist_wheel")
    asset = client.get(wheel["url"])
    asset.raise_for_status()
    if hashlib.sha256(asset.content).hexdigest() != wheel["digests"]["sha256"]:
        raise ValueError(f"{package} wheel digest mismatch")
    with ZipFile(io.BytesIO(asset.content)) as archive:
        tree = ast.parse(archive.read(f"{package}/__init__.py"))
    exports = {
        alias.asname or alias.name: {"module": node.module}
        for node in tree.body
        if isinstance(node, ast.ImportFrom) and node.module
        for alias in node.names
        if not (alias.asname or alias.name).startswith("_") and alias.name != "*"
    }
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets
        ):
            names = ast.literal_eval(node.value)
            exports = {name: exports.get(name, {}) for name in names}
    return exports, f"https://pypi.org/project/{package}/{release['info']['version']}/"


def _akshare(client):
    exports, origin = _sdk_exports(client, "akshare")
    if not {"fund_etf_hist_sina", "stock_zh_a_hist_sina"}.issubset(exports):
        raise ValueError("AKShare public SDK interface not recognized")
    return exports, origin


def _baostock(client):
    exports, origin = _sdk_exports(client, "baostock")
    if not {"query_history_k_data_plus", "query_dividend_data", "query_adjust_factor"}.issubset(exports):
        raise ValueError("BaoStock public SDK interface not recognized")
    return {key: value for key, value in exports.items() if key.startswith("query_")}, origin


def _qmt(client):
    doc = Document(_text(client, QMT_DOC))
    methods = set()
    for code in doc.codes:
        methods.update(re.findall(r"(?m)^\s*(?:xtdata\.)?([a-z][a-z_0-9]+)\s*\(", code))
        if re.fullmatch(r"(?:get|download|subscribe|unsubscribe|connect|run)_[a-z0-9_]+", code):
            methods.add(code)
    if "get_market_data_ex" not in methods:
        raise ValueError("QMT market data interface not recognized")
    return {n: {"url": QMT_DOC} for n in sorted(methods)}, QMT_DOC


COLLECTORS = {
    "tushare": _tushare,
    "akshare": _akshare,
    "qmt": _qmt,
    "baostock": _baostock,
    "sina": sina,
    "eastmoney": eastmoney,
    "fuyao": fuyao,
    "tdx": tdx,
}


def source_declarations(registry=None):
    builtin = ProviderRegistry.builtin()
    declared = {definition.name: definition for definition in builtin.definitions}
    result = {}
    for definition in (registry if registry is not None else builtin).definitions:
        if definition.catalog_package:
            path = files(definition.catalog_package).joinpath("upstream.toml")
        elif definition is declared.get(definition.name):
            path = files("doridata.providers").joinpath(definition.name, "upstream.toml")
        else:
            result[definition.name] = {"maintenance": "not_declared"}
            continue
        with path.open("rb") as stream:
            result[definition.name] = tomllib.load(stream)
    return result


def baseline():
    return json.loads(files("doridata").joinpath("data", "upstream.json").read_text(encoding="utf-8"))


def implemented(registry=None):
    return {
        d.name: {
            p.dataset: {
                **asdict(p),
                "upstream": d.origin,
                "access": "standard_and_native",
                "parser_version": d.parser_version,
            }
            for p in d.products
        }
        for d in (registry if registry is not None else ProviderRegistry.builtin()).definitions
    }


def public_scope(spec):
    return {
        "maintenance": spec.get("maintenance", "automatic"),
        **{
            key: spec[key]
            for key in ("origin", "evidence", "scope", "access", "history", "reviewed_on")
            if key in spec
        },
    }


def _definition(value):
    if value is None:
        return None
    return {k: v for k, v in value.items() if k != "reviewed_on"}


def changes(before, after):
    result = []
    for source in sorted(before["sources"].keys() | after["sources"].keys()):
        old = before["sources"].get(source, {}).get("entries", {})
        new = after["sources"].get(source, {}).get("entries", {})
        prior = before["sources"].get(source, {}).get("scope")
        current = after["sources"].get(source, {}).get("scope")
        if _definition(prior) != _definition(current):
            result.append(
                {
                    "source": source,
                    "id": "@scope",
                    "kind": "changed" if prior and current else ("added" if current else "removed"),
                    "before": prior,
                    "after": current,
                }
            )
        for key in sorted(old.keys() | new.keys()):
            if _definition(old.get(key)) != _definition(new.get(key)):
                kind = "added" if key not in old else "removed" if key not in new else "changed"
                result.append(
                    {
                        "source": source,
                        "id": key,
                        "kind": kind,
                        "before": old.get(key),
                        "after": new.get(key),
                    }
                )
    return result


def refresh(before, client, *, collectors=None, checked_at=None):
    if before.get("schema") != SCHEMA:
        raise ValueError("Unsupported catalog snapshot")
    now = checked_at or datetime.now(UTC).isoformat(timespec="seconds")
    sources = before["sources"].copy()
    declarations = source_declarations() if collectors is None else {}
    for source, spec in declarations.items():
        if not spec.get("products") or spec.get("maintenance") != "manual":
            continue
        sources[source] = {
            "origin": spec["origin"],
            "checked_at": now,
            "last_success": spec["reviewed_on"],
            "state": "reviewed" if spec["reviewed_on"][:7] == now[:7] else "review_due",
            "entries": reviewed_entries(spec),
        }
    for source, collect in (COLLECTORS if collectors is None else collectors).items():
        previous = sources.get(source, {"entries": {}, "last_success": None})
        try:
            entries, origin = collect(client)
            if not entries:
                raise ValueError("Source returned an empty directory")
        except (httpx.HTTPError, ValueError, KeyError, StopIteration, BadZipFile, SyntaxError) as exc:
            sources[source] = {**previous, "checked_at": now, "state": "stale", "error": type(exc).__name__}
        else:
            entries.update(reviewed_entries(declarations.get(source, {})))
            sources[source] = {
                "origin": origin,
                "checked_at": now,
                "last_success": now,
                "state": "observed",
                "entries": entries,
            }
    for name, spec in declarations.items():
        sources[name] = {**sources[name], "scope": public_scope(spec)}
    return {"schema": SCHEMA, "revision": now, "sources": sources}


def reviewed_entries(spec):
    return {
        product["id"]: {k: v for k, v in product.items() if k != "id"}
        | {
            "kind": "reviewed_product",
            "reviewed_on": spec["reviewed_on"],
        }
        for product in spec.get("products", ())
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--diff", required=True, type=Path)
    args = parser.parse_args(argv)
    before = json.loads(args.previous.read_text(encoding="utf-8")) if args.previous else baseline()
    with httpx.Client(timeout=20, follow_redirects=True) as client:
        after = refresh(before, client)
    report = {
        "revision": after["revision"],
        "changes": changes(before, after),
        "unverified": [s for s, v in after["sources"].items() if v["state"] == "stale"],
        "manual_review_due": [
            {"source": source, "reviewed_on": spec["reviewed_on"], "origin": spec["origin"]}
            for source, spec in source_declarations().items()
            if spec.get("reviewed_on") and spec["reviewed_on"][:7] != after["revision"][:7]
        ],
        "installed": implemented(),
    }
    for path, value in ((args.output, after), (args.diff, report)):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(value, ensure_ascii=False, sort_keys=True, indent=1) + "\n", encoding="utf-8"
        )
    return int(bool(report["unverified"]))


if __name__ == "__main__":
    raise SystemExit(main())
