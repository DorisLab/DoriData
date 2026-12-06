"""Read the public Fuyao product documentation index without a credential."""

from __future__ import annotations

import re

import httpx

from .api import ORIGIN

INDEX_URL = ORIGIN + "/llms.txt"
DOC_LINK = re.compile(
    r"^-\s+\[([^\]\n]+)\]\((https://fuyao\.aicubes\.cn/docs/api-reference/([a-z0-9-]+)/)\):",
    re.MULTILINE,
)
REQUIRED = frozenset(
    {"prices", "fund-market", "corporate-actions", "fund-performance", "fund-corporate-actions"}
)


def discover(client: httpx.Client) -> tuple[dict[str, dict[str, str]], str]:
    response = client.get(INDEX_URL)
    response.raise_for_status()
    rows = {
        slug: {"name": name, "url": url, "kind": "api_document"}
        for name, url, slug in DOC_LINK.findall(response.content.decode("utf-8-sig"))
    }
    if not REQUIRED.issubset(rows):
        raise ValueError("Incomplete Fuyao API documentation index")
    return {f"doc:{slug}": entry for slug, entry in rows.items()}, INDEX_URL
