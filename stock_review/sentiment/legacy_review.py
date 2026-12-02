"""A股每日复盘。联网数据逐项隔离；失败保留缺项，不填造行情。"""

from __future__ import annotations

import argparse
import html
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path

from stock_review.market.collector import Collector
from stock_review.market.config import ROOT, TZ
from stock_review.market.quotes import normalized, number
from stock_review.market.worker import worker

INDEXES = {
    "上证指数": "sh000001",
    "创业板指": "sz399006",
    "科创50": "sh000688",
    "上证50": "sh000016",
    "沪深300": "sh000300",
    "中证1000": "sh000852",
    "深证综指": "sz399106",
}
DEFAULTS = {
    "equity_large_pct": 2.0,
    "bond_large_pct": 0.5,
    "fx_large_pct": 0.5,
    "size_gap_pp": 1.0,
    "smooth_efficiency": 0.35,
    "overhang_ratio": 0.5,
    "overhang_window": 60,
    "timeout": 30,
    "workers": 4,
    "top_by": "amount",
}


def trend(rows, large=2):
    if len(rows) < 6:
        raise ValueError("至少需要6个交易日收盘价")
    closes = [r["close"] for r in rows]
    changes = [(b / a - 1) * 100 for a, b in zip(closes, closes[1:])]
    streak = 0
    for v in reversed(changes):
        if v == 0 or changes[-1] == 0 or v * changes[-1] <= 0:
            break
        streak += 1
    return {
        "日期": rows[-1]["date"],
        "收盘": closes[-1],
        "日涨跌%": changes[-1],
        "5日涨跌%": (closes[-1] / closes[-6] - 1) * 100,
        "连续同向天数": streak,
        "方向": "涨" if changes[-1] > 0 else ("跌" if changes[-1] < 0 else "平"),
        "大幅波动": abs(changes[-1]) >= large,
    }


def resonance(values):
    if not values or any(v is None for v in values):
        return "数据不足"
    if all(v > 0 for v in values):
        return "上涨共振"
    if all(v < 0 for v in values):
        return "下跌共振"
    if all(v == 0 for v in values):
        return "全部收平"
    return "分化"


def efficiency(prices):
    path = sum(abs(b - a) for a, b in zip(prices, prices[1:]))
    return abs(prices[-1] - prices[0]) / path if path else 0.0


def breadth(spot, codes):
    quotes = {str(r["代码"]).zfill(6): number(r.get("涨跌幅")) for r in spot}
    valid = [quotes[c] for c in codes if quotes.get(c) is not None]
    return {
        "涨超5%": sum(v > 5 for v in valid),
        "跌超5%": sum(v < -5 for v in valid),
        "有效样本": len(valid),
        "成分总数": len(codes),
        "缺失样本": len(codes) - len(valid),
    }


def overhang(rows, window=60, threshold=0.5):
    bars = rows[-window:]
    if len(bars) < window:
        raise ValueError(f"不足{window}个交易日，不能估计套牢压力")
    close = bars[-1]["close"]
    if any(
        r["volume"] is None or r["volume"] < 0 or r["high"] is None or r["low"] is None
        for r in bars
    ):
        raise ValueError("价量字段缺失")
    total = sum(r["volume"] for r in bars)
    if total <= 0:
        raise ValueError("成交量为零")
    # 使用复权后一致价格；成交量按典型价格归属，不把它解释成真实筹码分布。
    above = (
        sum(
            r["volume"] for r in bars if (r["high"] + r["low"] + r["close"]) / 3 > close
        )
        / total
    )
    vwap = (
        sum(r["volume"] * (r["high"] + r["low"] + r["close"]) / 3 for r in bars) / total
    )
    peak = max(r["high"] for r in bars)
    return {
        "收盘价": close,
        "窗口": window,
        "上方成交量占比%": above * 100,
        "典型价加权均价": vwap,
        "距窗口高点%": (close / peak - 1) * 100,
        "套牢压力估计": "较高" if above >= threshold else "未达较高阈值",
    }


def table(rows):
    if not rows:
        return "数据缺失或尚未发布。\n"
    keys = list(rows[0])

    def fmt(x):
        if isinstance(x, float):
            return f"{x:,.2f}"
        return str(x).replace("|", "/").replace("\n", " ")

    return (
        "| "
        + " | ".join(keys)
        + " |\n| "
        + " | ".join(["---"] * len(keys))
        + " |\n"
        + "".join(
            "| " + " | ".join(fmt(r.get(k, "")) for k in keys) + " |\n" for r in rows
        )
    )


def hs300_breadth(spot, members, target):
    members = members or []
    codes = {str(row.get("成分券代码", "")).zfill(6) for row in members}
    if (
        not spot
        or len(codes) != 300
        or any(not code.isdigit() or len(code) != 6 for code in codes)
        or {str(row.get("日期", ""))[:10] for row in members} != {target}
    ):
        return []
    counts = breadth(spot, codes)
    return [
        {
            "指数": "沪深300",
            **counts,
            "涨跌家数比": f"{counts['涨超5%']}:{counts['跌超5%']}",
        }
    ]


def sse_intraday_section(target, minute_rows, previous_close):
    series = {}
    if previous_close:
        for row in minute_rows or []:
            stamp = str(row.get("时间", row.get("日期", "")))
            close = number(row.get("收盘"))
            if stamp[:10] == target and len(stamp) >= 16 and close:
                series[stamp[11:16]] = (close / previous_close - 1) * 100

    leading_file = ROOT / "evidence" / f"sse_leading_{target.replace('-', '')}.json"
    leading = {}
    source = ""
    if leading_file.is_file():
        try:
            evidence = json.loads(leading_file.read_text())
            if (
                evidence["date"] == target
                and isinstance(evidence["source"], str)
                and evidence["source"].strip()
            ):
                leading = {
                    stamp: value
                    for stamp, raw in evidence["returns_pct"].items()
                    if stamp in series and (value := number(raw)) is not None
                }
                source = evidence["source"]
        except (ValueError, KeyError, TypeError, AttributeError):
            pass

    rows = [
        {
            "日期": f"{target} {stamp}",
            "横轴": stamp,
            "白线涨跌幅（%）": value,
            "黄线涨跌幅（%）": leading.get(stamp),
        }
        for stamp, value in sorted(series.items())
    ]
    note = "白线为上证综指，相对前收盘计算，按同日五分钟收盘点位绘制。"
    note += (
        f"黄线为上证领先指数，来源：{source}。"
        if leading
        else "黄线为上证领先指数，当日分时数据尚未取得。"
    )
    return {
        "title": "上证黄白线（分时）",
        "rows": rows,
        "text": note,
        "chart": "sse_intraday",
    }


def margin_section(rows):
    latest = rows[-1]["日期"] if rows else "缺失"
    return {
        "title": "📈 融资余额",
        "rows": rows,
        "chart": "margin",
        "text": f"沪深交易所融资余额合计，单位亿元。最新数据日 {latest}，以两市均公布数据为准。",
    }


def top_stock_section(c, config, spot, target, start, end):
    top = []
    rank_key = "成交额" if config["top_by"] == "amount" else "成交量"
    if len(spot) < 4000:
        c.errors["全A覆盖"] = "全A报价少于4000只，拒绝生成前十排名或全A合计"
    else:
        candidates = [
            r
            for r in spot
            if number(r.get(rank_key)) is not None
            and number(r.get("最新价")) is not None
        ]
        for r in sorted(candidates, key=lambda r: float(r[rank_key]), reverse=True)[
            :10
        ]:
            code = str(r["代码"]).zfill(6)
            item = {
                "代码": code,
                "名称": r["名称"],
                "成交额亿元": number(r.get("成交额")) / 1e8
                if number(r.get("成交额")) is not None
                else "缺失",
                "成交量万手": number(r.get("成交量")) / 1e4
                if number(r.get("成交量")) is not None
                else "缺失",
                "涨跌%": r.get("涨跌幅"),
            }
            try:
                bars = normalized(
                    c.get(
                        "stock_" + code,
                        "stock_zh_a_hist",
                        symbol=code,
                        period="daily",
                        start_date=start,
                        end_date=end,
                        adjust="qfq",
                    ),
                    target,
                )
                if not bars or bars[-1]["date"] != target:
                    raise ValueError("个股日线未对齐")
                item.update(
                    overhang(bars, config["overhang_window"], config["overhang_ratio"])
                )
            except Exception as exc:
                item.update({"套牢压力估计": "无法判断", "原因": str(exc)})
                c.errors["套牢_" + code] = str(exc)
            top.append(item)
    # 统一表头，避免部分个股失败时丢掉成功个股的指标。
    headers = list(dict.fromkeys(k for r in top for k in r))
    top = [{k: r.get(k, "—") for k in headers} for r in top]
    return {
        "title": f"{rank_key}最大的前10个股与套牢压力",
        "rows": top,
        "text": (
            f"按{rank_key}降序。使用最近{config['overhang_window']}日中典型价（高、低、收均值）"
            f"高于当前收盘时的成交量占比估计套牢压力。达到{config['overhang_ratio']:.0%}标为压力较高。"
            "该比例包含重复换手。"
        ),
    }


def build(args):
    config = DEFAULTS | (json.loads(args.config.read_text()) if args.config else {})
    if (
        config["top_by"] not in ("amount", "volume")
        or not 1 <= config["workers"] <= 8
        or config["timeout"] <= 0
    ):
        raise ValueError(
            "配置错误：top_by须为amount/volume，workers须为1至8，timeout须大于0"
        )
    if config["overhang_window"] < 2 or not 0 <= config["overhang_ratio"] <= 1:
        raise ValueError("套牢估计窗口或比例无效")
    now = datetime.now(TZ)
    cutoff = args.as_of or (
        now.date()
        if (now.hour, now.minute) >= (18, 30)
        else now.date() - timedelta(days=1)
    )
    output = args.output
    c = Collector(output / "raw" / f"{cutoff}_{now.date()}", config, args.refresh)
    start = (cutoff - timedelta(days=180)).strftime("%Y%m%d")
    end = cutoff.strftime("%Y%m%d")
    histories = {}

    def load_index(item):
        name, symbol = item
        data = c.get(
            symbol,
            "stock_zh_index_daily_em",
            symbol=symbol,
            start_date=start,
            end_date=end,
        )
        if not data:
            data = c.get(symbol + "_sina", "stock_zh_index_daily", symbol=symbol)
            # 新浪 amount 口径不作为全市场成交额的备用口径。
        return name, normalized(data, cutoff.isoformat())

    print("采集指数与交易日期…", flush=True)
    with ThreadPoolExecutor(max_workers=config["workers"]) as pool:
        for name, rows in pool.map(load_index, INDEXES.items()):
            histories[name] = rows
    if histories.get("上证指数"):
        target = histories["上证指数"][-1]["date"]
    else:
        target = cutoff.isoformat()
        c.errors["交易日期"] = "无法取得上证日线，报告日期未获市场数据确认"
    td = date.fromisoformat(target)
    # 仅最新已收盘市场快照可用，历史请求不得混入当前成分及当前涨跌幅。
    latest = c.get(
        "calendar_anchor",
        "stock_zh_index_daily_tx",
        symbol="sh000001",
        start_date=(now.date() - timedelta(days=20)).strftime("%Y%m%d"),
        end_date=now.strftime("%Y%m%d"),
    )
    anchor = normalized(latest, now.date().isoformat())
    live_ok = bool(
        anchor
        and anchor[-1]["date"] == target
        and (now.date() > td or (now.hour, now.minute) >= (18, 30))
        and (now.date() - td).days < 8
    )
    jobs = [
        ("fx", "forex_hist_em", {"symbol": "USDCNH"}),
        (
            "bond",
            "futures_main_sina",
            {"symbol": "T0", "start_date": start, "end_date": end},
        ),
        ("hsi", "stock_hk_index_daily_em", {"symbol": "HSI"}),
        ("hstech", "stock_hk_index_daily_em", {"symbol": "HSTECH"}),
    ]
    if live_ok:
        jobs += [
            ("spot", "stock_zh_a_spot_em", {}),
            ("industry", "stock_board_industry_name_em", {}),
            ("hs300_members", "index_stock_cons_csindex", {"symbol": "000300"}),
        ]
    else:
        c.errors["当日快照"] = (
            "目标日非可验证的最新收盘日；不使用当前快照回填历史行业/成分股/前十个股"
        )
    print(f"目标交易日 {target}，采集跨市场与资金数据…", flush=True)

    def fetch(job):
        return job[0], c.get(job[0], job[1], **job[2])

    with ThreadPoolExecutor(max_workers=config["workers"]) as pool:
        data = dict(pool.map(fetch, jobs))
    sections = []

    def section(name, rows=None, text=""):
        sections.append({"title": name, "rows": rows or [], "text": text})

    stats = {}
    for name, rows in histories.items():
        try:
            if not rows or rows[-1]["date"] != target:
                raise ValueError("日线未与目标交易日对齐")
            stats[name] = trend(rows, config["equity_large_pct"])
        except Exception as exc:
            c.errors[name] = str(exc)
    equity = [{"指数": n, **stats[n]} for n in list(INDEXES)[:6] if n in stats]
    three = resonance([stats.get(n, {}).get("日涨跌%") for n in list(INDEXES)[:3]])
    section(
        "重要指数",
        equity,
        f"三指数：{three}。科创采用科创50；“大幅”默认日涨跌绝对值≥{config['equity_large_pct']}%。",
    )
    smooth = []
    intraday_rows = None
    if live_ok:
        for name in list(INDEXES)[:3]:
            try:
                rows = c.get(
                    "minute_" + INDEXES[name],
                    "index_zh_a_hist_min_em",
                    symbol=INDEXES[name][2:],
                    period="5",
                    start_date=target + " 09:30:00",
                    end_date=target + " 15:00:00",
                )
                if name == "上证指数":
                    intraday_rows = rows
                values = sorted(
                    [
                        r
                        for r in rows or []
                        if str(r.get("时间", r.get("日期", "")))[:10] == target
                        and number(r.get("收盘")) is not None
                    ],
                    key=lambda r: str(r.get("时间", r.get("日期", ""))),
                )
                if len(values) < 40 or not stats.get(name):
                    raise ValueError("5分钟线不足40根或昨收缺失")
                prev = histories[name][-2]["close"]
                score = efficiency([prev] + [float(r["收盘"]) for r in values])
                smooth.append(
                    {
                        "指数": name,
                        "效率比": score,
                        "日内流畅度": "相对流畅"
                        if score >= config["smooth_efficiency"]
                        else "反复震荡",
                    }
                )
            except Exception as exc:
                c.errors["流畅度_" + name] = str(exc)
    section(
        "上涨/下跌是否流畅",
        smooth,
        "方向效率比=|收盘−昨收|/(|首根收盘−昨收|+其后5分钟收盘变动绝对值之和)。不以日K线代替日内路径。",
    )
    cross = []
    for key, name, limit in [
        ("bond", "10年国债期货T连续", config["bond_large_pct"]),
        ("fx", "美元/离岸人民币USDCNH", config["fx_large_pct"]),
        ("hsi", "恒生指数", config["equity_large_pct"]),
        ("hstech", "恒生科技", config["equity_large_pct"]),
    ]:
        try:
            rows = normalized(data.get(key), target)
            if not rows or rows[-1]["date"] != target:
                raise ValueError(
                    f"最新可用日期 {rows[-1]['date'] if rows else '无'}，未对齐目标日"
                )
            cross.append({"品种": name, **trend(rows, limit)})
        except Exception as exc:
            c.errors[key + "_analysis"] = str(exc)
    section(
        "国债、汇率、港股",
        cross,
        "国债看期货价格，连续合约换月可能影响涨幅；USDCNH上涨表示人民币贬值。大幅阈值：国债0.5%、汇率0.5%（可配置）。各市场收盘时间不同。",
    )
    size = []
    if all(n in stats for n in ["上证50", "沪深300", "中证1000"]):
        small = stats["中证1000"]["日涨跌%"]
        for large in ["上证50", "沪深300"]:
            gap = small - stats[large]["日涨跌%"]
            size.append(
                {
                    "大盘": large,
                    "大盘涨跌%": stats[large]["日涨跌%"],
                    "小盘涨跌%": small,
                    "小减大百分点": gap,
                    "共振": resonance([small, stats[large]["日涨跌%"]]),
                    "差距": "偏大" if abs(gap) >= config["size_gap_pp"] else "常规",
                }
            )
    section("大小票结构", size, "宽基指数日涨跌幅比较，差距偏大阈值默认为1个百分点。")
    if intraday_rows is None and not live_ok:
        intraday_rows = c.get(
            "minute_sh000001",
            "index_zh_a_hist_min_em",
            symbol="000001",
            period="5",
            start_date=target + " 09:30:00",
            end_date=target + " 15:00:00",
        )
    sh_history = histories.get("上证指数", [])
    previous_close = (
        sh_history[-2]["close"]
        if len(sh_history) >= 2 and sh_history[-1]["date"] == target
        else None
    )
    sections.append(sse_intraday_section(target, intraday_rows, previous_close))
    spot = data.get("spot") or []
    breadth_rows = hs300_breadth(spot, data.get("hs300_members"), target)
    if not breadth_rows:
        c.errors["hs300_members_coverage"] = "沪深300目标日名单或行情未通过覆盖校验"
    section(
        "沪深300成分股涨跌超过5%的家数",
        breadth_rows,
        "严格使用 >5% 与 <−5%，缺报价单独计入缺失样本。",
    )
    turnover = []
    # 深证综指与上证指数成交额为各自市场总额，严格取东方财富 amount 字段。
    try:
        sh = normalized(
            c.get(
                "sh000001",
                "stock_zh_index_daily_em",
                symbol="sh000001",
                start_date=start,
                end_date=end,
            ),
            target,
        )
        sz = normalized(
            c.get(
                "sz399106",
                "stock_zh_index_daily_em",
                symbol="sz399106",
                start_date=start,
                end_date=end,
            ),
            target,
        )
        joint = {r["date"]: r["amount"] for r in sh if r["amount"] is not None}
        pairs = [
            (r["date"], r["amount"] + joint[r["date"]])
            for r in sz
            if r["date"] in joint and r["amount"] is not None
        ]
        if len(pairs) < 6 or pairs[-1][0] != target:
            raise ValueError("沪深成交额不足6日或日期未对齐")
        amounts = [v for _, v in pairs]
        turnover = [
            {
                "日期": target,
                "沪深成交额万亿": amounts[-1] / 1e12,
                "较前日增减亿": (amounts[-1] - amounts[-2]) / 1e8,
                "较前日%": (amounts[-1] / amounts[-2] - 1) * 100,
                "相对前5日均额倍数": amounts[-1] / (sum(amounts[-6:-1]) / 5),
            }
        ]
    except Exception as exc:
        c.errors["turnover"] = str(exc)
    section(
        "成交量与成交额",
        turnover,
        "历史趋势口径为沪深成交额（不含北交所）；下方有完整A股快照时补充全A成交额和成交股数。不同市场日线成交量单位可能不同，不直接相加。",
    )
    if len(spot) >= 4000:
        amounts = [number(r.get("成交额")) for r in spot]
        volumes = [number(r.get("成交量")) for r in spot]
        if all(v is not None for v in amounts) and all(v is not None for v in volumes):
            section(
                "全A股当日快照成交统计",
                [
                    {
                        "全A成交额万亿": sum(amounts) / 1e12,
                        "成交股数亿股": sum(volumes) * 100 / 1e8,
                        "覆盖股票数": len(spot),
                    }
                ],
                "东方财富股票成交量单位为手，按每手100股换算。",
            )
    # 同一日沪深两交易所融资余额相加，元计。日末数据通常滞后，逐日报告实际发布日期。
    margin = []
    market_dates = [r["date"] for r in histories.get("上证指数", [])][-7:]
    sse = c.get(
        "margin_sse",
        "stock_margin_sse",
        start_date=(td - timedelta(days=25)).strftime("%Y%m%d"),
        end_date=td.strftime("%Y%m%d"),
    )
    sse_map = {
        str(r["信用交易日期"]).replace("-", "")[:8]: number(r["融资余额"])
        for r in sse or []
    }
    for day in market_dates:
        compact = day.replace("-", "")
        if sse_map.get(compact) is None:
            continue
        sz = c.get("margin_sz_" + compact, "stock_margin_szse", date=compact)
        if sz and number(sz[0].get("融资余额")) is not None:
            # The SSE API returns yuan, while the SZSE API returns 100 million yuan.
            margin.append(
                {
                    "日期": day,
                    "融资余额亿元": sse_map[compact] / 1e8 + number(sz[0]["融资余额"]),
                }
            )
    for i in range(len(margin) - 1, 0, -1):
        # 拒绝跨缺失交易日标成日增减。
        j = market_dates.index(margin[i]["日期"])
        margin[i]["较前日增减亿元"] = (
            (margin[i]["融资余额亿元"] - margin[i - 1]["融资余额亿元"])
            if market_dates[j - 1] == margin[i - 1]["日期"]
            else "前日缺失"
        )
    if margin:
        margin[0]["较前日增减亿元"] = "对比日缺失"
    sections.append(margin_section(margin))
    industry = data.get("industry") or []
    industry = [r for r in industry if number(r.get("涨跌幅")) is not None]
    industry.sort(key=lambda r: float(r["涨跌幅"]), reverse=True)
    section(
        "行业领涨前5",
        [
            {
                k: r.get(k, "缺失")
                for k in ["板块名称", "涨跌幅", "上涨家数", "下跌家数", "领涨股票"]
            }
            for r in industry[:5]
        ],
        "按行业涨跌幅排序，附板块内上涨/下跌家数。",
    )
    sections.append(top_stock_section(c, config, spot, target, start, end))
    if not getattr(args, "no_sentiment", True):
        from .cli import run as run_sentiment

        try:
            _, sentiment = run_sentiment(
                td,
                output.parent / "sentiment",
                args.refresh,
                getattr(args, "sentiment_input", None),
            )
            if sentiment["errors"]:
                c.errors["100日市场情绪"] = (
                    f"存在{len(sentiment['errors'])}个数据缺项，详见情绪报告"
                )
        except Exception as exc:
            c.errors["100日市场情绪"] = str(exc)
    payload = {
        "target_date": target,
        "generated_at": now.isoformat(),
        "status": "partial" if c.errors else "complete",
        "config": config,
        "sections": sections,
        "errors": c.errors,
        "sources": c.sources,
    }
    base = write_review(payload, output)
    print(f"已生成 {base}.html / .md / .json；缺项 {len(c.errors)} 项", flush=True)
    return 2 if c.errors else 0


def write_review(payload, output):
    target = payload["target_date"]
    now = datetime.fromisoformat(payload["generated_at"])
    sections = payload["sections"]
    errors = payload["errors"]
    output.mkdir(parents=True, exist_ok=True)
    base = output / f"daily_review_{target.replace('-', '')}"
    date_notice = (
        "报告日期尚未获行情确认，以下为失败记录，不能作为交易日复盘。"
        if "交易日期" in errors
        else ""
    )
    text = f"# A股每日复盘 · {target}\n\n生成时间：{now.isoformat()}\n\n{date_notice}\n\n状态：{'存在数据缺项' if errors else '数据采集完整'}。\n\n"
    for s in sections:
        text += f"## {s['title']}\n\n{s['text']}\n\n{table(s['rows'])}\n"
    base.with_suffix(".md").write_text(text, encoding="utf-8")
    base.with_suffix(".json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False),
        encoding="utf-8",
    )
    # HTML无需额外Markdown依赖，表格可横向滚动，正文和原始值转义。
    parts = []
    for s in sections:
        p = f"<section><h2>{html.escape(s['title'])}</h2><p>{html.escape(s['text'])}</p>"
        if s.get("chart") == "sse_intraday":
            from .report import render_chart

            def spread(row):
                yellow = row["黄线涨跌幅（%）"]
                return (
                    []
                    if yellow is None
                    else [
                        f"黄线减白线　{yellow - row['白线涨跌幅（%）']:+.2f} 个百分点"
                    ]
                )

            p += render_chart(
                s["rows"],
                ["白线涨跌幅（%）", "黄线涨跌幅（%）"],
                s["title"],
                details=spread,
                colors=("#455a73", "#ba8500"),
            )
        elif s.get("chart") == "margin":
            from .report import render_chart

            def change(row):
                delta = row.get("较前日增减亿元")
                value = (
                    f"{delta:+,.2f} 亿元" if isinstance(delta, (int, float)) else delta
                )
                return [f"较前日增减　{value}"]

            p += render_chart(
                s["rows"],
                ["融资余额亿元"],
                s["title"],
                details=change,
                colors=("#187b73",),
            )
        elif s["rows"]:
            keys = list(s["rows"][0])
            p += (
                '<div class="scroll"><table><thead><tr>'
                + "".join("<th>" + html.escape(k) + "</th>" for k in keys)
                + "</tr></thead><tbody>"
            )
            for row in s["rows"]:
                p += (
                    "<tr>"
                    + "".join(
                        "<td>"
                        + html.escape(
                            f"{row.get(k):,.2f}"
                            if isinstance(row.get(k), float)
                            else str(row.get(k, ""))
                        )
                        + "</td>"
                        for k in keys
                    )
                    + "</tr>"
                )
            p += "</tbody></table></div>"
        else:
            p += "<p>数据缺失或尚未发布。</p>"
        parts.append(p + "</section>")
    base.with_suffix(".html").write_text(
        '<!doctype html><html lang="zh"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>每日复盘</title><style>body{font:16px system-ui;background:#f4f6fa;color:#172b4d;max-width:1400px;margin:30px auto;padding:0 20px}section{background:white;padding:24px;margin:20px 0;border-radius:12px}svg{width:100%;display:block}svg text{font:12px system-ui;fill:#475569}.chart-tip{display:none}.day-hover:hover .chart-tip{display:inline}svg .chart-tip text{fill:white}.scroll{overflow:auto}table{border-collapse:collapse;width:100%;white-space:nowrap}th,td{padding:12px;border-bottom:1px solid #e5e9f2;text-align:right}th{background:#edf2fb}p{line-height:1.7}</style><h1>A股每日复盘 · '
        + html.escape(target)
        + "</h1><p>"
        + html.escape(payload["status"] + " " + date_notice)
        + " · "
        + html.escape(now.isoformat())
        + "</p>"
        + "".join(parts)
        + "</html>",
        encoding="utf-8",
    )
    return base


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--as-of", type=date.fromisoformat, help="历史截止日期，禁止用今日快照回填历史"
    )
    p.add_argument("--output", type=Path, default=ROOT / "output" / "daily_review")
    p.add_argument("--config", type=Path)
    p.add_argument("--refresh", action="store_true")
    p.add_argument(
        "--no-sentiment", action="store_true", help="本次不生成100日情绪报告"
    )
    p.add_argument(
        "--sentiment-input",
        type=Path,
        help="历史情绪原始数据JSON，格式见 docs/sentiment.md",
    )
    p.add_argument("--worker", nargs=3, help=argparse.SUPPRESS)
    args = p.parse_args()
    if args.worker:
        worker(args.worker[0], json.loads(args.worker[1]), args.worker[2])
        return 0
    from stock_review.market.network import require_network

    if not require_network():
        return 4
    return build(args)


if __name__ == "__main__":
    sys.exit(main())
