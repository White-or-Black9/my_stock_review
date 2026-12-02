import json
import unittest
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from stock_review.sentiment.cli import run
from stock_review.sentiment.metrics import (
    calculate,
    high_counts,
    moving_average,
    summarize_limits,
    weighted_basis,
)
from stock_review.sentiment.report import export_report


def contracts(prefix="IF"):
    return [
        {"symbol": prefix + code, "close": price, "open_interest": oi}
        for code, price, oi in [
            ("2612", 110, 1),
            ("2701", 120, 2),
            ("2703", 130, 3),
            ("2706", 140, 4),
        ]
    ]


class SentimentTests(unittest.TestCase):
    def test_live_report_collects_and_renders_etf_in_one_run(self):
        previous, latest = "2026-11-30", "2026-12-01"
        names = ["上证50", "沪深300", "中证500", "中证1000", "科创50"]
        funds = [
            {"基金代码": str(510000 + i), "基金简称": name + "ETF"}
            for i, name in enumerate(names)
        ]

        def etf_feed(key, function, **kwargs):
            if function == "fund_name_em":
                return funds
            if function == "fund_etf_scale_sse":
                day = date.fromisoformat(kwargs["date"]).isoformat()
                amount = 2e8 if day == latest else 1e8
                return [dict(fund, 统计日期=day, 基金份额=amount) for fund in funds]
            return []

        bundle = {
            "calendar": [previous, latest],
            "limit_archive": [{"日期": latest, "涨停家数": 1, "跌停家数": 0}],
        }
        with TemporaryDirectory() as directory:
            output = Path(directory)
            with (
                patch("stock_review.sentiment.cli.collect", return_value=bundle),
                patch("stock_review.sentiment.cli.add_hk_short_turnover"),
                patch("stock_review.sentiment.etf.Collector.get", side_effect=etf_feed),
            ):
                page, _ = run(date.fromisoformat(latest), output, count=1)
            self.assertIn('id="etf"', page.read_text())
            etf = json.loads((output / "etf_shares_20261201_1d.json").read_text())
            self.assertEqual([row["日期"] for row in etf["rows"]], [latest])
            for name in names:
                self.assertEqual(etf["rows"][0][name + "总份额（亿份）"], 2)
                self.assertEqual(etf["rows"][0][name + "份额日增减（亿份）"], 1)

    def test_basis_uses_all_contracts_and_oi(self):
        x = weighted_basis(contracts(), 100, "IF")
        self.assertEqual(x["加权期货价"], 130)
        self.assertEqual(x["基差点"], -30)
        self.assertAlmostEqual(x["基差率%"], -30)

    def test_basis_rejects_partial_contracts_duplicate_and_missing_weight(self):
        with self.assertRaises(ValueError):
            weighted_basis(contracts()[:3], 100, "IF")
        bad = contracts()
        bad[0]["open_interest"] = None
        with self.assertRaises(ValueError):
            weighted_basis(bad, 100, "IF")
        with self.assertRaises(ValueError):
            weighted_basis(contracts() + contracts()[:1], 100, "IF")

    def test_missing_is_not_zero_and_flat_series_ma(self):
        self.assertEqual(moving_average([1, None, 1, 1, 1, 1]), [None] * 6)
        self.assertEqual(moving_average([0] * 5)[-1], 0)

    def test_limit_dedup_streak_and_missing_previous_day(self):
        prev = [{"ts_code": "a", "limit": "U"}, {"ts_code": "b", "limit": "D"}]
        now = prev + [prev[0], {"ts_code": "c", "limit": "U"}]
        x = summarize_limits(now, prev)
        self.assertEqual(
            (x["涨停家数"], x["跌停家数"], x["连续2日及以上涨停家数"]), (2, 1, 1)
        )
        self.assertIsNone(summarize_limits(now)["连续2日及以上涨停家数"])
        self.assertEqual(summarize_limits([])["跌停家数"], 0)
        self.assertIsNone(summarize_limits(None))

    @patch("requests.get")
    def test_public_limit_pool_requires_exact_date_even_when_empty(self, get):
        from stock_review.market.public_sources import limit_pool

        response = get.return_value
        response.json.return_value = {
            "rc": 0,
            "data": {"qdate": 20261127, "pool": [], "tc": 0},
        }
        self.assertEqual(
            limit_pool("20261127", "D"), [{"date": "20261127", "rows": []}]
        )
        with self.assertRaisesRegex(ValueError, "日期"):
            limit_pool("20261126", "D")

    def test_public_limit_counts_preserve_partial_sides(self):
        days = ["2026-11-26", "2026-11-27"]
        rows, _ = calculate(
            {
                "calendar": days,
                "limit_pools": {days[1]: {"U": [{"code": "000001", "streak": 2}]}},
            },
            count=2,
        )
        self.assertEqual(rows[1]["连续2日及以上涨停家数"], 1)
        self.assertIsNone(rows[1]["跌停家数"])

    @patch("requests.get")
    def test_margin_history_joins_shenzhen_and_shanghai_only(self, get):
        from unittest.mock import Mock

        from stock_review.market.public_sources import margin_balance_history

        pages = [
            [("2026-11-27", "007", 1100), ("2026-11-26", "007", 1000)],
            [("2026-11-26", "001", 900), ("2026-11-26", "002", 123)],
            [("2026-11-25", "001", 890)],
        ]
        responses = []
        for page in pages:
            response = Mock()
            response.json.return_value = {
                "success": True,
                "result": {
                    "data": [
                        {"DIM_DATE": day, "SCDM": market, "RZYE": balance * 100_000_000}
                        for day, market, balance in page
                    ]
                },
            }
            responses.append(response)
        get.side_effect = responses
        self.assertEqual(
            margin_balance_history("2026-11-27"),
            [
                {"日期": "2026-11-26", "融资余额亿元": 1900},
            ],
        )

    def test_margin_balance_does_not_bridge_missing_sessions(self):
        from stock_review.sentiment.metrics import add_margin_balance

        days = ["2026-11-24", "2026-11-25", "2026-11-26", "2026-11-27"]
        rows = [{"日期": day} for day in days[1:]]
        history = [
            {"日期": day, "融资余额亿元": amount}
            for day, amount in zip((days[0], days[1], days[3]), (100, 103, 106))
        ]
        add_margin_balance(rows, history, previous_day=days[0])
        self.assertEqual([row["融资余额亿元"] for row in rows], [103, None, 106])
        self.assertEqual([row["融资较前日增减亿元"] for row in rows], [3, None, None])

    def test_high_counts_ties_and_excludes_today_and_membership_effective_dates(self):
        days = [(date(2026, 1, 1) + timedelta(days=i)).isoformat() for i in range(22)]
        prices = [
            {"code": "a", "date": d, "adjusted_high": 100 if i < 20 else 101}
            for i, d in enumerate(days)
        ]
        members = [{"index": "沪深300", "code": "a", "start": days[0], "end": days[-1]}]
        x = high_counts(days, prices, members, "沪深300", 1)
        self.assertEqual(x[days[20]]["count"], 1)
        self.assertIsNone(x[days[21]]["count"])
        members[0]["end"] = ""
        self.assertEqual(
            high_counts(days, prices, members, "沪深300", 1)[days[21]]["count"], 1
        )
        prices[-1]["adjusted_high"] = 100
        self.assertEqual(
            high_counts(days, prices, members, "沪深300", 1)[days[21]]["count"], 0
        )
        self.assertIsNone(
            high_counts(days, prices[:-2], members, "沪深300", 1)[days[20]]["count"]
        )

    def test_full_100_day_export_and_gaps(self):
        # Synthetic fixtures exist only in the temporary test directory, never market output.
        days = []
        d = date(2026, 5, 1)
        while len(days) < 120:
            if d.weekday() < 5:
                days.append(d.isoformat())
            d += timedelta(days=1)
        memberships = []
        prices = []
        for index, n in [("沪深300", 300), ("中证2000", 2000)]:
            for i in range(n):
                code = index + str(i)
                memberships.append(
                    {"index": index, "code": code, "start": days[0], "end": ""}
                )
                prices.extend(
                    {"code": code, "date": day, "adjusted_high": 100 + j}
                    for j, day in enumerate(days)
                )
        bundle = {
            "calendar": days,
            "memberships": memberships,
            "prices": prices,
            "limits": {d: [] for d in days},
            "futures": {d: contracts() + contracts("IM") for d in days},
            "spot": {
                index: {d: 100 for d in days} for index in ["沪深300", "中证1000"]
            },
        }
        rows, errors = calculate(bundle)
        self.assertEqual(len(rows), 100)
        self.assertFalse(errors)
        self.assertEqual(rows[0]["沪深300新高家数"], 300)
        self.assertEqual(rows[0]["中证2000新高家数"], 2000)
        with TemporaryDirectory() as directory:
            bundle["member_changes"] = {
                days[-1]: {"IF多头日增减（手）": -14, "IF空头日增减（手）": 7}
            }
            path, payload = export_report(
                rows, errors, bundle, Path(directory), days[-1]
            )
            self.assertEqual(payload["status"], "complete")
            markup = path.read_text()
            self.assertEqual(markup.count("<svg "), 5)
            self.assertNotIn("IF多头日增减（手）", payload["rows"][0])
            self.assertEqual(payload["rows"][-1]["IF多头日增减（手）"], -14)
            self.assertEqual(payload["rows"][-1]["IF空头日增减（手）"], 7)
            self.assertIn("<circle ", markup)
            self.assertNotIn("<script>", markup)
            self.assertEqual(
                len(
                    path.with_suffix(".csv")
                    .read_text(encoding="utf-8-sig")
                    .splitlines()
                ),
                101,
            )
            self.assertEqual(
                len(json.loads(path.with_suffix(".json").read_text())["rows"]), 100
            )

    def test_empty_calendar_never_fabricates_weekdays(self):
        rows, errors = calculate({"calendar": []})
        self.assertEqual(rows, [])
        self.assertIn("100日覆盖", errors)


if __name__ == "__main__":
    unittest.main()


class PublicFallbackTests(unittest.TestCase):
    def test_snapshot_never_relabeled_as_historical(self):
        from stock_review.market.public_sources import parse_cffex_snapshot

        markup = "<table><tr><th>合约</th><th>最新价</th><th>最新持仓</th><th>成交量</th><th>更新时间</th></tr><tr><td>沪深300(IF2612)</td><td>4075</td><td>191400</td><td>159665</td><td>2026-11-27 15:00:07</td></tr></table>"
        self.assertEqual(parse_cffex_snapshot(markup, "2026-11-27")[0]["close"], 4075)
        with self.assertRaises(ValueError):
            parse_cffex_snapshot(markup, "2026-11-26")
