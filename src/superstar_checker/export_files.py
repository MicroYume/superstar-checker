"""文件使用可读名称，MCP 资源使用独立的导出编号。"""

import re
import unicodedata
from uuid import uuid4


def export_path(root, title, extension, filename=""):
    name = unicodedata.normalize("NFC", (filename.strip() or title))
    name = re.sub(r'[<>:"/\\|?*]|[\x00-\x1f\x7f]', "_", name).strip(" .")
    name = re.sub(rf"\.{extension}$", "", name, flags=re.I).strip(" .")
    name = name.encode("utf-8")[:160].decode("utf-8", "ignore").rstrip(" .") or "学习通题目"
    if re.fullmatch(r"(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\..*)?", name, re.I):
        name = "_" + name
    folder = root / uuid4().hex
    folder.mkdir(parents=True)
    return folder / f"{name}.{extension}"


def find_export(root, export_id, extension):
    if not re.fullmatch(r"[a-f0-9]{32}", export_id):
        raise ValueError("导出编号无效")
    folder = root / export_id
    matches = list(folder.glob(f"*.{extension}")) if folder.is_dir() else []
    if len(matches) == 1:
        return matches[0]
    # 已经分享的旧版资源仍使用 questions-<编号> 命名。
    legacy = root / f"questions-{export_id}.{extension}"
    if legacy.is_file():
        return legacy
    raise FileNotFoundError("找不到该导出文件")
