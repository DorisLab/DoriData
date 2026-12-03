import unittest

import httpx

from doridata.discovery import SCHEMA, TS_ACCESS, _tushare, refresh
from doridata.providers.tushare.directory import DIRECTORY_URL

INDEX = """
<nav class="sidebar"><ul>
  <li><a href="/document/2?doc_id=14">股票数据</a><ul>
    <li><a href="/document/2?doc_id=15">行情数据</a><ul>
      <li><a href="?doc_id=27">历史<b>日线</b></a></li>
    </ul></li>
  </ul></li>
  <li><a href="?doc_id=184">债券专题</a></li>
  <li><a href="https://example.org/document/2?doc_id=99">外站</a></li>
</ul></nav>
<article><a href="?doc_id=14">格式说明</a><a href="?doc_id=99">另见旧文档</a></article>
"""
DAILY = "<p>接口：daily</p><table><tr><td>close</td><td>float</td><td>收盘价</td></tr></table>"
ACCESS = """
<table><tr><th>积分数</th><th>每分钟频次</th><th>范围</th></tr>
  <tr><td>120</td><td>50</td><td>日线</td></tr></table>
<table><tr><th>类型</th><th>包含数据</th><th>频次</th></tr>
  <tr><td>历史分钟</td><td>1分钟</td><td>500</td></tr></table>
"""


def collect(index=INDEX, access=ACCESS):
    pages = {DIRECTORY_URL: index, f"{DIRECTORY_URL}?doc_id=27": DAILY, TS_ACCESS: access}
    transport = httpx.MockTransport(lambda req: httpx.Response(200, text=pages[str(req.url)]))
    with httpx.Client(transport=transport) as client:
        return _tushare(client)


class TushareDirectoryTest(unittest.TestCase):
    def test_official_navigation_titles_hierarchy_and_entitlements(self):
        entries, origin = collect()
        self.assertEqual(origin, DIRECTORY_URL)
        self.assertEqual(
            set(entries), {"doc:14", "doc:15", "doc:27", "doc:184", "access:120", "access:历史分钟"}
        )
        self.assertEqual((entries["doc:14"]["name"], entries["doc:14"]["parents"]), ("股票数据", []))
        self.assertEqual(
            (entries["doc:15"]["kind"], entries["doc:15"]["parents"]), ("category", ["doc:14"])
        )
        day = entries["doc:27"]
        self.assertEqual((day["name"], day["kind"], day["parents"]), ("历史日线", "document", ["doc:15"]))
        self.assertEqual((day["endpoint"], day["fields"]), ("daily", ["close"]))
        self.assertEqual(entries["access:历史分钟"]["url"], TS_ACCESS)

    def test_missing_navigation_or_access_table_preserves_reviewed_entries(self):
        entries, origin = collect()
        snapshot = {"entries": entries, "origin": origin, "state": "observed", "last_success": "earlier"}
        before = {"schema": SCHEMA, "sources": {"tushare": snapshot}}
        for index, access in (
            (DAILY, ACCESS),
            (INDEX.split("</nav>")[0], ACCESS),
            (INDEX, ACCESS.split("</table>")[0] + "</table>"),
        ):
            with self.subTest(index=index):
                after = refresh(before, None, collectors={"tushare": lambda _: collect(index, access)})
                source = after["sources"]["tushare"]
                self.assertEqual(source["state"], "stale")
                self.assertEqual((source["entries"], source["last_success"]), (entries, "earlier"))
