"""题目表格。每个单元格保留起始列、跨度，以及按原顺序排列的图文。"""

from bs4 import BeautifulSoup


class QuestionSoup(BeautifulSoup):
    """HTML 允许省略行和单元格结束标签，但 html.parser 默认不会补齐。"""

    def handle_starttag(self, name, *args, **kwargs):
        groups = ("thead", "tbody", "tfoot")
        if name in ("td", "th", "tr", *groups):
            peers = ("td", "th") if name in ("td", "th") else (("tr",) if name == "tr" else groups)
            for tag in reversed(self.tagStack):
                if tag.name in peers:
                    self.handle_endtag(tag.name)
                    break
                if tag.name == "table" or (name in ("td", "th") and tag.name == "tr"):
                    break
        return super().handle_starttag(name, *args, **kwargs)


def _span(node, key):
    value = str(node.get(key) or "1").strip()
    return int(value) if value.isascii() and value.isdecimal() and len(value) <= 4 else 1


def read_table(node, read, visible):
    rows = []
    groups = []
    caption = []
    for child in node.find_all(True, recursive=False):
        if not visible(child):
            continue
        if child.name == "caption":
            caption = read(child)
        elif child.name == "tr":
            if not groups or groups[-1][0] is not node:
                groups.append((node, []))
            groups[-1][1].append(child)
        elif child.name in ("thead", "tbody", "tfoot"):
            groups.append((child, [r for r in child.find_all("tr", recursive=False) if visible(r)]))
    columns = 0
    for _, group in groups:
        occupied = {}
        for index, tr in enumerate(group):
            row, column = [], 0
            for cell in tr.find_all(["th", "td"], recursive=False):
                if not visible(cell):
                    continue
                while column in occupied and occupied[column][0] > index:
                    column = occupied[column][1]
                across = max(1, _span(cell, "colspan"))
                down = min(_span(cell, "rowspan") or len(group), len(group) - index)
                row.append({"col": column, "across": across, "down": down,
                            "header": cell.name == "th", "parts": read(cell)})
                if down > 1:
                    occupied[column] = (index + down, column + across)
                column += across
            columns = max(columns, column)
            rows.append(row)
    return {"rows": rows, "columns": columns, "caption": caption}


def table_html(table, render):
    chunks = ["<table>"]
    if table["caption"]:
        chunks.extend(("<caption>", render(table["caption"]), "</caption>"))
    for row in table["rows"]:
        chunks.append("<tr>")
        for cell in row:
            tag = "th" if cell["header"] else "td"
            attrs = "".join(f' {key}="{cell[field]}"' for key, field in
                            (("colspan", "across"), ("rowspan", "down")) if cell[field] > 1)
            chunks.extend((f"<{tag}{attrs}>", render(cell["parts"]), f"</{tag}>"))
        chunks.append("</tr>")
    return "".join(chunks) + "</table>"


def cell_location(cell):
    start = cell["col"] + 1
    label = f"第{start}列" if cell["across"] == 1 else f"第{start}至{start + cell['across'] - 1}列"
    return label if cell["down"] == 1 else f"{label}（跨{cell['down']}行）"


def table_text(table, render):
    lines = ["[表格]"]
    if table["caption"]:
        lines.append(render(table["caption"]))
    merged = any(c["down"] > 1 or c["across"] > 1 for row in table["rows"] for c in row)
    for row in table["rows"]:
        lines.append(" | ".join((cell_location(c) + "：" if merged else "") + render(c["parts"])
                                for c in row))
    return "\n" + "\n".join([*lines, "[表格结束]"]) + "\n"
