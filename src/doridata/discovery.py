"""Compare upstream declarations separately from locally installed adapters and private entitlements."""

from __future__ import annotations

import argparse
import ast
import hashlib
import io
import json
import re
from datetime import UTC, datetime
from html.parser import HTMLParser
from importlib.resources import files
from pathlib import Path
from zipfile import BadZipFile, ZipFile

import httpx

from .providers.registry import ProviderRegistry
from .providers.tushare.directory import DIRECTORY_URL, Directory

TS_ACCESS = "https://tushare.pro/document/1?doc_id=290"
QMT_DOC = "https://dict.thinktrader.net/nativeApi/xtdata.html"
AK_RELEASE = "https://pypi.org/pypi/akshare/json"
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


def _akshare(client):
    response = client.get(AK_RELEASE)
    response.raise_for_status()
    release = response.json()
    wheel = next(f for f in release["urls"] if f["packagetype"] == "bdist_wheel")
    asset = client.get(wheel["url"])
    asset.raise_for_status()
    if hashlib.sha256(asset.content).hexdigest() != wheel["digests"]["sha256"]:
        raise ValueError("AKShare wheel digest mismatch")
    with ZipFile(io.BytesIO(asset.content)) as archive:
        tree = ast.parse(archive.read("akshare/__init__.py"))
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
    if "fund_etf_hist_sina" not in exports or "stock_zh_a_hist_sina" not in exports:
        raise ValueError("AKShare public SDK interface not recognized")
    return exports, "https://pypi.org/project/akshare/" + release["info"]["version"] + "/"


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


COLLECTORS = {"tushare": _tushare, "akshare": _akshare, "qmt": _qmt}


def baseline():
    return json.loads(files("doridata").joinpath("data", "upstream.json").read_text(encoding="utf-8"))


def implemented():
    return {
        d.name: {
            p.dataset: {"endpoint": p.endpoint, "upstream": d.origin, "access": "standard_and_native"}
            for p in d.products
        }
        for d in ProviderRegistry.builtin().definitions
    }


def changes(before, after):
    result = []
    for source in sorted(before["sources"].keys() | after["sources"].keys()):
        old = before["sources"].get(source, {}).get("entries", {})
        new = after["sources"].get(source, {}).get("entries", {})
        for key in sorted(old.keys() | new.keys()):
            if old.get(key) != new.get(key):
                result.append({"source": source, "id": key, "before": old.get(key), "after": new.get(key)})
    return result


def refresh(before, client, *, collectors=None, checked_at=None):
    if before.get("schema") != SCHEMA:
        raise ValueError("Unsupported catalog snapshot")
    now = checked_at or datetime.now(UTC).isoformat(timespec="seconds")
    sources = before["sources"].copy()
    for source, collect in (COLLECTORS if collectors is None else collectors).items():
        previous = sources.get(source, {"entries": {}, "last_success": None})
        try:
            entries, origin = collect(client)
            if not entries:
                raise ValueError("Source returned an empty directory")
        except (httpx.HTTPError, ValueError, KeyError, StopIteration, BadZipFile, SyntaxError) as exc:
            sources[source] = {**previous, "checked_at": now, "state": "stale", "error": type(exc).__name__}
        else:
            sources[source] = {
                "origin": origin,
                "checked_at": now,
                "last_success": now,
                "state": "observed",
                "entries": entries,
            }
    return {"schema": SCHEMA, "revision": now, "sources": sources}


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
