from datetime import UTC, date, datetime

import httpx
import pytest

from doridata.information import Announcement, AnnouncementQuery, Article, NewsQuery, parse_rss, read_rss

NOW = datetime(2026, 12, 21, 8, tzinfo=UTC)
FEED = """<rss><channel><title>新闻</title>
<item><title>公告</title><guid>n1</guid><link>https://example.org/article</link>
<description><![CDATA[<p>文字 &amp; 标点</p><script>ignore()</script>]]></description>
<pubDate>Mon, 21 Dec 2026 16:00:00 +0800</pubDate></item>
<item><title>只有日期</title><pubDate>2026-12-21 12:00:00</pubDate></item>
</channel></rss>"""


def test_explicit_clock_and_offline_parse():
    report, unknown = parse_rss(FEED.encode())
    assert report.published_at == NOW and report.source_key == "n1"
    assert report.content == "文字 & 标点"
    assert parse_rss(FEED.replace("文字 ", "文字    \t"))[0] == report
    assert unknown.published_at is None and unknown.publication_hint == "2026-12-21 12:00:00"
    assert parse_rss(FEED, query=NewsQuery(NOW, NOW)) == (report,)
    assert parse_rss(FEED, query=NewsQuery(NOW, NOW, "other")) == ()
    assert parse_rss(FEED.replace("Mon, 21 Dec 2026 16:00:00 +0800", NOW.isoformat()))[0].published_at == NOW
    assert parse_rss(FEED.replace("Mon, 21 Dec 2026 16:00:00 +0800", "bad"))[0].published_at is None


@pytest.mark.parametrize("bad", ["<!DOCTYPE rss><rss/>", "<html/>", "<rss>", "<rss><channel/></rss>"])
def test_bad_source_fails_visible(bad):
    with pytest.raises(ValueError):
        parse_rss(bad)


def test_only_one_bounded_feed_request(monkeypatch):
    seen = []

    def fetch(request):
        seen.append(str(request.url))
        return httpx.Response(200, content=FEED.encode())

    url = "https://example.org/feed"
    with httpx.Client(transport=httpx.MockTransport(fetch)) as client:
        assert read_rss(url, client=client) == parse_rss(FEED)
        assert seen == [url]
        monkeypatch.setattr("doridata.information.MAX_FEED_BYTES", 24)
        with pytest.raises(ValueError, match="large"):
            read_rss(url, client=client)
        with pytest.raises(ValueError):
            read_rss("https://key@example.org/", client=client)


def test_queries_and_announcement_contract():
    today = date(2026, 12, 21)
    q = AnnouncementQuery(today, today, ("600000.SH",))
    record = Announcement(source="x", announcement_id="42", symbol=q.symbols[0], issuer_id="id",
                          issuer_name="example", title="更正", disclosed_on=today, url="https://example.org/a")
    assert record.published_at is None
    with pytest.raises(ValueError):
        AnnouncementQuery(today, today, ("a", "a"))
    with pytest.raises(ValueError):
        NewsQuery(NOW.replace(tzinfo=None), NOW)
    with pytest.raises(ValueError):
        Article(source="x", source_key="", title="y", content="")
