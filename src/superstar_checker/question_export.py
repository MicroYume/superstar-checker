"""把同一份有序题目内容转换成紧凑文本或带图文件。"""

import base64
import binascii
import re
from io import BytesIO

from PIL import Image, ImageOps

from .client import ChaoxingError, SessionExpired
from .question_tables import table_text
from .work import is_chaoxing_url

_IMAGE_LIMIT = 4 * 1024 * 1024
_DATA_IMAGE = re.compile(r"^data:image/(?:png|jpeg|gif|webp);base64,", re.I)


class QuestionImages:
    def __init__(self, client, *, count: int, budget: int, preview: bool = False):
        self.client = client
        self.preview = preview
        self.owner = str(client.uid) if preview else None
        self.failures: dict[str, str] = {}
        self.deferred = False
        self.budget = budget
        self.remaining = budget
        self.count = count
        self.assets: dict[str, bytes | None] = {}

    def get(self, url: str) -> bytes | None:
        self.deferred = False
        if url not in self.assets:
            if len(self.assets) >= self.count or self.remaining <= 0:
                return None
            reason = "图片格式不支持或解码失败"
            try:
                data = self._read(url)
                if not data:
                    reason = "图片地址不受支持或下载失败" if url else "缺少图片地址"
                asset = self._prepare_png(data) if data and len(data) <= _IMAGE_LIMIT else None
                if asset and self.preview:
                    asset = preview_png(asset)
            except SessionExpired:
                if self.preview:
                    raise
                reason, asset = "登录已失效", None
            except ChaoxingError:
                reason, asset = "图片下载失败或超过下载限制", None
            except (OSError, ValueError, binascii.Error, Image.DecompressionBombError):
                asset = None
            if asset is not None and len(asset) <= self.remaining:
                self.remaining -= len(asset)
            elif self.preview and asset and len(asset) <= self.budget:
                self.deferred = True
                return None
            else:
                self.failures[url] = "图片超过预览大小限制" if asset else reason
                asset = None
            self.assets[url] = asset
        return self.assets[url]

    def _read(self, url: str) -> bytes | None:
        match = _DATA_IMAGE.match(url)
        if match:
            encoded = url[match.end():]
            if len(encoded) <= (_IMAGE_LIMIT + 2) // 3 * 4:
                return base64.b64decode(encoded, validate=True)
        elif is_chaoxing_url(url):
            response = self.client.follow(
                url, allow_url=is_chaoxing_url, max_bytes=_IMAGE_LIMIT, expected_uid=self.owner,
                headers={"Referer": "https://mooc1.chaoxing.com/"})
            if response.status_code == 200:
                return response.content
        return None

    @staticmethod
    def _prepare_png(data: bytes) -> bytes | None:
        with Image.open(BytesIO(data), formats=("PNG", "JPEG", "GIF", "WEBP")) as image:
            if image.width * image.height > 18_000_000:
                return None
            oriented = ImageOps.exif_transpose(image)
            oriented.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
            # Drop embedded metadata from images sent to the model or written to PDF.
            clean = Image.new("RGBA", oriented.size)
            clean.paste(oriented.convert("RGBA"))
            output = BytesIO()
            clean.save(output, "PNG")
            return output.getvalue()


def preview_png(data: bytes) -> bytes:
    """仅放大对话预览。长条图先限制长边，再给短边补白。"""
    with Image.open(BytesIO(data), formats=("PNG",)) as image:
        if min(image.size) >= 32:
            return data
        ratio = min(32 / min(image.size), 1600 / max(image.size))
        size = tuple(max(1, round(n * ratio)) for n in image.size)
        enlarged = image.convert("RGBA").resize(size, Image.Resampling.LANCZOS)
        canvas = Image.new("RGBA", tuple(max(32, n) for n in size), "white")
        canvas.alpha_composite(enlarged, ((canvas.width - size[0]) // 2, (canvas.height - size[1]) // 2))
        output = BytesIO()
        canvas.save(output, "PNG")
        return output.getvalue()


def number_parts(question: dict, *, keep_missing=False):
    """给一题的各处图片编号，保持所在题干或选项。"""
    number = 0
    def number_area(parts):
        nonlocal number
        numbered = []
        for part in parts:
            if isinstance(part, str):
                numbered.append(part)
            elif "rows" in part:
                caption = number_area(part["caption"])
                rows = [[{**cell, "parts": number_area(cell["parts"])} for cell in row] for row in part["rows"]]
                numbered.append({**part, "caption": caption, "rows": rows})
            elif "text" in part and not (keep_missing and "url" in part):
                numbered.append(part["text"])
            else:
                number += 1
                numbered.append((number, part))
        return numbered

    for parts in [question["stem"], *question["choices"]]:
        yield number_area(parts)


def numbered_images(parts):
    for part in parts:
        if isinstance(part, tuple):
            yield part
        elif isinstance(part, dict):
            yield from numbered_images(part["caption"])
            for row in part["rows"]:
                for cell in row:
                    yield from numbered_images(cell["parts"])


def parts_as_text(parts) -> str:
    return " ".join(part if isinstance(part, str) else table_text(part, parts_as_text)
                    if isinstance(part, dict) else f"[图{part[0]}]" for part in parts).strip()


def select_questions(source, output, start=1, limit=None):
    if start < 1 or (limit is not None and limit < 1):
        raise ChaoxingError("start 和 limit 必须为正整数")
    questions = source["questions"]
    if start > len(questions):
        raise ChaoxingError(f"起始题号超出范围，本页共有 {len(questions)} 题")
    count = limit if limit is not None else (20 if output == "text" else len(questions))
    selected = [{**question, "number": index}
                for index, question in enumerate(questions[start - 1:start - 1 + count], start)]
    last = selected[-1]["number"]
    title = source.get("name") or "学习通题目"
    summary = {"format": output, "title": title, "total": len(questions),
               "count": len(selected), "from": start, "to": last}
    summary.update({key: source[key] for key in ("work_id", "jobid") if source.get(key)})
    summary.update({key: source[key] for key in ("read_only", "message") if key in source})
    if last < len(questions):
        summary["next_start"] = last + 1

    return selected, summary


def write_question_file(client, selected, summary, filename=""):
    output, title = summary["format"], summary["title"]
    assets = QuestionImages(client, count=80, budget=32 * 1024 * 1024)
    if output == "md":
        from .question_markdown import write_markdown
        path, missing, status, issues = write_markdown(title, selected, assets, filename)
        summary.update(review_status=status, issues=issues, export_id=path.parent.name,
                       next_tool="review_question_markdown", cursor=0)
    else:
        if output == "html":
            from .question_html import write_html as writer
        elif output == "pdf":
            from .question_pdf import write_pdf as writer
        else:
            raise ChaoxingError("请选择 HTML、PDF 或 Markdown 文件格式")
        path, missing = writer(title, selected, assets, filename)
    summary[f"{output}_path"] = str(path)
    summary["unavailable_images"] = missing
    return path
