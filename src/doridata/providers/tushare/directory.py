"""Read Tushare's public data directory from its navigation tree."""

from html.parser import HTMLParser
from urllib.parse import parse_qs, urljoin, urlsplit

DIRECTORY_URL = "https://tushare.pro/document/2"


class Directory(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.entries = {}
        self._sidebar = False
        self._items = []
        self._key = None
        self._label = []
        self.feed(html)
        self.close()
        if self._sidebar or self._items:
            raise ValueError("Incomplete Tushare data directory")
        if "doc:27" not in self.entries or not self.entries["doc:27"]["parents"]:
            raise ValueError("Tushare data directory not recognized")

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "nav" and "sidebar" in (attributes.get("class") or "").split():
            self._sidebar = True
        if not self._sidebar:
            return
        if tag == "li":
            self._items.append(None)
        elif tag == "a" and self._items:
            url = urlsplit(urljoin(DIRECTORY_URL, attributes.get("href") or ""))
            ids = parse_qs(url.query).get("doc_id", [])
            if url.hostname != "tushare.pro" or url.path.rstrip("/") != "/document/2":
                return
            if len(ids) == 1 and ids[0].isascii() and ids[0].isdecimal():
                self._key = "doc:" + ids[0]
                self._label = []

    def handle_data(self, data):
        if self._key:
            self._label.append(data)

    def handle_endtag(self, tag):
        if not self._sidebar:
            return
        if tag == "a" and self._key is not None:
            key, self._key = self._key, None
            name = " ".join("".join(self._label).split())
            if not name:
                raise ValueError("Tushare data directory contains an untitled entry")
            url = f"{DIRECTORY_URL}?doc_id={key.removeprefix('doc:')}"
            entry = self.entries.setdefault(
                key, {"name": name, "url": url, "kind": "document", "parents": []}
            )
            self._items[-1] = key
            if len(self._items) > 1:
                parent = self._items[-2]
                if parent is None:
                    raise ValueError("Tushare data directory contains an unidentified parent")
                self.entries[parent]["kind"] = "category"
                if parent not in entry["parents"]:
                    entry["parents"].append(parent)
                    entry["parents"].sort()
        elif tag == "li" and self._items:
            self._items.pop()
        elif tag == "nav":
            self._sidebar = False
