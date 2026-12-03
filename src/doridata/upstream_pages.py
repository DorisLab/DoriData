"""Catalog only the published navigation sections. Quotes, articles and account pages are out of scope."""

from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

SINA = "https://vip.stock.finance.sina.com.cn/mkt/"
EASTMONEY = "https://quote.eastmoney.com/center/"
TDX_MARKET = "https://help.tdx.com.cn/quant/docs/markdown/mindoc-1ctuhthaq5qmg/mindoc-1h10g60jt68sc.html"
TDX_FINANCE = "https://help.tdx.com.cn/quant/docs/markdown/TdxQuant.md/mindoc-1h10m001ic888.html"


class SectionLinks(HTMLParser):
    def __init__(self, sections):
        super().__init__()
        self.sections = sections
        self.links = []
        self.tag = self.group = self.href = None
        self.depth = 0
        self.label = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if self.tag is None:
            for key in (attributes.get("class") or "").split():
                if key in self.sections:
                    self.tag, self.group, self.depth = tag, self.sections[key], 1
                    break
        elif tag == self.tag:
            self.depth += 1
        elif tag == "a":
            self.href = attributes.get("href")
            self.label = []

    def handle_data(self, text):
        if self.href:
            self.label.append(text)

    def handle_endtag(self, tag):
        if tag == self.tag:
            self.depth -= 1
            if not self.depth:
                self.tag = self.group = self.href = None
        elif tag == "a" and self.href:
            self.links.append((self.group, self.href, " ".join("".join(self.label).split())))
            self.href = None


def navigation(client, page, sections, domain, *, marker, encoding="utf-8", path_prefix=""):
    response = client.get(page)
    response.raise_for_status()
    parser = SectionLinks(sections)
    parser.feed(response.content.decode(encoding))
    parser.close()
    if parser.depth:
        raise ValueError("Incomplete provider navigation")
    entries = {}
    for group, href, name in parser.links:
        url = urljoin(page, href)
        parts = urlsplit(url)
        host = parts.hostname or ""
        if not name or parts.scheme not in ("https", "http") or not parts.path.startswith(path_prefix):
            continue
        if host != domain and not host.endswith("." + domain):
            continue
        key = f"nav:{group}:{host}{parts.path}"
        if parts.query:
            key += "?" + parts.query
        if parts.fragment:
            key += "#" + parts.fragment
        entries[key] = {"name": name, "group": group, "url": url, "kind": "published_navigation"}
    if not any(marker in entry["name"] for entry in entries.values()):
        raise ValueError("Provider navigation not recognized")
    return entries


def sina(client):
    return navigation(
        client, SINA, {"top_nav": "markets"}, "sina.com.cn", marker="港股", encoding="gb18030"
    ), SINA


def eastmoney(client):
    sections = {"topquote_tglinks": "quotes", "topquote_tglinks2": "data"}
    entries = navigation(client, EASTMONEY, sections, "eastmoney.com", marker="个股")
    if {item["group"] for item in entries.values()} != set(sections.values()):
        raise ValueError("Missing Eastmoney market or data directory")
    return entries, EASTMONEY


def tdx(client):
    entries = {}
    for page, group, marker in (
        (TDX_MARKET, "market", "get_market_data"),
        (TDX_FINANCE, "financial", "get_financial_data"),
    ):
        prefix = urlsplit(page).path.rsplit("/", 1)[0] + "/"
        entries.update(
            navigation(client, page, {"sidebar": group}, "tdx.com.cn", marker=marker, path_prefix=prefix)
        )
    return entries, TDX_MARKET
