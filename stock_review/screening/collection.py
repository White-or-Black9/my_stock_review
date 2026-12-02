"""Collect Eastmoney industry and daily bars plus dated Tencent closes."""

import argparse
import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

from stock_review.market.collector import Collector
from stock_review.market.network import configure_session

from .strategy import history_days, is_star_market, load, positive, universe

EXCLUDED_BOARDS = {
    "金融": (
        "银行",
        "银行Ⅱ",
        "非银金融",
        "证券Ⅱ",
        "保险Ⅱ",
        "多元金融",
        "金融控股",
        "期货",
        "租赁",
    ),
    "铁路运输": ("铁路运输",),
    "钢铁": ("钢铁",),
    "石油石化": ("石油石化",),
    "煤炭": ("煤炭",),
    "物流": ("物流",),
    "机场运营": ("机场",),
    "港口运营和航运": ("港口", "航运"),
    "高速公路运营": ("高速公路",),
    "燃气": ("燃气Ⅱ",),
    "服装": ("运动服装", "非运动服装"),
    "造纸": ("造纸",),
}


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def quote_closes(codes, stamp):
    symbols = ",".join(
        ("sh" if code.startswith("6") else "sz") + code for code in codes
    )
    with configure_session(requests.Session()) as session:
        response = session.get("https://qt.gtimg.cn/q=" + symbols, timeout=12)
        response.raise_for_status()
    result = {}
    for line in response.text.splitlines():
        fields = line.split("~")
        if (
            len(fields) > 30
            and fields[2] in codes
            and re.fullmatch(stamp + r"\d{6}", fields[30])
        ):
            try:
                result[fields[2]] = str(positive(fields[3]))
            except ValueError:
                pass
    return result


def collect(cutoff, cache, calendar):
    codes = sorted(universe(cache, cutoff))
    stamp = cutoff.replace("-", "")
    dates = history_days(calendar, cutoff)
    start = dates[0].replace("-", "")
    collector = Collector(cache)

    def adjusted(code):
        return collector.get(
            f"qfq_{code}_{start}_{stamp}",
            "stock_zh_a_hist",
            symbol=code,
            period="daily",
            start_date=start,
            end_date=stamp,
            adjust="qfq",
        )

    def raw_fallback(code):
        rows = collector.get(
            f"raw_{code}_{stamp}",
            "stock_zh_a_hist",
            symbol=code,
            period="daily",
            start_date=stamp,
            end_date=stamp,
            adjust="",
        )
        if rows and len(rows) == 1 and rows[0]["日期"][:10] == cutoff:
            return code, rows[0]["收盘"]
        return code, None

    board_list = collector.get("screen_em_boards", "stock_board_industry_name_em")
    board_ids = {row["板块名称"]: row["板块代码"] for row in board_list or []}
    specs = [
        (category, name, board_ids[name])
        for category, names in EXCLUDED_BOARDS.items()
        for name in names
    ]

    def board(spec):
        category, name, board_id = spec
        rows = collector.get(
            f"screen_board_{board_id}_{stamp}",
            "stock_board_industry_cons_em",
            symbol=board_id,
        )
        if not rows:
            raise ValueError(
                f"{name}成分获取失败: {collector.errors.get(f'screen_board_{board_id}_{stamp}')}"
            )
        return category, name, board_id, rows

    classified = {code: {"industry": "未命中排除行业"} for code in codes}
    board_audit = []
    with ThreadPoolExecutor(max_workers=12) as pool:
        for category, name, board_id, rows in pool.map(board, specs):
            all_codes = {row["代码"] for row in rows}
            if len(all_codes) != len(rows):
                raise ValueError(f"{name}板块成分存在重复")
            hit = sorted(all_codes & classified.keys())
            board_audit.append(
                {
                    "name": name,
                    "code": board_id,
                    "exclude": category,
                    "size": len(rows),
                    "members_in_pool": hit,
                }
            )
            for code in hit:
                item = classified[code]
                if "exclude" in item and item["exclude"] != category:
                    raise ValueError(f"{code}被分在两个排除类别")
                matches = item.setdefault("boards", [])
                matches.append(name)
                item.update(industry="、".join(matches), exclude=category)
        save(cache / f"screen_industry_v2_{stamp}.json", classified)
        save(cache / f"screen_industry_audit_v2_{stamp}.json", board_audit)
        candidates = [
            code
            for code in codes
            if not is_star_market(code) and "exclude" not in classified[code]
        ]
        raw_path = cache / f"screen_raw_{stamp}.json"
        closes = load(raw_path) if raw_path.exists() else {}
        missing = sorted(set(candidates) - closes.keys())
        chunks = [missing[i : i + 60] for i in range(0, len(missing), 60)]
        for future in [pool.submit(quote_closes, chunk, stamp) for chunk in chunks]:
            try:
                closes.update(future.result())
            except requests.RequestException as exc:
                print(f"腾讯收盘报价需改用日线补齐：{type(exc).__name__}", flush=True)
        for code, value in pool.map(
            raw_fallback, sorted(set(candidates) - closes.keys())
        ):
            if value is not None:
                closes[code] = value
        save(raw_path, closes)
        print(
            f"待检查 {len(candidates)} 只，不复权收盘价覆盖 {len(closes.keys() & set(candidates))} 只",
            flush=True,
        )
        for i, _ in enumerate(pool.map(adjusted, candidates), 1):
            if i % 100 == 0 or i == len(candidates):
                print(f"前复权日线已检查 {i}/{len(candidates)}", flush=True)
    if collector.errors:
        save(cache / f"screen_source_errors_{stamp}.json", collector.errors)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("as_of", metavar="YYYY-MM-DD")
    parser.add_argument("cache", type=Path)
    parser.add_argument("calendar", type=Path)
    args = parser.parse_args()
    collect(args.as_of, args.cache, args.calendar)
