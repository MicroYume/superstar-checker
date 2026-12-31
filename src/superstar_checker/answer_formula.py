"""学生端 TeX：按编辑器格式把源码与 PNG 成对放回正文，不接受用户 HTML 或图片地址。"""

import base64
import io
import json
import time
from dataclasses import dataclass
from hashlib import sha256
from html import escape
from urllib.parse import quote

from PIL import Image

from .answer_media import LATEX_CLASS, formula_object
from .client import ChaoxingError
from .formula_render import formula_png
from .question_document import image_key

_UPLOAD = "https://mooc1.chaoxing.com/upload-ans/edit/uploadBase64"
_MAX_PNG = 512 * 1024


@dataclass(frozen=True)
class Formula:
    source: str
    index: int
    png: bytes
    width: int

    def html(self, url):
        # 编辑器用 unescape + JSON 解码 data。正文和源码分别编码，不能把反斜杠当作 HTML。
        data = quote(json.dumps(self.source), safe="@*_+-./").replace("~", "%7E")
        return (f'<img class="{LATEX_CLASS}" data="{data}" src="{url}" width="{self.width}" '
                'style="vertical-align:middle;max-width:100%;height:auto;"/>')


class FormulaPlan:
    """在任何上传之前解析整份答案。图按源码去重，出现位置和题号不去重。"""

    def __init__(self, questions, answers):
        self.images: dict[str, Formula] = {}
        self.parts: dict[str, list[str | Formula]] = {}
        self.locations = []
        total_bytes = 0
        for number, q in enumerate(questions, 1):
            qid = q["id"]
            raw = answers[qid]
            if not any("$$" in v for v in (raw if isinstance(raw, list) else [raw])):
                if q.get("formula_count"):
                    raise ChaoxingError(f"第 {number} 题已有行内公式，请提供含 $$...$$ 的完整答案或在学习通修改。")
                continue
            if not isinstance(raw, str) or "latex" not in q.get("answer_formats", []):
                raise ChaoxingError(f"第 {number} 题未识别到可用的 TeX 编辑器，未暂存。请核对题型和工具栏。")
            if len(raw) > 32000 or raw.count("$$") % 2:
                raise ChaoxingError(f"第 {number} 题答案过长或 $$...$$ 标记未配对。")
            parts = self.parts[qid] = []
            for i, chunk in enumerate(raw.strip().replace("\r\n", "\n").replace("\r", "\n").split("$$")):
                if i % 2 == 0:
                    parts.append(escape(chunk, quote=False).replace("\n", "</p><p>"))
                    continue
                expr = chunk.strip()
                label = f"第 {number} 题第 {i//2+1} 个公式"
                if not expr or len(expr) > 500 or "\n" in expr or "$" in expr:
                    raise ChaoxingError(f"{label}请用 $$...$$ 包住 1–500 字符的单行 TeX。")
                if len(self.locations) >= 80 or (expr not in self.images and len(self.images) >= 30):
                    raise ChaoxingError("整份作业最多 80 处公式、30 张不同的公式图。请合并同一行推导。")
                if expr not in self.images:
                    try:
                        png = formula_png(expr, inline=True)
                    except ChaoxingError:
                        raise ChaoxingError(f"{label}无法渲染，请用单行 LaTeX 子集，分段写长推导，中文放在公式外。") from None
                    total_bytes += len(png)
                    if len(png) > _MAX_PNG or total_bytes > 2 * 1024 * 1024:
                        raise ChaoxingError(f"{label}图片过大或公式合计超过 2 MiB，请简化。")
                    with Image.open(io.BytesIO(png)) as img:
                        self.images[expr] = Formula(expr, len(self.images)+1, png, (img.width+1)//2)
                item = self.images[expr]
                parts.append(item)
                self.locations.append({"question": number, "formula": i//2+1, "image": item.index})

    def __bool__(self):
        return bool(self.images)

    def manifest(self, data):
        # 绑定正文、顺序、题号和像素；不在长期状态中保留答案或图像。
        digest = sha256(json.dumps(data, sort_keys=True).encode())
        for item in self.images.values():
            digest.update(sha256(item.png).digest())
        return digest.digest()

    def preview(self, questions):
        return {"formulas": self.locations, "formula_count": len(self.locations),
                "formula_uploads": len(self.images),
                "replacing_formulas": [{"question": q["number"], "count": q["formula_count"]}
                                       for q in questions if q.get("formula_count")],
                "formula_previews": [base64.b64encode(f.png).decode("ascii") for f in self.images.values()]}

    def html(self, qid, urls):
        text = "".join(part if isinstance(part, str) else part.html(urls[part.index]) for part in self.parts[qid])
        return "<p>" + text + "</p>"


def upload_formula(client, uid, hidden, referer, item):
    """与 TeX 对话框一样上传 filePart。先核验图像，再允许暂存正文。"""
    try:
        response = client.request("POST", _UPLOAD, expected_uid=uid, timeout=30, max_bytes=128 * 1024,
                                  follow_redirects=False, headers={"Referer": referer},
                                  params={"uid": uid, "enc2": hidden["uploadEnc"],
                                          "t": hidden["uploadTimeStamp"], "uploadtype": "work"},
                                  data={"fileType": "png"},
                                  files={"filePart": (f"{time.time_ns()//1000000}.png", item.png, "image/png")})
        receipt = response.json() if response.status_code == 200 else None
        if (not isinstance(receipt, dict) or receipt.get("status") is not True
                or not formula_object(receipt.get("url"))):
            raise ValueError
    except (ChaoxingError, ValueError, RecursionError):
        raise ChaoxingError("公式上传中断或回执无法核实。") from None
    url = receipt["url"]
    try:
        # 与题库读图一致，只访问学习通的原图域名；不把作答页地址发给图床。
        origin = url.replace("https://p.cldisk.com/", "https://p.ananas.chaoxing.com/", 1)
        image = client.request("GET", origin, expected_uid=uid, timeout=18,
                               follow_redirects=False, max_bytes=_MAX_PNG)
        if image.status_code != 200 or image_key(image.content) != image_key(item.png):
            raise ValueError
    except (ChaoxingError, ValueError, OSError, SyntaxError, Image.DecompressionBombError):
        raise ChaoxingError("平台已接收公式图，但原图无法读取或像素不符。") from None
    return url
