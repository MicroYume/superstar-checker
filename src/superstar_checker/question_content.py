"""保留题干和选项中的文字、公式与图片的出现顺序。"""

import re
from urllib.parse import urljoin

from bs4 import Comment, NavigableString, Tag


def image_reference(image: Tag, base_url: str, clean) -> dict | None:
    # 延迟加载的正式地址优先于 src 中的占位图。
    source = next((str(image.get(key) or "").strip()
                   for key in ("data-original", "data-src", "data-lazy-src", "src")
                   if str(image.get(key) or "").strip()), "")
    if not source:
        return None
    return {"url": urljoin(base_url, source), "alt": clean(str(image.get("alt") or ""))}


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


def read_parts(root: Tag, base_url: str, clean, *, skip_options: bool = False,
               keep_missing_images: bool = False) -> list:
    """返回交替出现的文本和媒体；不携带整段页面 HTML。"""
    parts = []
    buffer: list[str] = []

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
        if not isinstance(node, Tag):
            return
        if (node.name in ("style", "template", "input", "textarea", "iframe", "button")
                or node.get("aria-hidden") == "true" or node.has_attr("hidden")
                or (skip_options and (node.name == "ul" or "answerBg" in node.get("class", [])))):
            return
        math = node.get("data-latex") or node.get("data-tex")
        if node.name == "script":
            if str(node.get("type", "")).startswith("math/tex"):
                math = node.get_text(strip=True) or node.string
            else:
                return
        if node.name == "img":
            flush()
            image = image_reference(node, base_url, clean)
            if image:
                parts.append(image)
            else:
                alt = clean(str(node.get("alt") or ""))
                parts.append({"url": "", "alt": alt} if keep_missing_images else alt or "[图片地址缺失]")
            return
        if node.name == "math":
            math = _math_text(node)
        if node.name == "mjx-container":
            mathml = node.find("math")
            math = math or (_math_text(mathml) if mathml else node.get("aria-label"))
        if math or node.name in ("math", "mjx-container"):
            flush()
            parts.append(f"[公式 {str(math).strip()}]" if math else "[公式内容不可读]")
            return
        if node.name == "svg":
            flush()
            label = node.get("aria-label") or node.get_text(" ", strip=True)
            parts.append(f"[图形 {clean(label)}]" if label else "[嵌入图形不可读]")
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
