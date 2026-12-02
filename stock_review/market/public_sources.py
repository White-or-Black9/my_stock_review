"""无需凭据的公开网页备用源；只接受页面实际带有的目标日期。"""

import re
from io import StringIO


def parse_cffex_snapshot(markup, target_date):
    import pandas as pd

    rows = []
    for frame in pd.read_html(StringIO(markup)):
        for _, row in frame.iterrows():
            item = {str(k): v for k, v in row.items()}
            name = str(item.get("合约", ""))
            found = re.search(r"\b((?:IF|IM|IH|IC)\d{4})\b", name)
            stamp = str(item.get("更新时间", ""))
            if not found or stamp[:10] != target_date:
                continue
            rows.append(
                {
                    "symbol": found.group(1),
                    "date": target_date,
                    "close": float(item["最新价"]),
                    "open_interest": float(item["最新持仓"]),
                    "volume": float(item["成交量"]),
                }
            )
    if not rows:
        raise ValueError("公开网页无匹配目标日期的合约数据；不把实时快照回填历史")
    if len({r["symbol"] for r in rows}) != len(rows):
        raise ValueError("公开网页合约重复")
    return rows


def cffex_snapshot(date):
    import pandas as pd
    import requests

    target = f"{date[:4]}-{date[4:6]}-{date[6:8]}"
    response = requests.get(
        "https://www.9qihuo.com/hangqing", params={"shichang": "CFFEX"}, timeout=15
    )
    response.raise_for_status()
    response.encoding = response.apparent_encoding
    return pd.DataFrame(parse_cffex_snapshot(response.text, target))


def limit_pool(date, side):
    """Fetch an exact-date Eastmoney pool, including verified empty pools."""
    import requests

    endpoint, order = {"U": ("ZT", "fbt:asc"), "D": ("DT", "fund:asc")}[side]
    url = f"https://push2ex.eastmoney.com/getTopic{endpoint}Pool"
    response = requests.get(
        url,
        params={
            "ut": "7eea3edcaed734bea9cbfc24409ed989",
            "dpt": "wz.ztzt",
            "Pageindex": 0,
            "pagesize": 10000,
            "sort": order,
            "date": date,
        },
        timeout=12,
    )
    response.raise_for_status()
    payload = response.json()
    data = payload.get("data") or {}
    pool = data.get("pool")
    if payload.get("rc") != 0 or str(data.get("qdate")) != date:
        raise ValueError("股池响应日期与请求交易日不匹配")
    if not isinstance(pool, list) or data.get("tc") != len(pool):
        raise ValueError("股池响应记录数不完整")
    rows = [{"code": str(row["c"]), "limit": side} for row in pool]
    if side == "U":
        for row, raw in zip(rows, pool):
            if isinstance(raw.get("lbc"), int) and raw["lbc"] >= 1:
                row["streak"] = raw["lbc"]
    if len({row["code"] for row in rows}) != len(rows):
        raise ValueError("股池证券代码重复")
    # An envelope preserves successful empty responses in the collector cache.
    return [{"date": date, "rows": rows}]


def daily_limit_archive(date):
    """Read the published Agu session totals and full consecutive-limit ladder."""
    import requests
    from bs4 import BeautifulSoup

    response = requests.get(f"https://agu-app.com/daily/{date}", timeout=10)
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "html.parser")
    text = soup.get_text(" ", strip=True)
    if f"统计日期 {date} 收盘" not in re.sub(r"\s+", " ", text):
        raise ValueError("复盘页缺少匹配的收盘日期")
    counts = re.search(
        r"涨停\s*(\d+)\s*只\s*[、，,]\s*炸板\s*\d+\s*只\s*[、，,]\s*跌停\s*(\d+)\s*只",
        text,
    )
    if not counts:
        raise ValueError("复盘页缺少同日涨跌停合计")
    up, down = map(int, counts.groups())
    result = {
        "日期": date,
        "涨停家数": up,
        "跌停家数": down,
        "连续2日及以上跌停家数": 0 if down == 0 else None,
    }
    ladder = re.search(r"连板梯队\s*((?:\d+\s*板\s*[：:]\s*\d+\s*只\s*)+)", text)
    if ladder:
        levels = [
            (int(level), int(count))
            for level, count in re.findall(
                r"(\d+)\s*板\s*[：:]\s*(\d+)\s*只", ladder[1]
            )
        ]
        if (
            any(level == 1 for level, _ in levels)
            and sum(count for _, count in levels) == up
        ):
            result["连续2日及以上涨停家数"] = sum(
                count for level, count in levels if level >= 2
            )
    return [result]


def margin_balance_history(end_date):
    """Sum the two exchange financing-only balances for each common session."""
    from datetime import date
    from math import isfinite

    import requests

    end = date.fromisoformat(end_date)
    url = "https://datacenter-web.eastmoney.com/api/data/v1/get"
    by_market = {"007": {}, "001": {}}
    for page in (1, 2, 3):
        response = requests.get(
            url,
            params={
                "reportName": "RPTA_WEB_RZRQ_LSSH",
                "columns": "ALL",
                "source": "WEB",
                "sortColumns": "DIM_DATE,SCDM",
                "sortTypes": "-1,1",
                "pageNumber": page,
                "pageSize": 150,
                "filter": f"(DIM_DATE<='{end.isoformat()}')",
            },
            headers={"Referer": "https://data.eastmoney.com/rzrq/total.html"},
            timeout=8,
        )
        response.raise_for_status()
        payload = response.json()
        data = (payload.get("result") or {}).get("data")
        if not payload.get("success") or not data:
            raise ValueError("融资余额分市场汇总未返回有效数据")
        for row in data:
            market = str(row["SCDM"]).zfill(3)
            if market not in by_market:
                continue
            stamp = date.fromisoformat(str(row["DIM_DATE"])[:10])
            if stamp in by_market[market]:
                raise ValueError("融资余额汇总存在重复市场交易日")
            amount = float(row["RZYE"])
            if stamp <= end and isfinite(amount) and amount > 0:
                by_market[market][stamp] = amount
    sh, sz = by_market["007"], by_market["001"]
    return [
        {"日期": day.isoformat(), "融资余额亿元": (sh[day] + sz[day]) / 1e8}
        for day in sorted(sh.keys() & sz.keys())
    ]


def hk_short_turnover(code, start_date, end_date):
    from datetime import date

    import requests
    from bs4 import BeautifulSoup

    start, end = date.fromisoformat(start_date), date.fromisoformat(end_date)
    results = {}
    for page in range(1, 6):
        response = requests.get(
            f"https://hk.eastmoney.com/sellshort_{page}.html",
            params={"code": code, "sdate": start_date, "edate": end_date},
            timeout=8,
        )
        response.raise_for_status()
        soup = BeautifulSoup(response.content, "html.parser")
        table = next(
            (
                table
                for table in soup.find_all("table")
                if "沽空占成交比例" in table.get_text()
            ),
            None,
        )
        if table is None:
            raise ValueError("未找到港股沽空成交表")
        for record in table.select("tbody tr"):
            cells = [cell.get_text(strip=True) for cell in record.find_all("td")]
            if len(cells) != 10:
                continue
            day = date.fromisoformat(cells[-1])
            if cells[1] != code or not start <= day <= end or day in results:
                raise ValueError("港股沽空记录的代码、日期或分页不符")
            ratio = float(cells[8].removesuffix("%"))
            if not cells[8].endswith("%") or not 0 <= ratio <= 100:
                raise ValueError("港股沽空占比无效")
            results[day] = {"日期": day.isoformat(), "占比": ratio}
        if not soup.select_one(f'#pagination a[href^="sellshort_{page + 1}.html?"]'):
            return [results[day] for day in sorted(results)]
    raise ValueError("港股沽空查询超出分页上限")


def cffex_member_changes(date, product):
    """Read contract-level long and short changes from the exchange ranking CSV."""
    import csv
    import io

    import requests

    url = f"http://www.cffex.com.cn/sj/ccpm/{date[:6]}/{date[6:]}/{product}_1.csv"
    response = requests.get(url, timeout=10)
    response.raise_for_status()
    contracts = {}
    for row in csv.reader(io.StringIO(response.content.decode("gbk"))):
        if len(row) < 12 or row[0].strip() != date:
            continue
        symbol, rank = row[1].strip(), row[2].strip()
        if (
            not re.fullmatch(product + r"\d{4}", symbol)
            or not rank.isdigit()
            or not 1 <= int(rank) <= 20
        ):
            continue
        ranks = contracts.setdefault(symbol, {})
        if rank in ranks:
            raise ValueError(f"{symbol} 排名重复")
        ranks[rank] = (
            (int(row[8]), int(row[11])) if row[6].strip() and row[9].strip() else None
        )
    return [
        {
            "symbol": symbol,
            "long": sum(pair[0] for pair in ranks.values()),
            "short": sum(pair[1] for pair in ranks.values()),
        }
        for symbol, ranks in sorted(contracts.items())
        if len(ranks) == 20 and all(pair is not None for pair in ranks.values())
    ]
