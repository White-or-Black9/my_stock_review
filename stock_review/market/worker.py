"""Run a market-data request in an isolated Python process."""

import json
import sys
from pathlib import Path


def worker(function, kwargs, path):
    import akshare as ak

    # 每个调用独立子进程，限制 requests 单次等待和整体执行时间。
    import requests

    original = requests.sessions.Session.request

    def request(self, method, url, **kw):
        from .network import configure_session

        configure_session(self)
        kw.setdefault("timeout", 12)
        return original(self, method, url, **kw)

    requests.sessions.Session.request = request
    alternatives = {
        "stock_zh_index_daily_em": "index_zh_daily_em",
        "stock_zh_index_daily_tx": "index_zh_daily_tx",
        "stock_hk_index_daily_em": "index_hk_daily_em",
        "forex_hist_em": "fx_hist_em",
        "get_cffex_daily": "futures_daily_cffex",
        "get_cffex_rank_table": "futures_rank_table_cffex",
        "index_stock_cons_csindex": "index_stock_cons_csindex",
    }
    if function == "public_cffex_snapshot":
        from .public_sources import cffex_snapshot

        f = cffex_snapshot
    elif function in (
        "public_limit_pool",
        "public_limit_archive",
        "public_margin_balance",
        "public_cffex_member_changes",
        "public_hk_short_turnover",
    ):
        from .public_sources import (
            cffex_member_changes,
            daily_limit_archive,
            hk_short_turnover,
            limit_pool,
            margin_balance_history,
        )

        fetch = {
            "public_limit_pool": limit_pool,
            "public_limit_archive": daily_limit_archive,
            "public_margin_balance": margin_balance_history,
            "public_cffex_member_changes": cffex_member_changes,
            "public_hk_short_turnover": hk_short_turnover,
        }[function]
        result = fetch(**kwargs)
        Path(path).write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        return
    else:
        f = getattr(ak, function, None) or getattr(
            ak, alternatives.get(function, ""), None
        )
    if f is None:
        raise RuntimeError(f"AKShare接口不存在: {function}")
    value = f(**kwargs)

    def records(frame):
        return json.loads(
            frame.to_json(orient="records", date_format="iso", force_ascii=False)
        )

    result = (
        {k: records(v) for k, v in value.items()}
        if isinstance(value, dict)
        else records(value)
    )
    Path(path).write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    function, params, path = sys.argv[1:]
    worker(function, json.loads(params), path)
