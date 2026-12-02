"""把同一份有序题目内容转换成紧凑文本或带图文件。"""

import base64
import binascii
import re
from io import BytesIO

from PIL import Image, ImageOps

from .client import ChaoxingError
from .work import is_chaoxing_url

_IMAGE_LIMIT = 4 * 1024 * 1024
_DATA_IMAGE = re.compile(r"^data:image/(?:png|jpeg|gif|webp);base64,", re.I)


class QuestionImages:
    def __init__(self, client, *, count: int, budget: int):
        self.client = client
        self.remaining = budget
        self.count = count
        self.assets: dict[str, bytes | None] = {}

    def get(self, url: str) -> bytes | None:
        if url not in self.assets:
            if len(self.assets) >= self.count or self.remaining <= 0:
                return None
            try:
                data = self._read(url)
                asset = self._prepare_png(data) if data else None
            except (ChaoxingError, OSError, ValueError, binascii.Error, Image.DecompressionBombError):
                asset = None
            if asset is not None and len(asset) <= self.remaining:
                self.remaining -= len(asset)
            else:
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
                url, allow_url=is_chaoxing_url, max_bytes=_IMAGE_LIMIT,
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


def number_parts(question: dict):
    """给一题的各处图片编号，保持所在题干或选项。"""
    number = 0
    for parts in [question["stem"], *question["choices"]]:
        numbered = []
        for part in parts:
            if isinstance(part, str):
                numbered.append(part)
            elif "text" in part:
                numbered.append(part["text"])
            else:
                number += 1
                numbered.append((number, part))
        yield numbered


def parts_as_text(parts) -> str:
    return " ".join(part if isinstance(part, str) else f"[图{part[0]}]" for part in parts)
