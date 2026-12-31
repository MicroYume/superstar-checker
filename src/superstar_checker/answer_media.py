"""学生作答编辑器的图片和附件卡片。只从对象标识和白名单属性重建，不回填原 HTML。"""

import base64
import json
import re
from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP
from html import escape
from urllib.parse import quote, unquote

from bs4 import BeautifulSoup


IMAGES = {"png", "jpg", "jpeg", "gif"}
DOCUMENTS = {"pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "zip"}
OBJECT_ID = r"[a-zA-Z0-9_-]{16,128}"
_CARD = "/ananas/common-modules/attachment/insertCloud.html"
_IMAGE = re.compile(
    rf"https://(?:p\.ananas\.chaoxing\.com|p\.cldisk\.com)/star\d{{1,2}}/"
    rf"(?:({OBJECT_ID})/origin|origin/({OBJECT_ID}))\.(png|jpe?g|gif)")
_FILE_URL = re.compile(
    r'''\bUEDITOR_CONFIG\.fileUrl\s*=\s*ServerHost\.uploadDomain\s*\+\s*'''
    r'''["']/ueditorupload/attachment\?uploadtype=work["']''')


def editor_tools(soup, action, hidden):
    """只接受作答页声明的 work 编辑器。禁用的按钮和不明配置均不启用。"""
    if (not (hidden.get("workAnswerId") or hidden.get("answerId"))
            or not re.fullmatch(r"(?:.*/)?addStudentWorkNew(?:Web)?", action.partition("?")[0])):
        return []
    for key, pattern in (("userId", r"[0-9]{1,20}"), ("uploadTimeStamp", r"[0-9]{10,13}"),
                         ("uploadEnc", r"[a-zA-Z0-9_-]{16,256}")):
        nodes = soup.find_all("input", id=key)
        if (len(nodes) != 1 or nodes[0].get("type") != "hidden" or nodes[0].has_attr("disabled")
                or not re.fullmatch(pattern, hidden.get(key, "")) or nodes[0].get("value") != hidden[key]):
            return []
        form = nodes[0].find_parent("form")
        if not form or (form.get("action") or "").strip() != action:
            return []
    # 题干、答案和模板里的脚本不参与配置。学生页的配置在独立 script 中。
    scripts = [str(node.string or "") for node in soup.select("script:not([src])")
               if not node.find_parent(["textarea", "template"])
               and not node.find_parent(class_=["singleQuesId", "questionLi"])]
    config = [script for script in scripts if _FILE_URL.search(script)]
    if len(config) != 1:
        return []
    script = config[0]
    disabled = re.findall(r'''\bmoudesArray\s*=\s*["']([^"']*)["']\.split\(''', script)
    if len(disabled) != 1 or re.search(r'''\bforbid(?:Upload|InputText)\s*=\s*["']?(?:true|1)\b''',
                                       "\n".join(scripts)):
        return []
    blocked = {name.strip().lower() for name in disabled[0].split(",")}
    toolbars = re.findall(r"\bUEDITOR_CONFIG\.toolbars\s*=\s*\[\[(.*?)\]\]", script, re.S)
    if re.search(r"\bUEDITOR_CONFIG\.toolbars\s*=", script) and not toolbars:
        return []
    bars = [set(re.findall(r'''["'](\w+)["']''', bar)) for bar in toolbars]
    tools = [kind for button, kind in (("insertimage", "image"), ("attachment_new", "file"))
             if button not in blocked and all(button in bar for bar in bars)]
    # 学生页会把旧 mathml 按钮替换为 latex；仅有 π / edrawmath 不足以启用 TeX。
    modes = re.findall(r'\bUEDITOR_CONFIG\.latexMode\s*=\s*(\w+)', script)
    replaced = modes == ["1"] and re.search(
        r'''\.splice\(\s*\$\.inArray\(\s*["']mathml["']\s*,\s*\w+\s*\)'''
        r'''\s*,\s*1\s*,\s*["']latex["']\s*\)''', script)
    upload_types = re.findall(r'''(?:\buploadType|window\[["']uploadType["']\])\s*=\s*["'](\w+)["']''',
                              "\n".join(scripts))
    if (not blocked.intersection({"latex", "mathml"}) and set(upload_types) == {"work"}
            and (not modes or modes == ["1"]) and bars
            and all("latex" in bar or (replaced and "mathml" in bar) for bar in bars)):
        tools.append("latex")
    return tools


LATEX_CLASS = "ans-latex-moudle"  # 学习通原字段拼写


def formula_source(node):
    """还原编辑器的 escape(JSON)；只读字符串，不执行页面脚本。"""
    classes = node.get("class", [])
    raw = node.get("data", "")
    if (not raw or len(raw) > 16384 or not {LATEX_CLASS, "ans-formula-moudle"}.intersection(classes)
            or re.search(r"%(?!u[\da-fA-F]{4}|[\da-fA-F]{2})", raw)):
        return None
    try:
        # JS escape 先按 UTF-16 码元编码；只反转一层，%25u... 是字面值。
        decoded = re.sub(r"%u([\da-fA-F]{4})|%([\da-fA-F]{2})",
                         lambda m: chr(int(m[1] or m[2], 16)), raw)
        value = json.loads(decoded.encode("utf-16-le", "surrogatepass").decode("utf-16-le"))
        if "ans-formula-moudle" in classes and isinstance(value, dict):
            value = value.get("formula")
        if isinstance(value, str) and value.strip() and len(value) <= 4096:
            value.encode("utf-8")
            return value
    except (ValueError, RecursionError):
        pass
    return None


def formula_object(src):
    match = _IMAGE.fullmatch(src) if isinstance(src, str) else None
    if match and match[3] == "png":
        return match[1] or match[2]
    return None


def size_label(size):
    """与编辑器卡片的 filesize、name.size 保持一致。"""
    if size < 1024:
        return f"{size}B"
    for power, unit in enumerate("KMGT", 1):
        if size < 1024 ** (power + 1):
            value = (Decimal(size) / (1024 ** power)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            return f"{value}{unit}"


def valid_filename(name):
    return bool(name and len(name) <= 200 and name == name.strip() and not name.startswith(".")
                and not re.search(r'[\\/:*?"<>|\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]', name))


@dataclass(frozen=True)
class AnswerMedia:
    object_id: str
    ext: str
    filename: str = ""
    size: str = ""
    image_src: str = field(default="", compare=False, repr=False)

    def metadata(self):
        return dict(objectid=self.object_id, name=self.filename, type=self.ext, size=self.size)

    def html(self):
        if self.ext in IMAGES:
            src = self.image_src or f"https://p.ananas.chaoxing.com/star4/{self.object_id}/origin.{self.ext}"
            return f'<p><img class="ans-ued-img" src="{src}"></p>'
        raw = json.dumps(self.metadata(), ensure_ascii=False, separators=(",", ":"))
        encoded = base64.b64encode(quote(raw, safe="~()*!.'-").encode("ascii")).decode("ascii")
        return ('<div class="editor-iframe" contenteditable="false">'
                f'<iframe frameborder="0" scrolling="no" src="{_CARD}" class="attach-iframe" '
                f'module="insertAttach" objectid="{self.object_id}" filename="{escape(self.filename)}" '
                f'filetype="{self.ext}" filesize="{self.size}" name="{encoded}" '
                'style="display: block; max-width: 620px; width: 100%; height: 74px;"></iframe>'
                '</div><p><br></p>')


def _read_media(node):
    src = node.get("src", "")
    if node.name == "img":
        match = _IMAGE.fullmatch(src)
        if match and node.get("data-original", src) == src and not node.has_attr("srcset"):
            return AnswerMedia(match[1] or match[2], match[3], image_src=src)
        return None
    item = AnswerMedia(*(node.get(k, "") for k in ("objectid", "filetype", "filename", "filesize")))
    if (node.name != "iframe" or src not in (_CARD, "https://mooc1.chaoxing.com" + _CARD)
            or node.get("module") != "insertAttach" or node.has_attr("srcdoc")
            or not re.fullmatch(OBJECT_ID + r"(?:\.[a-zA-Z0-9]{1,8})?", item.object_id)
            or item.ext not in DOCUMENTS or not valid_filename(item.filename)
            or not item.filename.lower().endswith("." + item.ext)
            or not re.fullmatch(r"[0-9]{1,4}(?:\.[0-9]{2})?[BKMGT]", item.size)):
        return None
    # 平台同时在 name 中携带一份卡片元数据，两份信息必须一致。
    try:
        encoded = node.get("name", "")
        if len(encoded) <= 8192:
            raw = base64.b64decode(encoded, validate=True).decode("ascii")
            if json.loads(unquote(raw, errors="strict")) == item.metadata():
                return item
    except (ValueError, RecursionError):
        pass
    return None


def split_media(value, *, keep_formulas=False):
    """返回正文和按原顺序排列的附件。None 表示有无法安全识别的富文本。"""
    if value is None:
        return None, None
    fragment = BeautifulSoup(value, "html.parser")
    media = []
    for node in fragment.find_all(["img", "iframe", "math", "svg", "object", "script", "audio", "video", "embed"]):
        if node.has_attr("hidden") or node.find_parent(["template", "noscript"]):
            return None, None
        if node.name == "img" and (node.has_attr("data-tex") or node.has_attr("data-latex")):
            return None, None
        if node.name == "img" and (node.has_attr("data") or any(
                token in node.get("class", []) for token in (LATEX_CLASS, "ans-formula-moudle", "ans-edrawmath-moudle"))):
            src = node.get("src", "")
            if (not keep_formulas or LATEX_CLASS not in node.get("class", []) or not formula_source(node)
                    or not formula_object(src) or node.has_attr("srcset")
                    or any(node.get(key, src) != src for key in ("_src", "data-original", "data-src"))
                    or any(n.has_attr("hidden") or n.get("aria-hidden") == "true" or re.search(
                        r"(?:display\s*:\s*none|visibility\s*:\s*hidden)", n.get("style", ""), re.I)
                           for n in (node, *node.parents))):
                return None, None
            continue
        item = _read_media(node)
        if not item:
            return None, None
        media.append(item)
        node.extract()
    return fragment, tuple(media)
