"""Collect broad-index ETF shares over the sentiment report window."""

import argparse
import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from stock_review.market.collector import Collector
from stock_review.market.quotes import number

INDEX_NAMES = {
    "上证50": "上证50",
    "沪深300": "沪深300",
    "中证500": "中证500",
    "中证1000": "中证1000",
    "科创50": "(?:上证)?科创(?:板)?50",
}


def collect(report_path):
    from .metrics import report_window

    report = json.loads(report_path.read_text())
    report_rows = report["rows"]
    window = report_window(
        report_rows, report.get("limit_archive", []), report["requested_days"]
    )
    return collect_window(
        report_path.parent, report["requested_cutoff"], report_rows, window
    )


def collect_window(out, cutoff, report_rows, window, refresh=False):
    if not window:
        raise ValueError("报告没有已核验的展示交易日")
    dates = [row["日期"] for row in report_rows]
    first = dates.index(window[0]["日期"])
    days = dates[max(0, first - 1) :]
    path = out / f"etf_shares_{cutoff.replace('-', '')}_{len(window)}d.json"
    if path.is_file() and not refresh:
        saved = json.loads(path.read_text())
        if (
            [row["日期"] for row in saved["rows"]] == [row["日期"] for row in window]
            and set(saved["groups"]) == set(INDEX_NAMES)
            and all(
                row.get(index + "总份额（亿份）") is not None
                for row in saved["rows"]
                for index in INDEX_NAMES
            )
            and (
                not first
                or all(
                    saved["rows"][0].get(index + "份额日增减（亿份）") is not None
                    for index in INDEX_NAMES
                )
            )
        ):
            return saved
    collector = Collector(out / "cache" / "public")
    directory = collector.get("etf_names_" + days[-1], "fund_name_em") or []
    if not directory:
        raise ValueError("基金目录采集失败")
    shares = {day: {} for day in days}

    def shanghai(day):
        key = "etf_sse_" + day
        params = {"date": day.replace("-", "")}
        records = collector.get(key, "fund_etf_scale_sse", **params) or []
        if day == days[-1] and (
            refresh or not any(str(row["统计日期"])[:10] == day for row in records)
        ):
            records = (
                collector.get(key, "fund_etf_scale_sse", refresh_cache=True, **params)
                or records
            )
        return records

    def add(records, date_key, allowed_days):
        for item in records:
            day = str(item.get(date_key, ""))[:10]
            if day not in allowed_days:
                continue
            code, value = item["基金代码"], number(item.get("基金份额"))
            if value is not None and value >= 0:
                if code in shares[day]:
                    raise ValueError(f"ETF份额记录重复：{day} {code}")
                shares[day][code] = value

    with ThreadPoolExecutor(max_workers=6) as pool:
        for day, records in zip(days, pool.map(shanghai, days)):
            add(records, "统计日期", {day})
    for offset in range(0, len(days), 10):
        batch = days[offset : offset + 10]
        key = f"etf_szse_{batch[0]}_{batch[-1]}"
        params = {
            "start_date": batch[0].replace("-", ""),
            "end_date": batch[-1].replace("-", ""),
            "symbol": "ETF",
        }
        records = collector.get(key, "fund_scale_daily_szse", **params) or []
        if batch[-1] == days[-1] and (
            refresh or not any(str(row["日期"])[:10] == days[-1] for row in records)
        ):
            records = (
                collector.get(
                    key, "fund_scale_daily_szse", refresh_cache=True, **params
                )
                or records
            )
        add(records, "日期", set(batch))

    known = set().union(*(day.keys() for day in shares.values()))
    groups = {}
    for index, pattern in INDEX_NAMES.items():
        group = {
            item["基金代码"]: item["基金简称"]
            for item in directory
            if item["基金代码"] in known
            and re.match(pattern + "ETF", item["基金简称"])
            and not re.search("联接|增强|指增", item["基金简称"])
        }
        if not group:
            raise ValueError(f"{index} 未匹配到ETF")
        groups[index] = group

    rows = [{"日期": row["日期"]} for row in window]
    previous_days = dict(zip(days[1:], days))
    for index, group in groups.items():
        for row in rows:
            day = row["日期"]
            today, previous = shares[day], shares.get(previous_days.get(day), {})
            valid = group.keys() & today.keys()
            paired = valid & previous.keys()
            row[index + "覆盖"] = f"{len(valid)}/{len(group)}"
            row[index + "总份额（亿份）"] = (
                sum(today[c] for c in group) / 1e8 if len(valid) == len(group) else None
            )
            row[index + "份额日增减（亿份）"] = (
                sum(today[c] - previous[c] for c in group) / 1e8
                if len(paired) == len(group)
                else None
            )
    payload = {
        "groups": groups,
        "rows": rows,
        "errors": collector.errors,
        "sources": collector.sources,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2))
    print(path)
    for index in groups:
        print(
            index,
            len(groups[index]),
            sum(row[index + "总份额（亿份）"] is not None for row in rows),
            rows[-1][index + "总份额（亿份）"],
            rows[-1][index + "份额日增减（亿份）"],
        )
    return payload


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    collect(parser.parse_args().report)
