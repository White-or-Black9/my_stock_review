"""Generate A-share sentiment data and the offline monitoring dashboard."""

import argparse
import json
from datetime import date, datetime, timedelta
from pathlib import Path

from stock_review.market.config import ROOT, TZ

from .collection import add_hk_short_turnover, collect
from .metrics import calculate, report_window
from .report import export_report


def run(
    cutoff, output, refresh=False, input_file=None, count=100, update_hk_short=False
):
    if update_hk_short:
        saved = output / f"sentiment_{cutoff:%Y%m%d}_{count}d.json"
        bundle = json.loads(saved.read_text())
        rows, errors = bundle["rows"], bundle["errors"]
    else:
        bundle = (
            json.loads(input_file.read_text())
            if input_file
            else collect(cutoff, output, refresh)
        )
        rows, errors = calculate(bundle, count, cutoff.isoformat())
    if not input_file:
        add_hk_short_turnover(rows, errors, bundle, output, count, refresh)
    if not input_file and not update_hk_short and rows:
        from .etf import collect_window

        print("情绪：采集宽基 ETF 份额…", flush=True)
        archive = bundle.get("limit_archive", [])
        window = report_window(rows, archive, count)
        etf_dates = [{"日期": day} for day in bundle["calendar"]]
        try:
            etf = collect_window(output, cutoff.isoformat(), etf_dates, window, refresh)
        except (ValueError, OSError) as exc:
            errors["宽基ETF份额"] = str(exc)
        else:
            for index in etf["groups"]:
                missing = sum(
                    row[index + "总份额（亿份）"] is None for row in etf["rows"]
                )
                if missing:
                    errors[f"{index}ETF份额覆盖"] = (
                        f"{len(window) - missing}/{len(window)}日有效"
                    )
            errors.update(etf["errors"])
    return export_report(rows, errors, bundle, output, cutoff.isoformat(), count)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--as-of", type=date.fromisoformat)
    p.add_argument("--output", type=Path, default=ROOT / "output" / "sentiment")
    inputs = p.add_mutually_exclusive_group()
    inputs.add_argument(
        "--input", type=Path, help="导入标准历史数据JSON，格式见 docs/sentiment.md"
    )
    inputs.add_argument(
        "--update-hk-short",
        action="store_true",
        help="只补采港股沽空占比并更新已有报告",
    )
    p.add_argument("--refresh", action="store_true")
    args = p.parse_args()
    now = datetime.now(TZ)
    cutoff = args.as_of or (
        now.date() if now.hour >= 19 else now.date() - timedelta(days=1)
    )
    if not args.input:
        from stock_review.market.network import require_network

        if not require_network():
            return 4
    path, payload = run(
        cutoff,
        args.output,
        args.refresh,
        args.input,
        update_hk_short=args.update_hk_short,
    )
    print(
        f"已生成 {path}，已验证{payload['actual_days']}/100交易日；{len(payload['errors'])}个缺项"
    )
    return 2 if payload["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
