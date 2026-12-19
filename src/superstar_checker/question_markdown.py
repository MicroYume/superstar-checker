"""导出原题 Markdown，并让能看图的 MCP 客户端逐批核对成稿。"""

import base64
import hashlib
import json
import re
from html import escape
from io import BytesIO
from threading import RLock

from mcp.types import CallToolResult, ImageContent, TextContent
from PIL import Image

from .export_files import export_path, find_export
from .question_content import labeled_choices
from .question_export import preview_png
from .question_tables import table_html
from .session_store import STORE_DIR

EXPORT_DIR = STORE_DIR / "exports"
_LOCK = RLock()
_PREVIEW_LIMIT = 768 * 1024


def _plain(text):
    return " ".join(text.split())


def _md(text):
    return re.sub(r"([\\`*_\[\]#!|~$])", r"\\\1", escape(_plain(text), quote=False))


def _compose(parts, path, images, *, in_cell=False):
    markdown, pictures = [], []
    missing = 0
    def render_cell(parts):
        nonlocal missing
        body, refs, failed = _compose(parts, path, images, in_cell=True)
        pictures.extend(refs)
        missing += failed
        return body

    encode = escape if in_cell else _md
    for part in parts:
        if isinstance(part, str) or "mathml" in part:
            text = part if isinstance(part, str) else part["text"]
            if text.strip():
                markdown.append(encode(text))
            continue
        if "rows" in part:
            table = table_html(part, render_cell)
            markdown.append(table if in_cell else "\n\n" + table + "\n\n")
            continue
        data = images.get(part["url"]) if part["url"] else None
        alt = _plain(part.get("alt", "") or "题图")
        if data is None:
            missing += 1
            markdown.append(encode(f"[{alt} · 图片未能读取]"))
            continue
        digest = hashlib.sha256(data).hexdigest()
        ref = f"images/{digest}.png"
        asset = path.parent / ref
        if not asset.exists():
            asset.parent.mkdir(exist_ok=True)
            asset.write_bytes(data)
        pictures.append(digest)
        markdown.append(f'<img alt="{escape(alt)}" src="{ref}">' if in_cell else f"![{_md(alt)}]({ref})")
    return re.sub(r" *\n(?: *\n)+ *", "\n\n", " ".join(markdown)).strip(), pictures, missing


def _preview(data):
    data = preview_png(data)
    if len(data) <= _PREVIEW_LIMIT:
        return "image/png", data
    # 导出的 PNG 保持原样。仅对 MCP 预览压缩，无法辨认时由模型报告。
    with Image.open(BytesIO(data)) as picture:
        flat = Image.new("RGB", picture.size, "white")
        flat.paste(picture, mask=picture.getchannel("A") if "A" in picture.getbands() else None)
        for size in (1600, 1200, 800, 512):
            flat.thumbnail((size, size), Image.Resampling.LANCZOS)
            output = BytesIO()
            flat.save(output, "JPEG", quality=85)
            if output.tell() <= _PREVIEW_LIMIT:
                return "image/jpeg", output.getvalue()
    raise ValueError("核对图片超过预览上限")


def _manifest(path):
    return path.parent / ".question-review.json"


def _store(path, state):
    target = _manifest(path)
    temp = target.with_suffix(".tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    temp.replace(target)


def _check(path, state, *, check_images=True):
    """从磁盘重新读取最终成稿，核对各题、每个选项行以及实际图片内容。"""
    lines = path.read_text(encoding="utf-8").splitlines()
    if len(lines) != len(state["lines"]):
        return "成稿行数与导出时不符"
    for row in state["rows"]:
        segment = slice(row["line"], row.get("end_line", row["line"] + 1))
        if lines[segment] != state["lines"][segment]:
            return f"第 {row['question']} 题的{row['label']}与原页对应内容不符"
    if lines != state["lines"]:
        return "成稿题序或正文已变化"
    if not check_images:
        return ""
    for digest in dict.fromkeys(d for row in state["rows"] for d in row["pictures"]):
        img = path.parent / "images" / (digest + ".png")
        if not re.fullmatch("[0-9a-f]{64}", digest) or not img.is_file() or hashlib.sha256(img.read_bytes()).hexdigest() != digest:
            row = next(row for row in state["rows"] if digest in row["pictures"])
            return f"第 {row['question']} 题 · {row['label']} 的配图内容已变化或文件缺失"
    return ""


def write_markdown(title, questions, images, filename=""):
    path = export_path(EXPORT_DIR, title, "md", filename)
    lines, rows = [f"# {_md(title)}", ""], []
    warnings = []
    missing = 0
    for q in questions:
        n = q["number"]
        lines.extend([f"## 第 {n} 题 · {_md(q['type_name'])}", ""])
        originals = [q["stem_evidence"], *q["choice_evidence"]]
        choices = list(labeled_choices(q))
        if q["type"] in ("0", "1") and not choices:
            warnings.append(f"第 {n} 题未识别到选择题选项")
        labels = [label for label, _, _ in choices]
        if len(labels) != len(set(labels)):
            warnings.append(f"第 {n} 题出现重复选项字母")
        for position, (label, parts, warning) in enumerate([("题干", q["stem"], ""), *choices]):
            body, pics, failed = _compose(parts, path, images)
            evidence = originals[position]
            source = evidence["visible"]
            if evidence["aria"]:
                source += " [页面标签] " + evidence["aria"]
            if position and evidence["marks"]:
                source += " [原页字母] " + "、".join(dict.fromkeys(evidence["marks"]))
            for issue in set(evidence["issues"]):
                warnings.append(f"第 {n} 题 · {label} · {issue}")
            original_images = [hashlib.sha256(data).hexdigest() if (data := images.assets.get(url)) else None
                               for url in evidence["urls"]]
            if original_images != pics:
                warnings.append(f"第 {n} 题 · {label} 的成稿配图与原页不符")
            missing += failed
            if warning or failed or not body or not source:
                issue = warning or ("图片缺失" if failed else "内容为空")
                warnings.append(f"第 {n} 题 · {label} · {issue}")
            if position:
                if body.startswith("<table>"):
                    body = "\n\n" + body
                body = f"- **{label}**　" + body.replace("\n", "\n  ")
            start = len(lines)
            lines.extend(body.split("\n"))
            rows.append({"question": n, "label": label, "source": source,
                         "line": start, "end_line": len(lines), "pictures": pics})
            lines.append("")
        for i in range(q["blank_count"]):
            lines.extend([f"第 {i + 1} 空　＿＿＿＿＿＿", ""])
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    # 每一张原图单列一个核对位置，避免多图题超过客户端单条消息容量。
    steps = [(i, j) for i, row in enumerate(rows) for j in range(max(1, len(row["pictures"])))]
    state = {"rows": rows, "steps": steps, "lines": lines, "warnings": warnings, "cursor": 0,
             "seen": False, "status": "pending_visual_review"}
    reason = _check(path, state)
    if reason:
        warnings.append(reason)
        state["status"] = "needs_attention"
    _store(path, state)
    return path, missing, state["status"], warnings


def _json(obj):
    return TextContent(type="text", text=json.dumps(obj, ensure_ascii=False))


def review(export_id, cursor, verdict):
    with _LOCK:
        path = find_export(EXPORT_DIR, export_id, "md")
        state = json.loads(_manifest(path).read_text(encoding="utf-8"))
        rows = state["rows"]
        steps = state["steps"]
        final_step = state.get("end") == len(steps) and verdict != "read"
        issue = _check(path, state, check_images=final_step or state["status"] == "verified")
        if issue:
            state["status"] = "needs_attention"
            if issue not in state["warnings"]:
                state["warnings"].append(issue)
            _store(path, state)
        status = state["status"]
        if status in ("verified", "needs_attention"):
            return CallToolResult(content=[_json({"status": status, "issues": state["warnings"],
                                                  "markdown_path": str(path)})])
        if cursor != state["cursor"] or (verdict != "read" and not state["seen"]):
            return CallToolResult(content=[_json({"status": "read_required", "cursor": state["cursor"]})])
        if verdict in ("mismatch", "unreadable"):
            row = rows[steps[cursor][0]]
            end_row = rows[steps[state["end"] - 1][0]]
            labels = row["label"] if row == end_row else f"{row['label']} 至 {end_row['label']}"
            state["warnings"].append(f"第 {row['question']} 题 · {labels}"
                                     + ("发现错位" if verdict == "mismatch" else "无法看清"))
        if verdict != "read":
            cursor = state["cursor"] = state["end"]
            state["seen"] = False
            if cursor == len(steps):
                state["status"] = "needs_attention" if state["warnings"] else "verified"
                _store(path, state)
                return CallToolResult(content=[_json({"status": state["status"], "checked_rows": len(rows),
                                                      "issues": state["warnings"],
                                                      "markdown_path": str(path)})])
        # 每批最多一个有图的行，图片较多的行按单图交付，保证客户端能看到每一张图。
        evidence = []
        lines = path.read_text(encoding="utf-8").splitlines()
        end = cursor
        while end < min(cursor + 8, len(steps)):
            i, j = steps[end]
            row = rows[i]
            if end > cursor and (row["pictures"] or row["question"] != rows[steps[cursor][0]]["question"]):
                break
            evidence.append(_json({"question": row["question"], "label": row["label"],
                                   "source": row["source"], "markdown": "\n".join(
                                       lines[row["line"]:row.get("end_line", row["line"] + 1)])}))
            for digest in row["pictures"][j:j+1]:
                evidence.append(_json({"source_image": j + 1, "markdown_image": f"images/{digest}.png"}))
                asset = path.parent / "images" / (digest + ".png")
                data = asset.read_bytes() if asset.is_file() else b""
                if hashlib.sha256(data).hexdigest() != digest:
                    state["warnings"].append(f"第 {row['question']} 题 · {row['label']} 的配图已变化或缺失")
                    state["status"] = "needs_attention"
                    _store(path, state)
                    return CallToolResult(content=[_json({"status": state["status"], "issues": state["warnings"]})])
                mime, data = _preview(data)
                evidence.append(ImageContent(type="image", mimeType=mime,
                                             data=base64.b64encode(data).decode("ascii")))
            end += 1
            if row["pictures"]:
                break
        state.update(end=end, seen=True)
        _store(path, state)
        return CallToolResult(content=[_json({"status": "review_required", "cursor": cursor,
                                             "remaining_steps": len(steps) - end,
                                             "instruction": "逐行比对原题、字母、图片和成稿。看清且一致才回传 matched，"
                                                            "错位传 mismatch，看不到或不确定传 unreadable。"}), *evidence])
