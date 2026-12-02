"""Run the stock screen from dated price and constituent snapshots."""

import json
from collections import Counter
from decimal import Decimal, InvalidOperation


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def positive(value):
    try:
        value = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("价格缺失或无效") from exc
    if not value.is_finite() or value <= 0:
        raise ValueError("价格缺失或无效")
    return value


def universe(cache, cutoff):
    result = {}
    for symbol, label, total in [
        ("000300", "沪深300", 300),
        ("000905", "中证500", 500),
    ]:
        members = load(cache / f"members_{symbol}_{cutoff}.json")
        codes = {row["成分券代码"] for row in members}
        if (
            len(members) != total
            or len(codes) != total
            or any(
                row["日期"][:10] != cutoff or row["指数代码"] != symbol
                for row in members
            )
        ):
            raise ValueError(f"{label}成分名单日期或数量不符")
        for row in members:
            entry = result.setdefault(row["成分券代码"], (row["成分券名称"], []))
            entry[1].append(label)
    return result


def is_star_market(code):
    return code.startswith(("688", "689"))


def history_days(calendar_path, cutoff):
    days = sorted(
        {row["date"][:10] for row in load(calendar_path) if row["date"][:10] <= cutoff}
    )[-21:]
    if len(days) < 5 or days[-1] != cutoff:
        raise ValueError("市场交易日窗口不完整")
    return days


def screen(cache, industry_path, raw_path, calendar_path, cutoff):
    members = universe(cache, cutoff)
    industries = load(industry_path)
    raw = load(raw_path)
    history = history_days(calendar_path, cutoff)
    days = history[-5:]
    first, last = (day.replace("-", "") for day in (history[0], cutoff))
    records = []
    for code, (name, indexes) in sorted(members.items()):
        industry = industries.get(code, {})
        row = {
            "代码": code,
            "名称": name,
            "指数": "、".join(indexes),
            "行业": industry.get("industry", ""),
            "排除类别": industry.get("exclude", ""),
        }
        records.append(row)
        if is_star_market(code):
            row.update(状态="板块排除", 说明="科创板")
            continue
        if row["排除类别"]:
            row["状态"] = "行业排除"
            continue
        try:
            if not row["行业"]:
                raise ValueError("缺少可核验的行业分类")
            path = cache / f"qfq_{code}_{first}_{last}.json"
            if not path.exists():
                raise ValueError("缺少前复权日线")
            bars = [bar for bar in load(path) if bar["日期"][:10] in days]
            by_day = {bar["日期"][:10]: bar for bar in bars}
            if len(bars) != 5 or sorted(by_day) != days:
                raise ValueError("最近5个市场交易日日线不齐")
            closes = [positive(by_day[day]["收盘"]) for day in days]
            try:
                raw_close = positive(raw.get(code))
            except ValueError as exc:
                raise ValueError("缺少有效的不复权收盘价") from exc
        except (ValueError, KeyError) as exc:
            row.update(状态="未完成", 说明=str(exc))
            continue
        ma5 = sum(closes) / 5
        row.update(
            {
                "不复权收盘价": float(raw_close),
                "前复权收盘价": float(closes[-1]),
                "5日均线": float(ma5),
                "高于5日均线%": float(round((closes[-1] / ma5 - 1) * 100, 4)),
            }
        )
        checks = (raw_close < 100, closes[-1] > ma5)
        row["状态"] = "命中" if all(checks) else "未命中"
        row["说明"] = "、".join(
            label
            for label, passed in zip(
                ("不复权收盘价达到100元", "前复权收盘价未高于5日均线"), checks
            )
            if not passed
        )
    return {
        "交易日": cutoff,
        "窗口": days,
        "统计": dict(Counter(r["状态"] for r in records)),
        "股票": records,
    }
