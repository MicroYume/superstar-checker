"""对话读题。图号按题内位置分配，续读按去重后的图片推进。"""

import base64
import json
import re
from threading import Lock
from time import monotonic
from uuid import uuid4

from mcp.types import CallToolResult, ImageContent, TextContent

from . import work
from .client import ChaoxingError
from .question_content import labeled_choices
from .question_export import QuestionImages, number_parts, numbered_images, parts_as_text, select_questions

_PAGES = {}
_LOCK = Lock()
_TTL = 1800


def clear_pages():
    with _LOCK:
        _PAGES.clear()


def _describe(questions, compact=False):
    items, catalog = [], {}
    for q in questions:
        item = {key: q[key] for key in ("number", "id", "type_name")}
        if compact:
            if q["blank_count"]:
                item["blanks"] = q["blank_count"]
        else:
            item.update({k: q[k] for k in ("type", "title", "options", "blank_count", "declared_blanks",
                                            "attachment_types", "attachment_count", "attachment_warning",
                                            "answer_formats", "formula_count") if k in q})
            item.update(choices=[], images=[])
        choices = list(labeled_choices(q))
        normalized = q if compact else {**q, "choices": [body for _, body, _ in choices]}
        areas = list(number_parts(normalized, keep_missing=True))
        occurrences = [ref["url"] for area in areas for _, ref in numbered_images(area)]
        used = set(occurrences)
        other = [ref for ref in q.get("images", []) if ref["url"] not in used]
        if other:
            # 兼容图片单独放在题干、选项容器外的页面。缺少归属时不推断选项字母。
            areas.append(list(enumerate(other, len(occurrences) + 1)))
        for index, parts in enumerate(areas):
            text = parts_as_text(parts)
            refs = list(numbered_images(parts))
            if not index:
                item["stem"] = text
                label = "题干"
            elif index > len(choices):
                label = "题内附图（位置待确认）"
                item["extra_images"] = text
            else:
                label, _, reason = choices[index - 1]
                if compact:
                    item.setdefault("options", []).append(text)
                else:
                    choice = {"label": label, "content": text, "images": [n for n, _ in refs]}
                    if reason:
                        choice["warning"] = reason
                    item["choices"].append(choice)
            for number, info in refs:
                url = info["url"]
                ref = {"number": q["number"], "image": number}
                if url not in catalog:
                    catalog[url] = {"asset": len(catalog) + 1, "first": ref, "refs": []}
                entry = catalog[url]
                if entry["refs"]:
                    item.setdefault("image_refs", {})[str(number)] = entry["first"]
                entry["refs"].append({**ref, "position": label})
                if not compact:
                    item["images"].append({"image": number, "asset": entry["asset"], "position": label,
                                           "alt": info.get("alt", "")})
                if info.get("alt"):
                    entry.setdefault("alt", info["alt"])
        items.append(item)
    return items, list(catalog.items())


def _batch(client, catalog, result, token="", offset=0, *, compact=False):
    assets = QuestionImages(client, count=12, budget=8 * 1024 * 1024, preview=True)
    blocks, delivered, failed = [], [], []
    owner = assets.owner
    while offset < len(catalog) and len(assets.assets) < assets.count and assets.remaining:
        url, entry = catalog[offset]
        data = assets.get(url)
        if assets.deferred:
            break
        offset += 1
        info = {k: v for k, v in entry.items() if k != "first"}
        if not data:
            failed.append({**info, "reason": assets.failures[url]})
            continue
        delivered.append({**info, "block": len(delivered) + 1})
        if compact:
            first = entry["first"]
            label = f"第 {first['number']} 题 · 图 {first['image']}"
            blocks.append(TextContent(type="text", text=label))
        blocks.append(ImageContent(type="image", mimeType="image/png", data=base64.b64encode(data).decode("ascii")))
    cursor = None
    with _LOCK:
        if str(client.uid) != owner:
            raise ChaoxingError("登录账号已变化，请重新读题。")
        if offset < len(catalog):
            token = token or uuid4().hex
            _PAGES[token] = (client, owner, monotonic(), catalog)
            if len(_PAGES) > 8:
                del _PAGES[min(_PAGES, key=lambda k: _PAGES[k][2])]
            cursor = f"{token}:{offset}"
            result["next_tool"] = "get_question_images"
    result.update(image_total=len(catalog), image_map=delivered, unavailable_images=failed,
                  next=cursor, complete=cursor is None)
    if failed:
        by_number = {q["number"]: q for q in result.get("questions", [])}
        for row in failed:
            for ref in row["refs"]:
                if ref["number"] in by_number:
                    by_number[ref["number"]].setdefault("unavailable_images", []).append(
                        {"image": ref["image"], "alt": row.get("alt", ""), "reason": row["reason"]})
    if not blocks and not compact:
        return result
    text = TextContent(type="text", text=json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return CallToolResult(content=[text, *blocks], structuredContent=None if compact else result)


def read_questions(client, source, start=1, limit=None, *, compact=False):
    selected, summary = select_questions(source, "text" if compact else "questions", start, limit)
    if not compact:
        summary.update({k: v for k, v in source.items() if k != "questions"})
    summary["questions"], catalog = _describe(selected, compact)
    return _batch(client, catalog, summary, compact=compact)


def draft_result(result):
    """公式预览直接以 MCP 图片块呈现，结构化结果只保留题号和图序。"""
    images = result.pop("formula_previews", None)
    if not images:
        return result
    content = [TextContent(type="text", text=json.dumps(result, ensure_ascii=False))]
    for index, image in enumerate(images, 1):
        content.append(TextContent(type="text", text=f"公式图 {index}"))
        content.append(ImageContent(type="image", mimeType="image/png", data=image))
    return CallToolResult(content=content, structuredContent=result)


def read_images(client, cursor="", work_id="", question_number=None, question_id=""):
    if cursor:
        if work_id or question_number is not None or question_id:
            raise ChaoxingError("续读只需传 cursor，按题重读请省略 cursor。")
        match = re.fullmatch(r"([0-9a-f]{32}):([0-9]{1,9})", cursor)
        with _LOCK:
            page = _PAGES.get(match[1]) if match else None
        if (not page or page[0] is not client or page[1] != str(client.uid)
                or monotonic() - page[2] > _TTL or not 0 < int(match[2]) < len(page[3])):
            raise ChaoxingError("图片续读位置无效或已过期，请重新读题。")
        return _batch(client, page[3], {}, match[1], int(match[2]))
    questions = work._WORK_CACHE.get(work_id, {}).get("questions", [])
    if not questions or "stem" not in questions[0]:
        raise ChaoxingError("请先用 get_homework 或 get_quiz_questions 读取题目。")
    selected = [q for q in questions if (question_number is None or q["number"] == question_number)
                and (not question_id or q["id"] == question_id)]
    if not selected or (question_id and len(selected) != 1):
        raise ChaoxingError("题号或题目 ID 无法唯一匹配，请检查 number 和 id。")
    _, catalog = _describe(selected)
    return _batch(client, catalog, {"work_id": work_id})
