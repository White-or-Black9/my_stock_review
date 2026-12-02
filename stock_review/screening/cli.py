"""Screen stocks using the configured universe, price and MA5 filters."""

import argparse
import json
from pathlib import Path

from .report import export_png, report
from .strategy import screen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--as-of", required=True)
    for arg in ("cache", "industry", "raw", "calendar", "output"):
        parser.add_argument(f"--{arg}", type=Path, required=True)
    parser.add_argument(
        "--font",
        type=Path,
        default=Path("/System/Library/Fonts/Hiragino Sans GB.ttc"),
        help="PNG 使用的中文 TrueType 或 OpenType 字体",
    )
    parser.add_argument(
        "--details", action="store_true", help="额外输出 HTML 和 JSON 明细"
    )
    args = parser.parse_args()
    result = screen(args.cache, args.industry, args.raw, args.calendar, args.as_of)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    export_png(result, args.output.with_suffix(".png"), args.font)
    if args.details:
        args.output.with_suffix(".json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        args.output.with_suffix(".html").write_text(report(result), encoding="utf-8")
    print(json.dumps(result["统计"], ensure_ascii=False))


if __name__ == "__main__":
    main()
