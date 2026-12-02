# A 股市场监控与选股

## 每日情绪监控

在项目根目录用虚拟环境运行。首次配置可用 `python3 -m venv .venv`，再用 `.venv/bin/python -m pip install -r requirements.txt` 安装依赖。

```sh
.venv/bin/python sentiment_review.py --as-of 2026-12-01
```

将示例日期换成目标交易日。一次运行会联网采集、计算、定向重试缺少目标日记录的成分名单与融资余额，并生成含宽基 ETF 和港股沽空图表的报告。HTML、CSV、JSON、ETF 明细和历史缓存位于 `output/sentiment/`。页面从已核对的 55 个交易日开始逐日增长，达到 100 日后滚动展示。复现既有历史窗口须保留项目里的已核验历史归档及缓存。

退出码 `0` 表示报告已生成且未记录缺项，`2` 表示已生成但仍有缺项，可查看报告 JSON 的 `errors` 与 `last_verified_date`。退出码 `4` 表示联网预检失败。可直连行情源时可在命令前设置 `MARKET_DATA_NETWORK_MODE=direct`。

数据口径和历史输入格式见 [情绪监控说明](docs/sentiment.md)。排程和验收见 [市场情绪监控 Skill](skills/market-sentiment-monitor/SKILL.md)。

当前报告与后续生成所需的连板历史、固定样本新高和行情缓存位于 `output/sentiment/`。旧报告和旧版选股产物可在 `output/archive/` 查阅。`output/` 由 Git 忽略，迁移项目时需单独复制其中的历史数据和缓存。

## 选股

`collect_stock_screen.py` 采集成分、行业和行情，`screen_stock.py` 按策略筛选并导出候选名单 PNG。可用 `--details` 额外输出 HTML 和 JSON 明细。策略、输入和命令示例见 [选股说明](docs/screening.md)。

## 代码目录

| 路径 | 职责 |
| --- | --- |
| `stock_review/sentiment/` | 日报入口、采集、指标计算、ETF 和报告渲染 |
| `stock_review/screening/` | 选股数据采集、筛选规则和候选名单导出 |
| `stock_review/market/` | 两部分共用的网络配置、采集进程、缓存和行情格式转换 |
| `tests/` | 回归测试，运行 `.venv/bin/python -m unittest discover` |

根目录的 Python 脚本保留原命令入口。旧版每日复盘保存在 `stock_review/sentiment/legacy_review.py`，供历史命令复现。

