"""A paged web feed shares requests and parsing between sync, async and offline replay."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

from ..model import Bar, Query
from ..source import Capture
from ..transport.http import Request


@dataclass(frozen=True)
class Page:
    start: date
    end: date
    request: Request


class DailyEndpoint:
    def pages(self, query: Query) -> Iterable[Page]:
        raise NotImplementedError

    def parse_page(self, query: Query, page: Page, data: object) -> Iterable[Bar]:
        raise NotImplementedError

    def read(self, query: Query, capture: Capture) -> list[Bar]:
        rows = []
        for page in self.pages(query):
            rows.extend(self.parse_page(query, page, capture.http.fetch(page.request, capture)))
        return rows

    async def aread(self, query: Query, capture: Capture) -> list[Bar]:
        rows = []
        for page in self.pages(query):
            data = await capture.http.afetch(page.request, capture)
            rows.extend(self.parse_page(query, page, data))
        return rows
