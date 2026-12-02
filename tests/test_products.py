import json
import unittest
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from doridata import ConfiguredClient, DataQuery, FactJournal, Profile, Query
from doridata.providers.baostock.events import PRODUCTS
from doridata.transport.http import HttpTransport


class ProductTests(unittest.TestCase):
    def test_reparse_preserves_product_and_reports_tampered_original(self):
        from unittest.mock import Mock

        from doridata import EvidenceError, RunArchive

        req = DataQuery(
            Query.daily("600519.SH", "2025-06-17", "2025-06-17", asset="stock"),
            "cn.stock.adjustment",
            ("adj_factor",),
        )
        handler = Mock(
            return_value=httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "fields": ["ts_code", "trade_date", "adj_factor"],
                        "items": [["600519.SH", "20250617", "3.0100"]],
                    },
                },
            )
        )
        with TemporaryDirectory() as temp:
            archive = RunArchive(temp)
            client = ConfiguredClient(
                Profile.model_validate({"providers": {"tushare": {"points": 2000}}}),
                env={"TUSHARE_TOKEN": "fake"},
                evidence=archive.keep,
                http=HttpTransport(transport=httpx.MockTransport(handler)),
            )
            result = client.collect(req)
            self.assertEqual(archive.reparse_product(result), result.rows)
            self.assertEqual(handler.call_count, 1)
            raw = next(
                Path(temp).joinpath("objects").rglob(result.attempts[0].artifacts[0].sha256 + "*"), None
            )
            if raw is None:
                raw = next(p for p in Path(temp, "objects").rglob("*") if p.is_file())
            raw.write_bytes(b"bad")
            with self.assertRaises(EvidenceError):
                archive.reparse_product(result)

    def test_same_payment_deduplicated_and_disputed_pre_tax_zero_retained_as_unknown(self):
        spec = next(p for p in PRODUCTS if p.dataset == "cn.etf.dividends")
        fields = [f.native for f in spec.fields]
        example = {
            "code": "sh.510300",
            "dividOperateDate": "2025-06-18",
            "dividPlanDate": "2025-06-11",
            "dividRegistDate": "2025-06-17",
            "dividPayDate": "2025-06-27",
            "dividCashPsAfterTax": "0.088",
        }
        original = [example.get(f, "") for f in fields]
        second = original.copy()
        second[fields.index("dividCashPsBeforeTax")] = "0"
        body = json.dumps({"fields": fields, "rows": [original, second]}).encode()
        q = Query.daily("510300.SH", "2025-06-01", "2025-06-30", asset="etf")
        client = ConfiguredClient(Profile())
        with (
            patch("doridata.routing.plan.find_spec", return_value=True),
            patch("doridata.providers.baostock.events._download", return_value=body),
        ):
            req = DataQuery(q, spec.dataset, ("after_tax_text", "cash_before_tax"))
            result = client.collect(req, sources=("baostock",))
            self.assertEqual((result.status, len(result.rows)), ("partial", 1))
            row = result.rows[0]
            self.assertEqual(row.values, {"after_tax_text": "0.088", "cash_before_tax": None})
            self.assertEqual(row.missing, {"cash_before_tax": "native_variants_disagree"})
            self.assertEqual(
                client.collect(replace(req, fields=("after_tax_text",)), sources=("baostock",)).status, "ok"
            )

    def test_payment_uses_implementation_notice_and_preserves_disputed_proposal_dates(self):
        from doridata import RunArchive
        from doridata.source import EvidenceError

        rows = [
            ("20250403", "20250626", "20250620", "27.673"),
            ("20250520", "20250626", "20250620", "27.673"),
            ("20250521", "20250630", "20250621", "1.00"),
        ]

        def response(request):
            fields = json.loads(request.content)["fields"].split(",")
            items = []
            for proposal, payment, notice, cash in rows:
                native = dict(
                    ts_code="600519.SH",
                    end_date="20241231",
                    ann_date=proposal,
                    record_date="20250625",
                    ex_date="20250626",
                    pay_date=payment,
                    imp_ann_date=notice,
                    div_proc="实施",
                    cash_div_tax=cash,
                )
                items.append([native.get(field) for field in fields])
            return httpx.Response(200, json={"code": 0, "data": {"fields": fields, "items": items}})

        profile = Profile.model_validate({"providers": {"tushare": {"endpoints": ["dividend"]}}})
        request = DataQuery(
            Query.daily("600519.SH", "2025-06-26", "2025-06-26", asset="stock"),
            "cn.stock.dividends",
            ("pay_date", "cash_div_tax"),
        )
        with TemporaryDirectory() as tmp:
            archive = RunArchive(tmp)
            client = ConfiguredClient(
                profile,
                env={"TUSHARE_TOKEN": "test"},
                evidence=archive.keep,
                http=HttpTransport(transport=httpx.MockTransport(response)),
            )
            result = client.collect(request, sources=("tushare",))
            self.assertEqual(result.status, "ok")
            self.assertEqual(
                [r.values["cash_div_tax"] for r in result.rows], [Decimal("27.673"), Decimal("1")]
            )
            self.assertEqual(archive.reparse_product(result), result.rows)
            first = result.rows[0]
            wrong = replace(
                first, origins={"pay_date": replace(first.origins["pay_date"], schema_version="1")}
            )
            with self.assertRaisesRegex(EvidenceError, "product schema"):
                archive.reparse_product(replace(result, rows=(wrong,)))

            result = client.collect(
                replace(request, fields=("ann_date", "cash_div_tax")), sources=("tushare",)
            )
            self.assertEqual(result.status, "partial")
            self.assertEqual(result.rows[0].missing, {"ann_date": "native_variants_disagree"})
            self.assertEqual(result.rows[0].announced_on.isoformat(), "2025-06-20")
            self.assertEqual(archive.reparse_product(result), result.rows)

            rows[:] = [(proposal, payment, None, cash) for proposal, payment, _, cash in rows[:2]]
            unknown_notice = client.collect(request, sources=("tushare",))
            self.assertEqual((unknown_notice.status, len(unknown_notice.rows)), ("partial", 1))
            self.assertIsNone(unknown_notice.rows[0].values["cash_div_tax"])
            self.assertEqual(unknown_notice.rows[0].missing["cash_div_tax"], "incomplete_payment_identity")
            self.assertEqual(archive.reparse_product(unknown_notice), unknown_notice.rows)

    def test_financial_revision_and_announcement_do_not_backdate_availability(self):
        observed = [["20250430", "0", "21.38"]]

        def handle(req):
            data = json.loads(req.content)
            fields = data["fields"].split(",")
            self.assertEqual(data["params"]["period"], "20250331")
            rows = []
            for announcement, flag, eps in observed:
                v = {
                    "ts_code": "600519.SH",
                    "end_date": "20250331",
                    "ann_date": announcement,
                    "update_flag": flag,
                    "eps": eps,
                }
                rows.append([v.get(k) for k in fields])
            return httpx.Response(200, json={"code": 0, "data": {"fields": fields, "items": rows}})

        p = Profile.model_validate({"providers": {"tushare": {"points": 2000}}})
        q = DataQuery(
            Query.daily("600519.SH", "2025-03-31", "2025-03-31", asset="stock"),
            "cn.stock.financials",
            ("eps",),
        )
        with TemporaryDirectory() as tmp:
            client = ConfiguredClient(
                p,
                env={"TUSHARE_TOKEN": "fake"},
                journal=FactJournal(Path(tmp) / "facts.sqlite"),
                http=HttpTransport(transport=httpx.MockTransport(handle)),
            )
            first = client.collect(q)
            observed.append(["20251101", "1", "22.01"])
            updated = client.collect(q)
            self.assertEqual(
                client.collect(replace(q, as_of=datetime(2025, 5, 1, tzinfo=UTC))).status,
                "not_observed_as_of",
            )
            self.assertEqual(
                client.collect(replace(q, as_of=first.observed_at)).rows[0].values["eps"], Decimal("21.38")
            )
            later = client.collect(replace(q, as_of=updated.observed_at))
            self.assertEqual(len(later.rows), 1)
            self.assertEqual(later.rows[0].values["eps"], Decimal("22.01"))
