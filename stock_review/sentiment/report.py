"""Render offline charts and export the daily sentiment report."""

import csv
import html
import json
import math

from .constants import HK_SHORT_COLORS, HK_SHORT_KEYS, MEMBER_CHANGE_KEYS, NOTES, SERIES
from .metrics import moving_average, report_window


def render_chart(
    rows, keys, title, details=None, colors=("#dc3545", "#188b61"), trim=True
):
    covered = [
        i for i, row in enumerate(rows) if any(row.get(key) is not None for key in keys)
    ]
    if not covered:
        return "<p>暂无可验证数据。</p>"
    if trim:
        rows = rows[covered[0] : covered[-1] + 1]
    values = [row[key] for row in rows for key in keys if row.get(key) is not None]
    averages = [
        row[key + " MA5"]
        for row in rows
        for key in keys
        if row.get(key + " MA5") is not None
    ]
    low, high = min(values + averages), max(values + averages)
    if all("家数" in key or "连板" in key for key in keys):
        low = 0
    else:
        padding = (high - low) * 0.04
        low, high = low - padding, high + padding
    target_step = max(1, (high - low) / 5)
    magnitude = 10 ** math.floor(math.log10(target_step))
    step = next(
        math.ceil(unit * magnitude)
        for unit in (1, 2, 2.5, 5, 10)
        if unit * magnitude >= target_step
    )
    low = math.floor(low / step) * step
    high = max(low + step, math.ceil(high / step) * step)
    left, right, top, bottom = 60, 780, 16, 220

    def x(index):
        fraction = index / (len(rows) - 1) if len(rows) > 1 else 0.5
        return left + (right - left) * fraction

    def y(value):
        return bottom - (bottom - top) * (value - low) / (high - low)

    e = html.escape
    parts = [f'<svg viewBox="0 0 800 250" role="img" aria-label="{e(title)}">']
    for value in range(low, high + 1, step):
        height = y(value)
        parts.append(
            f'<path d="M{left} {height:.2f}H{right}" stroke="#e2e8f0"/>'
            f'<text x="{left - 7}" y="{height + 4:.2f}" text-anchor="end">{value:,}</text>'
        )
    if low <= 0 <= high:
        parts.append(
            f'<path d="M{left} {y(0):.2f}H{right}" stroke="#94a3b8" stroke-dasharray="3 3"/>'
        )
    for index in sorted({round((len(rows) - 1) * tick / 5) for tick in range(6)}):
        parts.append(
            f'<text x="{x(index):.2f}" y="242" text-anchor="middle">{e(rows[index].get("横轴", rows[index]["日期"][5:]))}</text>'
        )

    for key, color in zip(keys, colors):
        for suffix in ("", " MA5"):
            points, path = [], []
            command = "M"
            for index, row in enumerate(rows):
                value = row.get(key + suffix)
                if value is None:
                    command = "M"
                    continue
                px, py = x(index), y(value)
                path.append(f"{command}{px:.2f} {py:.2f}")
                command = "L"
                if not suffix:
                    tip = e(f"{row['日期']} · {key} · {value:.2f}")
                    points.append(
                        f'<circle cx="{px:.2f}" cy="{py:.2f}" r="3" fill="{color}"><title>{tip}</title></circle>'
                    )
            if path:
                attrs = ' class="ma-series" stroke-dasharray="4 3"' if suffix else ""
                parts.append(
                    f'<path{attrs} d="{" ".join(path)}" fill="none" stroke="{color}" stroke-width="1.8"/>'
                )
                parts.extend(points)
    for index, row in enumerate(rows):
        px = x(index)
        start = (x(index - 1) + px) / 2 if index else left - 4
        end = (px + x(index + 1)) / 2 if index + 1 < len(rows) else right + 4
        lines = [row["日期"]]
        for key in keys:
            value = row.get(key)
            formatted = (
                "缺失"
                if value is None
                else f"{value:g}"
                if isinstance(value, int)
                else f"{value:.2f}"
            )
            lines.append(f"{key}　{formatted}")
        if details:
            lines.extend(details(row))
        width, height = 270, 12 + 19 * len(lines)
        box = px + 12 if px + 12 + width <= right else px - 12 - width
        labels = "".join(
            f'<text x="{box + 10:.2f}" y="{top + 19 + 19 * j}">{e(line)}</text>'
            for j, line in enumerate(lines)
        )
        parts.append(
            f'<g class="day-hover"><rect x="{start:.2f}" y="{top}" width="{end - start:.2f}" '
            f'height="{bottom - top}" fill="transparent"/>'
            f'<g class="chart-tip" pointer-events="none"><path d="M{px:.2f} {top}V{bottom}" '
            f'stroke="#94a3b8" stroke-dasharray="3 3"/>'
            f'<rect x="{box:.2f}" y="{top}" width="{width}" height="{height}" rx="6" fill="#17304d"/>'
            f"{labels}</g></g>"
        )
    return "".join(parts) + "</svg>"


REPORT_STYLE = """
:root {
    color-scheme: light;
    font: 15px/1.55 Inter, -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif;
    color: #192c3c;
    background: #edf2f3;
    --surface: #fff;
    --line: #dce5e8;
    --muted: #526473;
    --accent: #17685d;
}
* { box-sizing: border-box; }
body { margin: 0; }
.shell { max-width: 1464px; margin: auto; padding: 0 clamp(14px, 3vw, 42px) 60px; }
.hero { background: #132f37; color: #fff; padding: 37px 0 29px; }
.hero .shell { padding-bottom: 0; }
.hero h1 { margin: 0 0 8px; font-size: clamp(28px, 4.2vw, 44px); line-height: 1.15; letter-spacing: -.04em; }
.hero p { color: #bce0d8; margin: 0; font-variant-numeric: tabular-nums; }
.report-nav {
    position: sticky; top: 0; z-index: 5; background: #fff; border-bottom: 1px solid var(--line);
}
.report-nav .shell { display: flex; gap: 24px; padding-bottom: 0; overflow: auto; }
.report-nav a { padding: 12px 0; white-space: nowrap; color: #304c58; font-weight: 650; text-decoration: none; }
.report-nav a:hover { color: var(--accent); text-decoration: underline; }
[id] { scroll-margin-top: 66px; }
.report-main { padding-top: 25px; }
h2 { font-size: clamp(21px, 3vw, 26px); margin: 0; letter-spacing: -.025em; }
h3 { margin: 0; font-size: 17px; line-height: 1.4; }
a { color: var(--accent); text-underline-offset: .2em; }
a:focus-visible, summary:focus-visible, input:focus-visible { outline: 2px solid #257f72; outline-offset: 4px; }
.panel { margin-top: 32px; }
#overview { margin-top: 0; }
.section-heading { display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; margin-bottom: 14px; }
.section-note, .chart-note { color: var(--muted); margin: 8px 0 14px; }
.chart-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }
.chart-card, .table-card, .methodology {
    background: var(--surface); border: 1px solid var(--line); border-radius: 14px;
}
.chart-card { min-width: 0; padding: clamp(10px, 1.5vw, 20px); display: flex; flex-direction: column; align-items: stretch; }
.chart-card svg { margin-top: auto; }
.chart-note { margin-bottom: 8px; font-size: 13px; }
.legend { display: flex; gap: 6px 15px; flex-wrap: wrap; color: var(--muted); font-size: 12px; margin: 7px 0 4px; }
.legend span { display: inline-flex; gap: 6px; align-items: center; }
.legend span::before { content: ""; width: 8px; height: 8px; border-radius: 50%; background: var(--legend-color, #dc3545); flex: none; }
svg { width: 100%; height: auto; display: block; }
svg text { font: 12px system-ui; fill: #475569; }
.chart-tip { display: none; }
.day-hover:hover .chart-tip { display: inline; }
svg .chart-tip text { fill: white; }
#ma { position: absolute; opacity: 0; }
.ma-toggle { display: inline-flex; align-items: center; gap: 9px; padding: 7px 12px; cursor: pointer; border: 1px solid var(--line); border-radius: 8px; background: white; font-size: 13px; }
.ma-toggle::before { content: ""; width: 15px; height: 15px; border: 1px solid #78928e; border-radius: 4px; }
#ma:checked ~ #overview .ma-toggle::before { background: var(--accent); border-color: var(--accent); box-shadow: inset 0 0 0 3px white; }
#ma:focus-visible ~ #overview .ma-toggle { outline: 2px solid #257f72; outline-offset: 3px; }
.ma-series { display: none; }
#ma:checked ~ .panel .ma-series { display: inline; }
.table-card { overflow: hidden; }
.scroll { overflow: auto; max-height: 590px; }
table { border-spacing: 0; white-space: nowrap; width: 100%; font-variant-numeric: tabular-nums; font-size: 13px; }
td, th { padding: 11px 14px; text-align: right; border-bottom: 1px solid #e9eff0; }
th { position: sticky; top: 0; background: #e5eff0; z-index: 2; }
td:first-child, th:first-child { position: sticky; left: 0; text-align: left; box-shadow: 1px 0 #dce5e8; }
td:first-child { background: #fff; z-index: 1; font-weight: 620; }
th:first-child { z-index: 3; }
tbody tr:nth-child(even), tbody tr:nth-child(even) td:first-child { background: #f6f9fa; }
tbody tr:hover, tbody tr:hover td:first-child { background: #eaf4f2; }
.downloads { display: flex; flex-wrap: wrap; gap: 8px 16px; font-size: 13px; }
.methodology { margin-top: 20px; padding: 13px 17px; color: var(--muted); }
summary { color: #264553; font-weight: 650; cursor: pointer; }
.methodology li { margin: 5px 0; }
@media (max-width: 780px) {
    .chart-grid { grid-template-columns: minmax(0, 1fr); gap: 10px; }
    .hero { padding: 26px 0 21px; }
    .report-nav .shell { gap: 16px; }
    .panel { margin-top: 24px; }
}
"""


def export_report(rows, errors, bundle, output, cutoff, count=100):
    displayed = [key for key in SERIES if not key.startswith("连续2日")]
    rows = [
        {key: value for key, value in row.items() if not key.startswith("连续2日")}
        for row in rows
    ]
    position_keys = ["IF总持仓量", "IM总持仓量"]
    for row in rows:
        for product in MEMBER_CHANGE_KEYS:
            row.pop(f"{product}持仓日增减（手）", None)
        row.update(bundle.get("member_changes", {}).get(row["日期"], {}))
    position_change_keys = [key for keys in MEMBER_CHANGE_KEYS.values() for key in keys]
    has_positions = any(key in row for row in rows for key in position_change_keys)
    errors = {
        key: value for key, value in errors.items() if not key.startswith("连续2日")
    }
    output.mkdir(parents=True, exist_ok=True)
    base = output / f"sentiment_{cutoff.replace('-', '')}_{count}d"
    payload = {
        "requested_cutoff": cutoff,
        "last_verified_date": rows[-1]["日期"] if rows else None,
        "requested_days": count,
        "actual_days": len(rows),
        "status": "partial" if errors else "complete",
        "rows": rows,
        "errors": errors,
        "methodology": NOTES,
        "membership_method": bundle.get("membership_method", "未注明"),
        "limit_scope": bundle.get("limit_scope", "未注明"),
        "sources": bundle.get("sources", {}),
    }
    archive = [
        {key: value for key, value in row.items() if not key.startswith("连续2日")}
        for row in bundle.get("limit_archive", [])
    ]
    if archive:
        payload["limit_archive"] = archive
    base.with_suffix(".json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)
    )
    headers = list(
        dict.fromkeys(
            ["日期"]
            + displayed
            + [k for r in rows for k in r if k not in position_keys]
        )
    )
    with base.with_suffix(".csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=headers, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    if archive:
        archive_path = output / f"sentiment_{cutoff.replace('-', '')}_{count}d_agu.csv"
        with archive_path.open("w", encoding="utf-8-sig", newline="") as file:
            fields = ["日期", "涨停家数", "跌停家数"]
            writer = csv.DictWriter(file, fieldnames=fields)
            writer.writeheader()
            writer.writerows(archive)
    window = report_window(rows, archive, count)
    display_days = len(window)
    visible_dates = {row["日期"] for row in window}
    archive = [row for row in archive if row["日期"] in visible_dates]
    chart_groups = [
        ("收盘涨跌停", ["涨停家数", "跌停家数"]),
        ("沪深300创20日新高", ["沪深300新高家数", "沪深300部分样本已确认新高家数"]),
        ("中证2000创20日新高", ["中证2000新高家数", "中证2000部分样本已确认新高家数"]),
        ("IF / IM 全合约持仓加权基差（点）", ["IF加权基差点", "IM加权基差点"]),
    ]
    if has_positions:
        chart_groups.extend(
            (f"{product} 前20会员多空日增减（手）", keys)
            for product, keys in MEMBER_CHANGE_KEYS.items()
        )
    show_margin = any("融资余额亿元" in row for row in rows)
    if show_margin:
        chart_groups.append(("📈 融资余额", ["融资余额亿元"]))
    hk_short_keys = list(HK_SHORT_KEYS.values())
    show_hk_short = any(key in row for row in window for key in hk_short_keys)
    if show_hk_short:
        chart_groups.extend((key, [key]) for key in hk_short_keys)
    ladder_keys = ["正好2连板", "3连板及以上"]
    ladder_file = output / f"limit_ladder_{cutoff.replace('-', '')}_{display_days}d.csv"
    ladder_rows = {}
    for path in sorted(output.glob("limit_ladder_????????_*d.csv")):
        if path.name.split("_")[2] > cutoff.replace("-", ""):
            continue
        with path.open(encoding="utf-8-sig", newline="") as file:
            for row in csv.DictReader(file):
                day = row["交易日"]
                if day in visible_dates and all(row.get(key) for key in ladder_keys):
                    ladder_rows[day] = {key: row[key] for key in ladder_keys}
                    ladder_rows[day]["来源"] = row.get("来源", "")
    for day, pools in bundle.get("limit_pools", {}).items():
        pool = pools.get("U")
        if day not in visible_dates or day in ladder_rows or pool is None:
            continue
        if all("streak" in stock for stock in pool):
            ladder_rows[day] = {
                ladder_keys[0]: sum(stock["streak"] == 2 for stock in pool),
                ladder_keys[1]: sum(stock["streak"] >= 3 for stock in pool),
                "来源": "https://quote.eastmoney.com/ztb/detail#type=ztgc",
            }
    if ladder_rows:
        chart_groups.insert(1, ("收盘连板家数", ladder_keys))
        with ladder_file.open("w", encoding="utf-8-sig", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=["交易日", *ladder_keys, "来源"])
            writer.writeheader()
            writer.writerows(
                {"交易日": day, **ladder_rows.get(day, {})}
                for day in sorted(visible_dates)
            )
    e = html.escape

    def render_table(items, keys=None):
        if not items:
            return "<p>无可验证数据。</p>"
        keys = keys or list(items[0])

        def fmt(v):
            return (
                "缺失"
                if v is None or v == ""
                else (f"{v:.2f}" if isinstance(v, float) else str(v))
            )

        return (
            '<div class="scroll"><table><thead><tr>'
            + "".join("<th>" + e(k) + "</th>" for k in keys)
            + "</tr></thead><tbody>"
            + "".join(
                "<tr>"
                + "".join("<td>" + e(fmt(r.get(k))) + "</td>" for k in keys)
                + "</tr>"
                for r in items
            )
            + "</tbody></table></div>"
        )

    etf_prefix = f"etf_shares_{cutoff.replace('-', '')}"
    etf_path = output / f"{etf_prefix}_{display_days}d.json"
    if not etf_path.is_file():
        etf_path = output / f"{etf_prefix}_55d.json"
    has_etf = etf_path.is_file()
    heading = '<header class="hero"><div class="shell"><h1>市场情绪监控</h1>'
    heading += (
        f"<p>{min(visible_dates)} 至 {max(visible_dates)} · {display_days} 个交易日</p>"
        if visible_dates
        else f"<p>报告日期 {e(cutoff)}</p>"
    )
    heading += "</div></header>"
    nav = '<nav class="report-nav" aria-label="页面导航"><div class="shell"><a href="#overview">市场走势</a>'
    if has_etf:
        nav += '<a href="#etf">宽基 ETF</a>'
    nav += (
        '<a href="#daily">每日数据</a><a href="#methodology">计算口径</a></div></nav>'
    )
    downloads = []
    if archive:
        downloads.append(f'<a href="{e(archive_path.name)}">收盘涨跌停 CSV</a>')
    cutoff_key = cutoff.replace("-", "")
    fixed_highs = max(
        (
            path
            for path in output.glob("sentiment_????????_fixed_highs.csv")
            if path.name.split("_")[1] <= cutoff_key
        ),
        default=None,
    )
    fixed_rows = {}
    if fixed_highs:
        with fixed_highs.open(encoding="utf-8-sig", newline="") as file:
            fixed_rows = {row["日期"]: row for row in csv.DictReader(file)}
    fixed_note = ""
    fixed_visible_dates = visible_dates & fixed_rows.keys()
    if fixed_visible_dates:
        snapshot_date = max(fixed_rows)
        fixed_note = (
            f"{min(fixed_visible_dates)} 至 {max(fixed_visible_dates)} 的新高家数，"
            f"使用 {snapshot_date} 的官方成分名单回算。"
        )
        if any(day > snapshot_date for day in visible_dates):
            fixed_note += " 随后的新高家数按当日成分名单计算，数据不齐时留空。"
    chart_rows = [dict(row) for row in rows]
    if ladder_rows:
        for key in ladder_keys:
            values = []
            for row in chart_rows:
                value = ladder_rows.get(row["日期"], {}).get(key)
                row[key] = int(value) if value is not None else None
                values.append(row[key])
            for row, average in zip(chart_rows, moving_average(values)):
                row[key + " MA5"] = average
    for index in ("沪深300", "中证2000"):
        for row in chart_rows:
            row[index + "部分样本已确认新高家数"] = (
                row[index + "已确认新高家数"]
                if row[index + "新高家数"] is None
                else None
            )
    if archive:
        by_day = {row["日期"]: row for row in archive}
        for field in fields[1:]:
            values = [by_day.get(row["日期"], row).get(field) for row in rows]
            for row, value, average in zip(chart_rows, values, moving_average(values)):
                row[field] = value
                row[field + " MA5"] = average
    cards = []
    archive_dates = {item["日期"] for item in archive}
    for title, keys in chart_groups:
        data = chart_rows
        note = ""
        details = None
        if (
            title == "收盘涨跌停"
            and archive
            and any(
                row["日期"] not in archive_dates and row.get("涨停家数") is not None
                for row in window
            )
        ):
            note = "历史值来自已核对的归档，新增日期使用收盘股池。"
        if keys in MEMBER_CHANGE_KEYS.values():
            note = "汇总当日已披露完整榜单的合约。悬停可查看纳入合约数。"
            coverage_key = keys[0][:2] + "排名合约覆盖"

            def details(row, coverage_key=coverage_key):
                coverage = row.get(coverage_key)
                return [f"纳入合约　{coverage}"] if coverage else []

        if keys == ["融资余额亿元"]:
            note = "沪深两市融资余额合计，单位亿元。日增减与上一交易日比较。"

            def details(row):
                delta = row.get("融资较前日增减亿元")
                value = "缺失" if delta is None else f"{delta:+,.2f} 亿元"
                return [f"较前一交易日　{value}"]

        if keys == ladder_keys:
            note = "统计连续收盘涨停家数，各交易日所用来源见逐日数据 CSV。"
        index = next(
            (index for index in ("沪深300", "中证2000") if title.startswith(index)),
            None,
        )
        if index and fixed_rows:
            key = index + "已确认新高家数"
            eligible, total = index + "可评价样本", index + "成分数"
            keys = [key]
            data = [dict(row) for row in chart_rows]
            for row in data:
                fixed = fixed_rows.get(row["日期"], {})
                for field in (key, eligible, total):
                    value = fixed.get(field)
                    if fixed:
                        row[field] = int(value) if value else None
            for row, average in zip(data, moving_average([row[key] for row in data])):
                row[key + " MA5"] = average
            note = fixed_note

            def details(row, eligible=eligible, total=total):
                return [f"可评价样本　{row.get(eligible, '—')}/{row.get(total, '—')}"]

        is_hk_short = keys[0] in hk_short_keys
        colors = (
            (HK_SHORT_COLORS[hk_short_keys.index(keys[0])],)
            if is_hk_short
            else ("#dc3545", "#188b61")
        )
        legend = "".join(
            f'<span style="--legend-color:{color}">{e(key)}</span>'
            for key, color in zip(keys, colors)
        )
        cards.append(
            f'<article class="chart-card"><h3>{e(title)}</h3><div class="legend">{legend}</div>'
            + (f'<p class="chart-note">{e(note)}</p>' if note else "")
            + render_chart(
                [row for row in data if row["日期"] in visible_dates],
                keys,
                title,
                details=details,
                colors=colors,
                trim=not is_hk_short and keys != ["融资余额亿元"],
            )
            + "</article>"
        )
    body = (
        '<input id="ma" type="checkbox"><section id="overview" class="panel">'
        '<div class="section-heading"><h2>市场走势</h2><label class="ma-toggle" for="ma">叠加 5 日均值</label></div>'
        '<p class="section-note">悬停图表查看当日数值，曲线断开表示数据缺失。</p>'
        + '<div class="chart-grid">'
        + "".join(cards)
        + "</div></section>"
    )
    table_rows = [dict(row, **fixed_rows.get(row["日期"], {})) for row in chart_rows]
    table_keys = ["日期", "涨停家数", "跌停家数"]
    if ladder_rows:
        table_keys += ladder_keys
        downloads.append(f'<a href="{e(ladder_file.name)}">连板逐日数据 CSV</a>')
    table_keys += ["IF加权基差点", "IM加权基差点"]
    if has_positions:
        table_keys += position_change_keys
    for index in ("沪深300", "中证2000"):
        table_keys.append(index + "已确认新高家数")
    if show_margin:
        table_keys += ["融资余额亿元", "融资较前日增减亿元"]
    table_note = ""
    if visible_dates:
        table_note = (
            f'<p class="section-note">表格覆盖 {min(visible_dates)} 至 {max(visible_dates)}，'
            f"共 {display_days} 个交易日。</p>"
        )
    if fixed_note:
        table_note += f'<p class="section-note">{e(fixed_note)}</p>'
    if has_etf:
        etf = json.loads(etf_path.read_text())
        etf_by_date = {row["日期"]: row for row in etf["rows"]}
        etf_rows = [
            etf_by_date.get(row["日期"], {"日期": row["日期"]}) for row in window
        ]
        etf_cards = []
        for name, group in etf["groups"].items():
            key = name + "总份额（亿份）"

            def etf_details(row, name=name):
                delta = row.get(name + "份额日增减（亿份）")
                return [
                    "日增减　缺失" if delta is None else f"日增减　{delta:+,.2f} 亿份",
                    f"有效产品　{row.get(name + '覆盖', '缺失')}",
                ]

            title = f"{name} ETF 总份额"
            etf_cards.append(
                f'<article class="chart-card"><h3>{e(title)}</h3><p class="chart-note">{len(group)} 只 ETF</p>'
                + render_chart(etf_rows, [key], title, details=etf_details, trim=False)
                + "</article>"
            )
        body += (
            '<section id="etf" class="panel"><div class="section-heading"><h2>宽基 ETF 份额</h2>'
            + f'<a href="{e(etf_path.name)}">产品清单与份额明细</a></div>'
            f'<p class="section-note">与每日数据同窗，共 {display_days} 个交易日。悬停查看日增减及产品覆盖。</p>'
            '<div class="chart-grid">' + "".join(etf_cards) + "</div></section>"
        )
    downloads.insert(
        0, f'<a href="{e(base.with_suffix(".csv").name)}">逐日数据 CSV</a>'
    )
    table = render_table(
        [row for row in table_rows if row["日期"] in visible_dates], table_keys
    )
    body += (
        '<section id="daily" class="panel"><div class="section-heading"><h2>每日数据</h2>'
        + '<div class="downloads">'
        + "".join(downloads)
        + "</div></div>"
        + table_note
        + '<div class="table-card">'
        + table
        + "</div></section>"
    )
    body += (
        '<details id="methodology" class="methodology"><summary>计算口径</summary>'
        f"<p>成分口径：{e(payload['membership_method'])}<br>涨跌停范围：{e(payload['limit_scope'])}</p>"
        "<ol>"
        + "".join("<li>" + e(note) + "</li>" for note in payload["methodology"])
        + "</ol></details>"
    )
    page = (
        '<!doctype html><html lang="zh"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>市场情绪监控 · {e(cutoff)}</title><style>{REPORT_STYLE}</style></head>"
        f'<body>{heading}{nav}<main class="shell report-main">{body}</main></body></html>'
    )
    base.with_suffix(".html").write_text(page, encoding="utf-8")
    return base.with_suffix(".html"), payload
