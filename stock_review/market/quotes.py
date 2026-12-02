"""Normalize price records from the supported market data sources."""

import math

ALIASES = {
    "date": ["日期", "date", "时间"],
    "close": ["收盘", "收盘价", "close", "latest", "最新价"],
    "volume": ["成交量", "volume"],
    "amount": ["成交额", "amount"],
    "high": ["最高", "最高价", "high"],
    "low": ["最低", "最低价", "low"],
}


def number(value):
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (ValueError, TypeError):
        return None


def normalized(rows, cutoff):
    output = []
    for row in rows or []:
        item = {}
        for key, names in ALIASES.items():
            val = next((row[n] for n in names if n in row), None)
            item[key] = str(val)[:10] if key == "date" else number(val)
        if item["date"] <= cutoff and item["close"] is not None and item["close"] > 0:
            output.append(item)
    return sorted({r["date"]: r for r in output}.values(), key=lambda r: r["date"])
