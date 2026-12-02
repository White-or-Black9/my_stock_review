"""Calculate sentiment indicators from dated market records."""

import re
from datetime import date

from stock_review.market.quotes import number

from .constants import SERIES


def iso(value):
    s = str(value)[:10]
    if re.fullmatch(r"\d{8}", s):
        s = f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return date.fromisoformat(s).isoformat()


def positive(value):
    n = number(value)
    return n if n is not None and n > 0 else None


def weighted_basis(contracts, spot, prefix, weight="open_interest"):
    if positive(spot) is None:
        raise ValueError("同日现货收盘缺失或非正数")
    matched = [
        r
        for r in contracts
        if re.fullmatch(prefix + r"\d{4}", str(r.get("symbol", "")).upper())
    ]
    if not matched:
        raise ValueError(f"{prefix}无合约数据")
    if len({r["symbol"] for r in matched}) != len(matched):
        raise ValueError("合约重复")
    if len(matched) != 4:
        raise ValueError(
            f"{prefix}应有4个挂牌到期月，实际{len(matched)}个；拒绝部分合约冒充全合约"
        )
    pairs = []
    for r in matched:
        w, p = number(r.get(weight)), positive(r.get("close"))
        if w is None or w < 0 or p is None:
            raise ValueError("合约收盘价或持仓权重缺失")
        pairs.append((p, w))
    total = sum(w for p, w in pairs)
    if total <= 0:
        raise ValueError("持仓权重合计为零")
    price = sum(p * w for p, w in pairs) / total
    return {
        "加权期货价": price,
        "基差点": float(spot) - price,
        "基差率%": (1 - price / float(spot)) * 100,
        "合约数": len(pairs),
        "总持仓量": total,
    }


def high_counts(days, prices, memberships, index, expected):
    """memberships: index/code/start/end；价格为同次采集的统一复权尺度。"""
    lookup = {}
    for row in prices:
        key = (str(row["code"]), iso(row["date"]))
        if key in lookup:
            raise ValueError(f"重复股价 {key}")
        lookup[key] = positive(row.get("adjusted_high"))
    entries = [r for r in memberships if r["index"] == index]
    result = {}
    for i, day in enumerate(days):
        if i < 20:
            continue
        codes = {
            str(r["code"])
            for r in entries
            if iso(r["start"]) <= day and (not r.get("end") or day < iso(r["end"]))
        }
        good = highs = 0
        for code in codes:
            values = [lookup.get((code, d)) for d in days[i - 20 : i + 1]]
            if any(v is None for v in values):
                continue
            good += 1
            highs += values[-1] >= max(values[:-1])
        # 暴露可评价样本下的已确认家数，完整家数只有全覆盖才发布。
        result[day] = {
            "count": int(highs)
            if len(codes) == expected and good == expected
            else None,
            "known_count": int(highs),
            "eligible": good,
            "members": len(codes),
            "expected": expected,
        }
    return result


def summarize_limits(rows, previous=None):
    if rows is None:
        return None
    sides = {"U": set(), "D": set()}
    for r in rows:
        side = r.get("limit")
        if side in sides:
            code = str(r.get("ts_code", r.get("code", "")))
            if not code:
                raise ValueError("涨跌停记录无证券代码")
            sides[side].add(code)
    if sides["U"] & sides["D"]:
        raise ValueError("同一证券同时出现在涨停与跌停池")
    prev = None if previous is None else summarize_limits(previous)
    return {
        "涨停家数": len(sides["U"]),
        "跌停家数": len(sides["D"]),
        "连续2日及以上涨停家数": len(sides["U"] & prev["_U"]) if prev else None,
        "连续2日及以上跌停家数": len(sides["D"] & prev["_D"]) if prev else None,
        "_U": sides["U"],
        "_D": sides["D"],
    }


def moving_average(values, window=5):
    return [
        sum(values[i - window + 1 : i + 1]) / window
        if i >= window - 1
        and all(v is not None for v in values[i - window + 1 : i + 1])
        else None
        for i in range(len(values))
    ]


def add_margin_balance(rows, history, previous_day=None):
    balances = {row["日期"]: row["融资余额亿元"] for row in history}
    previous = balances.get(previous_day)
    for row in rows:
        current = balances.get(row["日期"])
        row["融资余额亿元"] = current
        row["融资较前日增减亿元"] = (
            current - previous if current is not None and previous is not None else None
        )
        previous = current
    for row, average in zip(
        rows, moving_average([row["融资余额亿元"] for row in rows])
    ):
        row["融资余额亿元 MA5"] = average


def calculate(bundle, count=100, cutoff=None):
    days = [iso(d) for d in bundle.get("calendar", [])]
    if len(days) != len(set(days)) or days != sorted(days):
        raise ValueError("交易日历必须唯一且升序")
    if cutoff:
        days = [d for d in days if d <= cutoff]
    selected = days[-count:]
    errors = dict(bundle.get("collection_errors", {}))
    if len(selected) < count:
        errors["100日覆盖"] = f"仅验证{len(selected)}/{count}个交易日，未补造日期"
    highs = {
        index: high_counts(
            days, bundle.get("prices", []), bundle.get("memberships", []), index, n
        )
        for index, n in [("沪深300", 300), ("中证2000", 2000)]
    }
    rows = []
    for day in selected:
        i = days.index(day)
        row = {"日期": day, **{s: None for s in SERIES}}
        limits = bundle.get("limits", {}).get(day)
        previous = bundle.get("limits", {}).get(days[i - 1]) if i else None
        summary = summarize_limits(limits, previous)
        if summary:
            row.update({k: v for k, v in summary.items() if not k.startswith("_")})
        public = bundle.get("limit_pools", {})
        current_pools = public.get(day, {})
        previous_pools = public.get(days[i - 1], {}) if i else {}
        for side, label in [("U", "涨停"), ("D", "跌停")]:
            if side not in current_pools:
                continue
            current_codes = {r["code"] for r in current_pools[side]}
            row[label + "家数"] = len(current_codes)
            if side in previous_pools:
                previous_codes = {r["code"] for r in previous_pools[side]}
                row["连续2日及以上" + label + "家数"] = len(
                    current_codes & previous_codes
                )
            elif all("streak" in r for r in current_pools[side]):
                row["连续2日及以上" + label + "家数"] = sum(
                    r["streak"] >= 2 for r in current_pools[side]
                )
        for index, n in [("沪深300", 300), ("中证2000", 2000)]:
            h = highs[index].get(
                day,
                {
                    "count": None,
                    "known_count": 0,
                    "eligible": 0,
                    "members": 0,
                    "expected": n,
                },
            )
            row[index + "新高家数"] = h["count"]
            row[index + "已确认新高家数"] = h["known_count"] if h["eligible"] else None
            row[index + "可评价样本"] = h["eligible"]
            row[index + "成分数"] = h["members"]
        for prefix, index in [("IF", "沪深300"), ("IM", "中证1000")]:
            contracts = bundle.get("futures", {}).get(day, [])
            try:
                if any(r.get("date") and iso(r["date"]) != day for r in contracts):
                    raise ValueError("期货数据日期不匹配")
                b = weighted_basis(
                    contracts, bundle.get("spot", {}).get(index, {}).get(day), prefix
                )
                row[prefix + "加权基差点"] = b["基差点"]
                row[prefix + "加权期货价"] = b["加权期货价"]
                row[prefix + "总持仓量"] = b["总持仓量"]
            except ValueError as e:
                errors[prefix + "_" + day] = str(e)
        rows.append(row)
    for s in SERIES:
        averages = moving_average([r[s] for r in rows])
        for r, average in zip(rows, averages):
            r[s + " MA5"] = average
    for s in SERIES:
        valid = sum(r[s] is not None for r in rows)
        if valid < count:
            errors[s + "覆盖"] = f"{valid}/{count}日有效"
    if "margin_balance" in bundle:
        previous_day = (
            days[-len(selected) - 1] if selected and len(days) > len(selected) else None
        )
        add_margin_balance(rows, bundle["margin_balance"], previous_day)
        valid = sum(row["融资余额亿元"] is not None for row in rows)
        if valid < len(rows):
            errors["融资余额覆盖"] = f"{valid}/{len(rows)}日有效"
    return rows, errors


def report_window(rows, archive, count):
    window = rows[-min(100, count) :]
    if archive:
        first_date = min(row["日期"] for row in archive)
        window = [row for row in window if row["日期"] >= first_date]
    return window
