import argparse
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from stock_review.market.quotes import normalized
from stock_review.sentiment.legacy_review import (
    breadth,
    build,
    efficiency,
    overhang,
    resonance,
    trend,
)


class ReviewTests(unittest.TestCase):
    def test_strict_breadth_and_missing_quote(self):
        quotes = [
            {"代码": str(i), "涨跌幅": v}
            for i, v in enumerate([5, 5.01, -5, -5.01, None])
        ]
        out = breadth(quotes, {str(i).zfill(6) for i in range(6)})
        self.assertEqual((out["涨超5%"], out["跌超5%"], out["缺失样本"]), (1, 1, 2))

    def test_filter_future_and_sort_dates(self):
        rows = [
            {"date": "2026-11-30", "close": 3},
            {"date": "2026-11-27", "close": 2},
            {"date": "2026-11-26", "close": 1},
        ]
        self.assertEqual([r["close"] for r in normalized(rows, "2026-11-27")], [1, 2])

    def test_hk_latest_column(self):
        self.assertEqual(
            normalized([{"date": "2026-11-27", "latest": 99}], "2026-11-27")[0][
                "close"
            ],
            99,
        )

    def test_streak_and_flat_day(self):
        out = trend(
            [
                {"date": str(i), "close": v}
                for i, v in enumerate([100, 99, 101, 102, 103, 104])
            ]
        )
        self.assertEqual(out["连续同向天数"], 4)
        self.assertEqual(
            trend([{"date": str(i), "close": 100} for i in range(6)])["方向"], "平"
        )

    def test_resonance_requires_complete_sample(self):
        self.assertEqual(resonance([1, None, 2]), "数据不足")
        self.assertEqual(resonance([1, 2, 3]), "上涨共振")

    def test_intraday_reversal_is_less_smooth(self):
        self.assertEqual(efficiency([1, 2, 3, 4]), 1)
        self.assertLess(efficiency([1, 3, 2, 4]), 1)

    def test_overhang_not_actual_positions_and_insufficient_history(self):
        rows = [{"close": 20, "high": 20, "low": 20, "volume": 100} for _ in range(59)]
        rows.append({"close": 10, "high": 10, "low": 10, "volume": 100})
        self.assertAlmostEqual(overhang(rows)["上方成交量占比%"], 59 / 60 * 100)
        with self.assertRaises(ValueError):
            overhang(rows[:59])


class PipelineTests(unittest.TestCase):
    def test_no_network_produces_explicit_partial_report(self):
        with TemporaryDirectory() as directory:
            args = argparse.Namespace(
                config=None, as_of=None, output=Path(directory), refresh=False
            )
            with patch(
                "stock_review.sentiment.legacy_review.Collector.get", return_value=None
            ):
                self.assertEqual(build(args), 2)
            files = list(Path(directory).glob("daily_review_*.json"))
            self.assertEqual(len(files), 1)
            data = json.loads(files[0].read_text())
            self.assertEqual(data["status"], "partial")
            self.assertIn("交易日期", data["errors"])
            self.assertIn(
                "日期尚未获行情确认", files[0].with_suffix(".html").read_text()
            )
            self.assertTrue(files[0].with_suffix(".md").exists())


if __name__ == "__main__":
    unittest.main()
