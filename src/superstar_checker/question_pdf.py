"""将题干、选项和配图排到可搜索的 PDF。"""

import os
import threading
from io import BytesIO
from pathlib import Path
from uuid import uuid4
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfbase.ttfonts import TTFont, TTFError
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer

from .question_export import QuestionImages, number_parts
from .session_store import STORE_DIR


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


def _body(parts, style, muted, images: QuestionImages, width: float):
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


def write_pdf(title: str, questions: list[dict], images: QuestionImages) -> tuple[Path, int]:
    """先在内存排版，写完后再公布文件路径。"""
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    path = EXPORT_DIR / f"questions-{uuid4().hex}.pdf"
    buffer = BytesIO()
    for question in questions:
        for parts in number_parts(question):
            for part in parts:
                if not isinstance(part, str):
                    images.get(part[1]["url"])
    with _FONT_LOCK:
        unavailable = _render(buffer, title, questions, images)
    with path.open("xb") as handle:
        handle.write(buffer.getvalue())
    return path, unavailable


def _render(buffer, title, questions, images):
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
        for index, parts in enumerate(number_parts(question)):
            if index:
                option_label = chr(64 + index) if index <= 26 else str(index)
                prefixes = tuple(option_label + mark for mark in (".", "．", "、", " "))
                if not (parts and isinstance(parts[0], str) and parts[0].startswith(prefixes)):
                    parts.insert(0, f"{option_label}.")
            step, unavailable = _body(parts, option if index else base, muted, images, doc.width - 20)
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
