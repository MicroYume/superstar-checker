"""保留题干和选项中的文字、公式与图片的出现顺序。"""

import re
import unicodedata
from html import escape
from urllib.parse import urljoin

from bs4 import Comment, NavigableString, Tag

from .answer_media import formula_source
from .question_tables import read_table, table_text

_LETTER = re.compile(r"^\s*([A-Za-zＡ-Ｚａ-ｚ])(?:[.．、:：)）]\s*|\s+|$)")


def _letter(text):
    match = _LETTER.match(text)
    return unicodedata.normalize("NFKC", match[1]).upper() if match else ""


def labeled_choices(question):
    """只采用本选项节点上的字母；没有可靠字母时保留原文和顺序。"""
    for index, (parts, evidence) in enumerate(zip(question["choices"], question["choice_evidence"], strict=True), 1):
        body = list(parts)
        first = body[0] if body and isinstance(body[0], str) else ""
        prefix = _LETTER.match(first)
        marks = set(evidence["marks"])
        if prefix and _letter(first) not in marks and first[1:2].isspace():
            prefix = None
        if prefix:
            marks.add(_letter(first))
        if len(marks) != 1:
            reason = "原页字母互相冲突" if marks else "原页没有可确认的选项字母"
            yield f"选项 {index}", body, reason
            continue
        label = marks.pop()
        if prefix:
            body[0] = first[prefix.end():]
        elif _letter(evidence["visible"]) == label and first and unicodedata.normalize("NFKC", first[0]).upper() == label:
            # 相邻的 <span>C</span><span>电阻</span> 提取为 C电阻。
            body[0] = first[1:].lstrip()
        yield label, body, ""


def source_evidence(root, base_url, clean, *, excluded=(), option=False):
    """独立读取原节点，保留图文顺序与公式结构，供模型和磁盘成稿对照。"""
    chunks, urls, issues = [], [], []
    excluded_ids = {id(node) for node in excluded}

    def visit(node):
        if isinstance(node, Comment):
            return
        if isinstance(node, NavigableString):
            chunks.append(str(node))
            return
        if not isinstance(node, Tag) or id(node) in excluded_ids or node.has_attr("hidden") or node.get("aria-hidden") == "true":
            return
        if (node.name in ("style", "template", "input", "textarea", "button", "iframe")
                or node.get("contenteditable") in ("", "true", "plaintext-only")
                or "mark_answer" in node.get("class", [])):
            return
        if node.name == "img":
            ref = image_reference(node, base_url, clean) or {"url": "", "alt": ""}
            if formula := node.get("data-latex") or node.get("data-tex") or formula_source(node):
                chunks.append(f"[公式 {str(formula).strip()}]")
            urls.append(ref["url"])
            chunks.append(f"[原图 {len(urls)} {ref['alt']}]")
            return
        if node.name in ("svg", "canvas", "object", "embed"):
            issues.append("嵌入图形或对象需要对照原网页")
        if node.name == "script":
            if str(node.get("type", "")).startswith("math/tex"):
                chunks.append(str(node.string or ""))
            return
        if node.get("data-tex") or node.get("data-latex"):
            chunks.append(str(node.get("data-tex") or node["data-latex"]))
            return
        structured = node.name in _MATH_TAGS or node.name in ("sup", "sub", "table", "caption", "tr", "th", "td")
        if structured:
            spans = "".join(f' {key}="{escape(str(node[key]))}"' for key in ("colspan", "rowspan")
                            if node.name in ("th", "td") and key in node)
            chunks.append(f"<{node.name}{spans}>")
        for child in node.children:
            visit(child)
        if structured:
            chunks.append(f"</{node.name}>")

    visit(root)
    visible = clean(" ".join(chunks))
    aria = clean(str(root.get("aria-label") or ""))
    signals = [aria, str(root.get("data-option") or "")]
    # “A cat” 也可能是完整答案。只有明确标点或单独的字母节点才可作字母依据。
    first_text = next((s.strip() for s in chunks if s.strip()), "")
    if _LETTER.match(first_text) and (len(first_text) == 1 or first_text[1] in ".．、:：)）"):
        signals.append(first_text)
    if option:
        signals.extend(str(control.get("value") or "") for control in
                       root.select('input[type="radio"], input[type="checkbox"]'))
    return {"visible": visible, "aria": aria, "marks": [m for s in signals if (m := _letter(s))],
            "urls": urls, "issues": issues}


def image_reference(image: Tag, base_url: str, clean) -> dict | None:
    # 延迟加载的正式地址优先于 src 中的占位图。
    source = next((str(image.get(key) or "").strip()
                   for key in ("data-original", "data-src", "data-lazy-src", "src")
                   if str(image.get(key) or "").strip()), "")
    if not source:
        return None
    return {"url": urljoin(base_url, source), "alt": clean(str(image.get("alt") or ""))}


def readable_text(parts):
    pieces = []
    for part in parts:
        if isinstance(part, str):
            pieces.append(part)
        elif "rows" in part:
            pieces.append(table_text(part, readable_text))
        else:
            pieces.append(part.get("text") or part.get("alt") or "[图片]")
    return " ".join(pieces).strip()


def _math_text(node: Tag) -> str:
    annotation = node.find("annotation", encoding=re.compile(r"tex", re.I))
    if annotation:
        return annotation.get_text(strip=True)
    children = [_math_text(child) for child in node.children if isinstance(child, Tag)]
    if node.name == "semantics" and children:
        return children[0]
    if node.name in ("mfrac", "msup", "msub") and len(children) == 2:
        left, right = children
        if node.name == "mfrac":
            return f"({left})/({right})"
        op = "^" if node.name == "msup" else "_"
        return f"{left}{op}({right})"
    if node.name == "msqrt":
        return f"√({''.join(children)})"
    return "".join(children) if children else node.get_text(strip=True)


_MATH_TAGS = frozenset(
    "math mrow mi mn mo mtext mfrac msqrt mroot msub msup msubsup munder mover "
    "munderover mmultiscripts mprescripts none mtable mtr mtd mstyle mspace".split()
)


def _presentation_math(node):
    """Rebuild presentation MathML from element names and text, omitting page attributes."""
    if node.name == "semantics":
        first = node.find(True, recursive=False)
        return _presentation_math(first) if first else None
    if node.name not in _MATH_TAGS:
        return None
    children = []
    for child in node.children:
        if isinstance(child, Tag):
            markup = _presentation_math(child)
            if markup is None:
                return None
            children.append(markup)
        elif isinstance(child, NavigableString) and not isinstance(child, Comment):
            children.append(escape(str(child)))
    display = ' display="block"' if node.name == "math" and node.get("display") == "block" else ""
    return f"<{node.name}{display}>{''.join(children)}</{node.name}>"


def read_parts(root: Tag, base_url: str, clean, *, skip_options: bool = False,
               keep_missing_images: bool = False, rich_math: bool = False, excluded=()) -> list:
    """返回交替出现的文本和媒体；不携带整段页面 HTML。"""
    parts = []
    buffer: list[str] = []
    excluded_ids = {id(node) for node in excluded}

    def visible(node):
        return id(node) not in excluded_ids and node.get("aria-hidden") != "true" and not node.has_attr("hidden")

    def flush():
        text = clean("".join(buffer))
        if text:
            parts.append(text)
        buffer.clear()

    def visit(node):
        if isinstance(node, Comment):
            return
        if isinstance(node, NavigableString):
            buffer.append(str(node))
            return
        if not isinstance(node, Tag) or not visible(node):
            return
        if (node.name in ("style", "template", "input", "textarea", "iframe", "button")
                or (rich_math and (node.get("contenteditable") in ("", "true", "plaintext-only")
                                   or "mark_answer" in node.get("class", [])))
                or (skip_options and (node.name == "ul" or "answerBg" in node.get("class", [])))):
            return
        if node.name == "table":
            flush()
            def cell_parts(cell):
                return read_parts(cell, base_url, clean, skip_options=skip_options,
                                  keep_missing_images=keep_missing_images, rich_math=rich_math, excluded=excluded)
            parts.append(read_table(node, cell_parts, visible))
            return
        math = node.get("data-latex") or node.get("data-tex")
        if node.name == "script":
            if str(node.get("type", "")).startswith("math/tex"):
                math = node.get_text(strip=True) or node.string
            else:
                return
        if node.name == "img":
            flush()
            math = math or formula_source(node)
            if math:
                parts.append(f"[公式 {str(math).strip()}]")
            image = image_reference(node, base_url, clean)
            if image:
                parts.append(image)
            else:
                alt = clean(str(node.get("alt") or ""))
                missing = {"url": "", "alt": alt}
                fallback = alt or "[图片地址缺失]"
                if rich_math and not keep_missing_images:
                    missing["text"] = fallback
                parts.append(missing if rich_math or keep_missing_images else fallback)
            return
        mathml = None
        if node.name == "math":
            mathml = node
            math = _math_text(node)
        if node.name == "mjx-container":
            mathml = node.find("math")
            math = math or (_math_text(mathml) if mathml else node.get("aria-label"))
        if math or node.name in ("math", "mjx-container"):
            flush()
            label = f"[公式 {str(math).strip()}]" if math else "[公式内容不可读]"
            markup = _presentation_math(mathml) if rich_math and mathml is not None else None
            parts.append({"mathml": markup, "text": label} if markup else label)
            return
        if node.name == "svg":
            flush()
            label = node.get("aria-label") or node.get_text(" ", strip=True)
            parts.append(f"[图形 {clean(label)}]" if label else "[嵌入图形不可读]")
            return
        if rich_math and node.name in ("sup", "sub"):
            buffer.append("^(" if node.name == "sup" else "_(")
            for child in node.children:
                visit(child)
            buffer.append(")")
            return
        is_block = node.name in ("p", "div", "br", "li", "tr")
        if is_block:
            buffer.append(" ")
        for child in node.children:
            visit(child)
        if is_block:
            buffer.append(" ")

    visit(root)
    flush()
    return parts
