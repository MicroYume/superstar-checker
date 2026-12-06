"""将题干、选项和配图排到可搜索的 PDF。"""

import os
import threading
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfbase.ttfonts import TTFont, TTFError
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table
from reportlab.platypus.doctemplate import LayoutError

from .question_export import QuestionImages, number_parts, numbered_images
from .question_tables import cell_location
from .session_store import STORE_DIR
from .export_files import export_path
from .question_content import labeled_choices


EXPORT_DIR = STORE_DIR / "exports"
_FONT_LOCK = threading.Lock()
_INK = colors.HexColor("#17283A")
_MUTED = colors.HexColor("#4B6075")


def _font_name() -> str:
    windows_fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    candidates = (windows_fonts / "msyh.ttc", windows_fonts / "simhei.ttf",
                  Path("/System/Library/Fonts/PingFang.ttc"))
    if "QuestionText" not in pdfmetrics.getRegisteredFontNames():
        for path in candidates:
            if path.is_file():
                try:
                    pdfmetrics.registerFont(TTFont("QuestionText", str(path)))
                    break
                except (OSError, TTFError):
                    continue
        else:
            pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
            return "STSong-Light"
    return "QuestionText"


def _paragraph(text: str, style):
    # ReportLab Paragraph interprets XML-like markup; the page content is plain text.
    text = "".join(ch for ch in text if ch.isprintable() or ch in "\n\t")
    return Paragraph(escape(text).replace("\n", "<br/>"), style)


def _body(parts, style, muted, images: QuestionImages, width: float, *, linear=False):
    flow = []
    pending = []
    unavailable = 0
    for part in parts:
        if isinstance(part, str):
            pending.append(part)
            continue
        if pending:
            flow.append(_paragraph(" ".join(pending), style))
            pending.clear()
        if isinstance(part, dict):
            block, missing = _table(part, style, muted, images, width, linear)
            flow.extend(block)
            unavailable += missing
            continue
        number, media = part
        label = f"图 {number}" + (f" · {media['alt']}" if media["alt"] else "")
        data = images.get(media["url"])
        if data:
            picture = Image(BytesIO(data))
            factor = min(1, width / picture.imageWidth, 215 / picture.imageHeight)
            picture.drawWidth = picture.imageWidth * factor
            picture.drawHeight = picture.imageHeight * factor
            picture.hAlign = "LEFT"
            flow.extend((_paragraph(label, muted), picture, Spacer(1, 6)))
        else:
            unavailable += 1
            flow.append(_paragraph(f"{label}（图片未能读取）", muted))
    if pending:
        flow.append(_paragraph(" ".join(pending), style))
    return flow, unavailable


def _table(table, style, muted, images, width, linear):
    flow, missing = _body(table["caption"], style, muted, images, width, linear=linear)
    columns = table["columns"]
    if not columns:
        return [*flow, _paragraph("（空表格）", muted)], missing
    # 过宽的表按行列标记纵排，避免把数字和图压出纸边。
    wide = linear or width / columns < 32
    data, rules = [], [("GRID", (0, 0), (-1, -1), .6, _MUTED),
                       ("VALIGN", (0, 0), (-1, -1), "TOP")]
    if wide:
        flow.append(_paragraph("[表格]", muted))
    for i, row in enumerate(table["rows"]):
        if wide:
            flow.append(_paragraph(f"第 {i + 1} 行", muted))
        else:
            data.append([""] * columns)
        for cell in row:
            col = cell["col"]
            inner = width if wide else width * cell["across"] / columns - 12
            content, failed = _body(cell["parts"], style, muted, images, inner, linear=linear)
            missing += failed
            if wide:
                flow.extend([_paragraph(cell_location(cell), muted), *content])
                continue
            start = (col, i)
            end = (col + cell["across"] - 1, i + cell["down"] - 1)
            data[i][col] = content
            if start != end:
                rules.append(("SPAN", start, end))
            if cell["header"]:
                rules.append(("BACKGROUND", start, end, colors.HexColor("#edf2f5")))
    if wide:
        flow.append(_paragraph("[表格结束]", muted))
    else:
        flow.append(Table(data, colWidths=[width / columns] * columns, hAlign="LEFT",
                          style=rules, splitInRow=1))
    flow.append(Spacer(1, 8))
    return flow, missing


def write_pdf(title: str, questions: list[dict], images: QuestionImages, filename="") -> tuple[Path, int]:
    """先在内存排版，写完后再公布文件路径。"""
    buffer = BytesIO()
    for question in questions:
        for parts in number_parts(question):
            for _, image in numbered_images(parts):
                images.get(image["url"])
    with _FONT_LOCK:
        try:
            unavailable = _render(buffer, title, questions, images)
        except LayoutError:
            # 单个纵向合并区可能比一整页还高，改用可分页的行列标注。
            buffer = BytesIO()
            unavailable = _render(buffer, title, questions, images, linear=True)
    path = export_path(EXPORT_DIR, title, "pdf", filename)
    with path.open("xb") as handle:
        handle.write(buffer.getvalue())
    return path, unavailable


def _render(buffer, title, questions, images, *, linear=False):
    font = _font_name()
    base = ParagraphStyle("QuestionText", fontName=font, textColor=_INK,
                          fontSize=11, leading=17, wordWrap="CJK", spaceAfter=5)
    header = ParagraphStyle("QuestionHeader", parent=base, fontSize=14, leading=21,
                           spaceBefore=13, keepWithNext=True)
    heading = ParagraphStyle("WorksheetTitle", parent=header, fontSize=21, leading=29,
                            spaceBefore=0, spaceAfter=8)
    muted = ParagraphStyle("QuestionNote", parent=base, fontSize=9, leading=14, textColor=_MUTED)
    option = ParagraphStyle("QuestionOption", parent=base, leftIndent=10)
    doc = SimpleDocTemplate(buffer, pagesize=A4, title=title, author="Superstar Checker",
                            leftMargin=54, rightMargin=54, topMargin=52, bottomMargin=50)
    story = [_paragraph(title, heading), _paragraph(f"学习通题目 · {len(questions)} 题", muted)]
    missing = 0
    for question in questions:
        label = f'{question["number"]}. {question["type_name"]}'
        if question["blank_count"]:
            label += f' · {question["blank_count"]} 空'
        if question["id"]:
            label += f' · ID {question["id"]}'
        story.append(_paragraph(label, header))
        choices = [[label + ".", *body] for label, body, _ in labeled_choices(question)]
        for index, parts in enumerate(number_parts({**question, "choices": choices})):
            step, unavailable = _body(parts, option if index else base, muted, images, doc.width - 20, linear=linear)
            story.extend(step)
            missing += unavailable
        if question["blank_count"]:
            for index in range(1, question["blank_count"] + 1):
                story.append(_paragraph(f"第 {index} 空  ____________________________", muted))

    def page_number(canvas, document):
        canvas.setFillColor(_MUTED)
        canvas.setFont(font, 9)
        canvas.drawRightString(A4[0] - 54, 28, str(document.page))

    doc.build(story, onFirstPage=page_number, onLaterPages=page_number)
    return missing
