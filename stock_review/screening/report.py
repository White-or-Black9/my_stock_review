"""Export stock-screening results as HTML and paged PNGs."""

from html import escape
from pathlib import Path


def report(result):
    columns = [
        "代码",
        "名称",
        "指数",
        "行业",
        "排除类别",
        "不复权收盘价",
        "前复权收盘价",
        "5日均线",
        "高于5日均线%",
        "说明",
    ]
    day = result["交易日"]
    parts = [
        f'<!doctype html><meta charset="utf-8"><title>{day} 选股结果</title>',
        "<style>body{font:15px system-ui;margin:2rem;color:#172235}table{border-collapse:collapse}"
        "td,th{padding:.45rem .65rem;text-align:left;border-bottom:1px solid #ddd}"
        "tbody tr:nth-child(even){background:#f3f7fa}</style>",
        f"<h1>{day} 选股结果</h1>",
    ]
    for status in ("命中", "未完成", "板块排除", "行业排除", "未命中"):
        rows = [row for row in result["股票"] if row["状态"] == status]
        if status == "命中":
            rows.sort(key=lambda row: (-row["高于5日均线%"], row["代码"]))
        parts.append(
            f"<details{' open' if status == '命中' else ''}><summary>{status} {len(rows)} 只</summary>"
        )
        parts.append(
            "<table><thead><tr>"
            + "".join(f"<th>{title}</th>" for title in columns)
            + "</tr></thead><tbody>"
        )
        parts.extend(
            "<tr>"
            + "".join(f"<td>{escape(str(row.get(key, '')))}</td>" for key in columns)
            + "</tr>"
            for row in rows
        )
        parts.append("</tbody></table></details>")
    return "\n".join(parts)


def export_png(result, path, font_path):
    from PIL import ImageFont

    stocks = sorted(
        (row for row in result["股票"] if row["状态"] == "命中"),
        key=lambda row: (-row["高于5日均线%"], row["代码"]),
    )
    font = ImageFont.truetype(str(font_path), 24)
    code_font_path = Path("/System/Library/Fonts/Menlo.ttc")
    code_font = (
        ImageFont.truetype(str(code_font_path), 23) if code_font_path.exists() else font
    )
    page_size = 100
    pages = [
        stocks[start : start + page_size] for start in range(0, len(stocks), page_size)
    ] or [[]]
    for page_number, stocks_on_page in enumerate(pages, 1):
        page_path = path.with_name(
            f"{path.stem}_{page_number:02d}-of-{len(pages):02d}{path.suffix}"
        )
        render_png_page(stocks_on_page, page_path, font, code_font)


def render_png_page(stocks, path, font, code_font):
    from PIL import Image, ImageDraw

    rows = max(1, min(50, len(stocks)))
    blocks = 2 if len(stocks) > rows else 1
    margin, gap, row_height, name_offset = 22, 12, 33, 104
    longest_name = max((font.getlength(row["名称"]) for row in stocks), default=0)
    block_width = max(253, name_offset + int(longest_name) + 12)
    image = Image.new(
        "RGB",
        (
            2 * margin + blocks * block_width + (blocks - 1) * gap,
            2 * margin + (rows + 1) * row_height,
        ),
        "white",
    )
    draw = ImageDraw.Draw(image)
    for block in range(blocks):
        x = margin + block * (block_width + gap)
        draw.rectangle(
            (x, margin, x + block_width - 1, margin + row_height - 1), fill="#23425e"
        )
        draw.text(
            (x + 9, margin + row_height // 2),
            "代码",
            font=font,
            fill="white",
            anchor="lm",
        )
        draw.text(
            (x + name_offset, margin + row_height // 2),
            "股票名称",
            font=font,
            fill="white",
            anchor="lm",
        )
        for index, stock in enumerate(stocks[block * rows : (block + 1) * rows]):
            y = margin + (index + 1) * row_height
            if index % 2 == 0:
                draw.rectangle(
                    (x, y, x + block_width - 1, y + row_height - 1), fill="#edf3f8"
                )
            draw.text(
                (x + 9, y + row_height // 2),
                stock["代码"],
                font=code_font,
                fill="#263d52",
                anchor="lm",
            )
            draw.text(
                (x + name_offset, y + row_height // 2),
                stock["名称"],
                font=font,
                fill="#19232e",
                anchor="lm",
            )
    image.save(path, optimize=True)
