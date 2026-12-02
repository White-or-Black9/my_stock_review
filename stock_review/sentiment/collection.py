"""Collect public and Tushare data for the daily sentiment report."""

import json
import os
import re
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

from stock_review.market.collector import Collector
from stock_review.market.config import TZ
from stock_review.market.quotes import normalized

from .constants import HK_SHORT_KEYS, INDEX_CODES, MEMBER_CHANGE_KEYS, NOTES
from .metrics import iso, moving_average, positive, report_window


class ProSource:
    """通过官方HTTPS API，无需额外SDK。token不写文件、不传子进程。"""

    def __init__(self, directory, refresh=False):
        import requests

        from stock_review.market.network import configure_session

        self.session = configure_session(requests.Session())
        self.token = os.environ.get("TUSHARE_TOKEN", "")
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)
        self.refresh = refresh
        self.failures = defaultdict(int)
        self.errors = {}
        self.sources = {}

    def get(self, api, params, fields="", allow_empty=False, cap=6000):
        import hashlib

        identity = json.dumps([api, params, fields], sort_keys=True)
        key = api + "_" + hashlib.sha256(identity.encode()).hexdigest()[:16]
        path = self.directory / (key + ".json")
        meta = {
            "interface": api,
            "params": params,
            "fields": fields,
            "url": "https://api.tushare.pro",
        }
        if path.exists() and not self.refresh:
            saved = json.loads(path.read_text())
            self.sources[key] = saved["source"]
            return saved["rows"]
        if not self.token:
            self.errors[api] = "未配置TUSHARE_TOKEN，不能调用已授权的历史接口"
            return None
        if self.failures[api] >= 3:
            self.errors[api] = "该接口连续失败3次，已停止同类请求；保留已有缓存"
            return None
        try:
            all_rows = []
            offset = 0
            while True:
                time.sleep(0.32)
                body = {
                    "api_name": api,
                    "token": self.token,
                    "params": dict(params, limit=cap, offset=offset),
                    "fields": fields,
                }
                response = self.session.post(
                    "https://api.tushare.pro", json=body, timeout=20
                )
                response.raise_for_status()
                payload = response.json()
                if payload.get("code") != 0:
                    raise ValueError(
                        str(payload.get("msg", "接口错误")).replace(
                            self.token, "[redacted]"
                        )
                    )
                data = payload.get("data") or {}
                if not isinstance(data.get("fields"), list) or not isinstance(
                    data.get("items"), list
                ):
                    raise ValueError("响应缺少fields/items")
                rows = [dict(zip(data["fields"], r)) for r in data["items"]]
                all_rows += rows
                if len(rows) < cap:
                    break
                offset += cap
                if offset > 60000:
                    raise ValueError("分页异常，停止以免无限取数")
            if not all_rows and not allow_empty:
                raise ValueError("空响应，未当作有效零值")
            meta["captured_at"] = datetime.now(TZ).isoformat()
            path.write_text(
                json.dumps({"source": meta, "rows": all_rows}, ensure_ascii=False)
            )
            self.sources[key] = meta
            self.failures[api] = 0
            return all_rows
        except Exception as e:
            self.failures[api] += 1
            self.errors[key] = (
                f"{type(e).__name__}: {str(e).replace(self.token, '[redacted]') if self.token else e}"
            )
            return None


def monthly_memberships(source, start, end):
    records = []
    for index, code in INDEX_CODES.items():
        snapshots = {}
        month = date.fromisoformat(start).replace(day=1) - timedelta(days=60)
        month = month.replace(day=1)
        while month <= date.fromisoformat(end):
            nxt = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
            rows = source.get(
                "index_weight",
                {
                    "index_code": code,
                    "start_date": month.strftime("%Y%m%d"),
                    "end_date": min(
                        nxt - timedelta(days=1), date.fromisoformat(end)
                    ).strftime("%Y%m%d"),
                },
                "index_code,con_code,trade_date,weight",
                cap=5000,
            )
            for r in rows or []:
                snapshots.setdefault(iso(r["trade_date"]), set()).add(
                    str(r["con_code"])
                )
            month = nxt
        dates = sorted(snapshots)
        for i, d in enumerate(dates):
            expiry = min(
                dates[i + 1] if i + 1 < len(dates) else "9999-12-31",
                (date.fromisoformat(d) + timedelta(days=46)).isoformat(),
            )
            records += [
                {"index": index, "code": c, "start": d, "end": expiry}
                for c in snapshots[d]
            ]
    return records


def collect_public_limits(collector, days, bundle):
    def fetch(job):
        day, side = job
        key = f"limit_{side}_{day}"
        result = collector.get(
            key, "public_limit_pool", date=day.replace("-", ""), side=side
        )
        return day, side, result[0]["rows"] if result else None

    pools = defaultdict(dict)
    jobs = [
        (day, side)
        for day in days[-101:]
        for side in ("U", "D")
        if (collector.directory / f"limit_{side}_{day}.json").exists()
        or day >= (datetime.now(TZ).date() - timedelta(days=30)).isoformat()
    ]
    with ThreadPoolExecutor(max_workers=8) as pool:
        for day, side, rows in pool.map(fetch, jobs):
            if rows is not None:
                pools[day][side] = rows
    bundle["limit_pools"] = dict(pools)


def collect_limit_archive(collector, days):
    def fetch(day):
        result = collector.get(f"limit_archive_{day}", "public_limit_archive", date=day)
        return result[0] if result else None

    selected = days[-100:]
    cached = [
        day
        for day in selected
        if (collector.directory / f"limit_archive_{day}.meta.json").is_file()
    ]
    missing = sorted(set(selected) - set(cached))
    rows = [fetch(day) for day in cached]
    if missing:
        probe = missing.pop()
        rows.append(fetch(probe))
        if "403 Client Error" not in collector.errors.get(f"limit_archive_{probe}", ""):
            with ThreadPoolExecutor(max_workers=8) as pool:
                rows.extend(pool.map(fetch, missing))
    return sorted((row for row in rows if row is not None), key=lambda row: row["日期"])


def collect_public_highs(collector, days, bundle):
    """Archive dated constituent snapshots and compute highs from adjusted closes."""
    cutoff = days[-1]
    snapshots = collector.directory
    for index, symbol, expected in [
        ("沪深300", "000300", 300),
        ("中证2000", "932000", 2000),
    ]:
        key = f"members_{symbol}_{cutoff}"

        def valid_snapshot(records):
            return (
                bool(records)
                and {iso(row["日期"]) for row in records} == {cutoff}
                and len({row["成分券代码"] for row in records}) == expected
            )

        rows = collector.get(key, "index_stock_cons_csindex", symbol=symbol)
        if not valid_snapshot(rows):
            rows = collector.get(
                key, "index_stock_cons_csindex", symbol=symbol, refresh_cache=True
            )
        if not valid_snapshot(rows):
            collector.errors[key] = "未取得与目标交易日一致的完整官方成分名单"
        for path in sorted(snapshots.glob(f"members_{symbol}_????-??-??.json")):
            day = path.stem[-10:]
            if day not in days[20:]:
                continue
            members = json.loads(path.read_text())
            codes = {str(row["成分券代码"]).zfill(6) for row in members}
            if len(codes) != expected or {iso(row["日期"]) for row in members} != {day}:
                continue
            bundle["memberships"].extend(
                {
                    "index": index,
                    "code": code,
                    "start": day,
                    "end": (date.fromisoformat(day) + timedelta(days=1)).isoformat(),
                }
                for code in sorted(codes)
            )

    codes = sorted({row["code"] for row in bundle["memberships"]})
    if not codes:
        return
    first = days[days.index(min(row["start"] for row in bundle["memberships"])) - 20]
    start, end = first.replace("-", ""), cutoff.replace("-", "")
    print(f"情绪：采集 {len(codes)} 只成分股的复权日线…", flush=True)

    def prices(code):
        rows = collector.get(
            f"qfq_{code}_{start}_{end}",
            "stock_zh_a_hist",
            symbol=code,
            period="daily",
            start_date=start,
            end_date=end,
            adjust="qfq",
        )
        bars = [row for row in normalized(rows, cutoff) if row["date"] >= first]
        if (not bars or bars[-1]["date"] != cutoff) and code.startswith(
            ("0", "3", "6")
        ):
            market = "sh" if code.startswith("6") else "sz"
            fallback = collector.get(
                f"qfq_tx_{code}_{start}_{end}",
                "stock_zh_a_hist_tx",
                symbol=market + code,
                start_date=start,
                end_date=end,
                adjust="qfq",
                timeout=8,
            )
            alternate = [
                row for row in normalized(fallback, cutoff) if row["date"] >= first
            ]
            if alternate and alternate[-1]["date"] == cutoff:
                bars = alternate
                collector.errors.pop(f"qfq_{code}_{start}_{end}", None)
        return [
            {"code": code, "date": row["date"], "adjusted_high": row["high"]}
            for row in bars
        ]

    with ThreadPoolExecutor(max_workers=12) as pool:
        for i, rows in enumerate(pool.map(prices, codes), 1):
            bundle["prices"].extend(rows)
            if i % 250 == 0 or i == len(codes):
                print(f"  复权日线 {i}/{len(codes)}", flush=True)


def collect_member_changes(collector, days, futures):
    def fetch(job):
        day, product = job
        key = f"cffex_members_{product}_{day}"
        expected = {
            row["symbol"]
            for row in futures.get(day, [])
            if re.fullmatch(product + r"\d{4}", row["symbol"])
        }
        if not expected:
            return day, {}
        records = (
            collector.get(
                key,
                "public_cffex_member_changes",
                date=day.replace("-", ""),
                product=product,
            )
            or []
        )
        records = [row for row in records if row["symbol"] in expected]
        if not records:
            collector.errors.setdefault(key, "未取得当日任何合约的完整多空前20名榜单")
            return day, {}
        fields = {
            key: sum(row[side] for row in records)
            for key, side in zip(MEMBER_CHANGE_KEYS[product], ("long", "short"))
        }
        fields[f"{product}排名合约覆盖"] = f"{len(records)}/{len(expected)}"
        return day, fields

    changes = defaultdict(dict)
    with ThreadPoolExecutor(max_workers=8) as pool:
        jobs = [(day, product) for day in days for product in MEMBER_CHANGE_KEYS]
        for day, fields in pool.map(fetch, jobs):
            changes[day].update(fields)
    return dict(changes)


def collect(cutoff, output, refresh=False):
    ak = Collector(output / "cache" / "public")
    pro = ProSource(output / "cache" / "tushare", refresh)
    errors = {}
    start = (cutoff - timedelta(days=400)).strftime("%Y%m%d")
    end = cutoff.strftime("%Y%m%d")
    print("情绪：确认交易日历和现货日线…", flush=True)
    spot = {}
    calendar = []
    for index, symbol, ts in [
        ("沪深300", "sh000300", "000300.SH"),
        ("中证1000", "sh000852", "000852.SH"),
    ]:
        key = f"index_{symbol}_{start}_{end}"
        rows = ak.get(
            key,
            "stock_zh_index_daily_em",
            symbol=symbol,
            start_date=start,
            end_date=end,
        )
        if not rows:
            rows = ak.get(key + "_sina", "stock_zh_index_daily", symbol=symbol)
        normal = normalized(rows, cutoff.isoformat())
        if not normal and pro.token:
            raw = pro.get(
                "index_daily",
                {"ts_code": ts, "start_date": start, "end_date": end},
                "trade_date,close",
            )
            normal = normalized(
                [
                    {"date": iso(r["trade_date"]), "close": r["close"]}
                    for r in raw or []
                ],
                cutoff.isoformat(),
            )
        spot[index] = {r["date"]: r["close"] for r in normal}
        if index == "沪深300":
            calendar = sorted(spot[index])
    if len(calendar) < 120:
        errors["calendar"] = (
            f"需要至少120个市场交易日（100展示+20预热），目前验证{len(calendar)}日"
        )
    days = calendar[-120:]
    bundle = {
        "calendar": days,
        "spot": spot,
        "futures": {},
        "limits": {},
        "memberships": [],
        "prices": [],
        "membership_method": "Tushare最近既往月度权重快照，最长45日；非逐次调整完整历史",
        "limit_scope": "Tushare涨跌停列表，不含ST；以返回市场覆盖为准",
        "source_notes": NOTES,
    }
    if not days:
        errors["history"] = "无已验证交易日历，未批量请求100天或伪造日期"
    elif not pro.token:
        bundle["limit_scope"] = (
            "东方财富公开涨跌停池，按响应日期核验；统计范围以股池为准"
        )
        collect_public_limits(ak, days, bundle)
        bundle["limit_archive"] = collect_limit_archive(ak, days)
        bundle["membership_method"] = (
            "中证指数官方逐日成分名单；仅计算名单日期匹配的交易日；使用东方财富或腾讯前复权最高价"
        )
        collect_public_highs(ak, days, bundle)
        # 免费中金所日线可完整获得IF/IM；连续失败三次即停止，免100次同样网络错误。
        failures = 0
        for day in days[-100:]:
            if failures >= 3:
                break
            rows = ak.get("cffex_" + day, "get_cffex_daily", date=day.replace("-", ""))
            if not rows:
                rows = ak.get(
                    "cffex_public_" + day,
                    "public_cffex_snapshot",
                    date=day.replace("-", ""),
                )
            if rows:
                bundle["futures"][day] = rows
                failures = 0
            else:
                failures += 1
        if failures >= 3:
            errors["futures"] = "中金所公开源连续失败3次；未完成其余日期"
    else:
        print("情绪：历史成分、涨跌停、复权日线与IF/IM全合约…", flush=True)
        bundle["memberships"] = monthly_memberships(pro, days[0], days[-1])
        universe = {r["code"] for r in bundle["memberships"]}
        for i, day in enumerate(days):
            print(f"  {i + 1}/{len(days)} {day}", flush=True)
            compact = day.replace("-", "")
            if universe:
                quotes = pro.get(
                    "daily", {"trade_date": compact}, "ts_code,trade_date,high"
                )
                factors = pro.get(
                    "adj_factor",
                    {"trade_date": compact},
                    "ts_code,trade_date,adj_factor",
                )
                factor_map = {
                    r["ts_code"]: positive(r["adj_factor"]) for r in factors or []
                }
                for r in quotes or []:
                    if (
                        r["ts_code"] in universe
                        and positive(r.get("high"))
                        and factor_map.get(r["ts_code"])
                    ):
                        bundle["prices"].append(
                            {
                                "code": r["ts_code"],
                                "date": day,
                                "adjusted_high": float(r["high"])
                                * factor_map[r["ts_code"]],
                            }
                        )
            if i >= 19:
                limits = []
                valid = True
                for side in ["U", "D"]:
                    rows = pro.get(
                        "limit_list_d",
                        {"trade_date": compact, "limit_type": side},
                        "trade_date,ts_code,limit,limit_times",
                        allow_empty=True,
                        cap=2500,
                    )
                    if rows is None:
                        valid = False
                    else:
                        limits += rows
                if valid:
                    bundle["limits"][day] = limits
                fut = pro.get(
                    "fut_daily",
                    {"trade_date": compact, "exchange": "CFFEX"},
                    "ts_code,trade_date,close,oi,vol",
                    cap=2000,
                )
                if fut is not None:
                    bundle["futures"][day] = [
                        {
                            "symbol": r["ts_code"].split(".")[0].upper(),
                            "close": r["close"],
                            "open_interest": r["oi"],
                            "volume": r["vol"],
                        }
                        for r in fut
                        if iso(r["trade_date"]) == day
                    ]
    if days:
        margin_collector = Collector(ak.directory, refresh=refresh)
        key = f"margin_balance_shsz_{days[-1]}"
        bundle["margin_balance"] = (
            margin_collector.get(key, "public_margin_balance", end_date=days[-1]) or []
        )
        if not any(row["日期"] == days[-1] for row in bundle["margin_balance"]):
            retried = margin_collector.get(
                key, "public_margin_balance", end_date=days[-1], refresh_cache=True
            )
            if retried:
                bundle["margin_balance"] = retried
        ak.errors.update(margin_collector.errors)
        ak.sources.update(margin_collector.sources)
    if days:
        bundle["member_changes"] = collect_member_changes(
            ak, days[-100:], bundle["futures"]
        )
    errors.update(ak.errors)
    errors.update(pro.errors)
    bundle["sources"] = dict(ak.sources, **pro.sources)
    bundle["collection_errors"] = errors
    return bundle


def add_hk_short_turnover(rows, errors, bundle, output, count, refresh=False):
    window = report_window(rows, bundle.get("limit_archive", []), count)
    if not window:
        return
    start, end = window[0]["日期"], window[-1]["日期"]
    collector = Collector(output / "cache" / "public", refresh=refresh)

    def fetch(code):
        records = collector.get(
            f"hk_short_{code}_{start}_{end}",
            "public_hk_short_turnover",
            code=code,
            start_date=start,
            end_date=end,
        )
        return {row["日期"]: row["占比"] for row in records or []}

    with ThreadPoolExecutor(max_workers=7) as pool:
        histories = dict(zip(HK_SHORT_KEYS, pool.map(fetch, HK_SHORT_KEYS)))
    for code, key in HK_SHORT_KEYS.items():
        for row in window:
            row[key] = histories[code].get(row["日期"], row.get(key))
        for row, average in zip(window, moving_average([row[key] for row in window])):
            row[key + " MA5"] = average
    for key in list(errors):
        if key.startswith("hk_short_"):
            del errors[key]
    errors.update(collector.errors)
    common_dates = [
        row
        for row in window
        if any(row[key] is not None for key in HK_SHORT_KEYS.values())
    ]
    for code, key in HK_SHORT_KEYS.items():
        missing = sum(row[key] is None for row in common_dates)
        if missing:
            errors[f"hk_short_coverage_{code}"] = (
                f"有其他港股沽空记录的日期中缺 {missing} 日"
            )
    bundle.setdefault("sources", {}).update(collector.sources)
