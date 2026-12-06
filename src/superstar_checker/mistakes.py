"""导出平台明确判错的题目及其本地图片到 Markdown。"""

import re
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from .decode import page_text_cleaner
from .question_content import read_parts
from .question_tables import QuestionSoup, table_html
from .question_export import QuestionImages
from .session_store import STORE_DIR

EXPORT_DIR = STORE_DIR / "exports"


def _markdown(text):
    return re.sub(r"([\\`*_\[\]#|~$])", r"\\\1", escape(text, quote=False))


def _verdict(block):
    # 选项内也可能含正误图标。只采信批阅区中的标记。
    scopes = block.select(".mark_score, .mark_judge_name, .mark_answer, .marking, .markingResult")
    markers = {"marking_bandui": "partial", "marking_cuo": "wrong", "marking_dui": "correct"}
    found = set()
    for scope in scopes:
        for tag in [scope, *scope.select(".marking_bandui, .marking_cuo, .marking_dui")]:
            found.update(markers[c] for c in tag.get("class", []) if c in markers)
    return found.pop() if len(found) == 1 else "unknown"


def _review_questions(html, url):
    soup = QuestionSoup(html, "html.parser")
    clean = page_text_cleaner(html)
    heading = soup.select_one(".workTitle, .work-title, .ceyan_name h3, h2.mark_title") or soup.title
    title = clean(heading.get_text(" ", strip=True)) if heading else "学习通作业"
    blocks = soup.select("div.singleQuesId, div.questionLi")
    if not blocks:
        # 旧版题干和批阅信息同属一个父容器。共用容器时无法可靠匹配。
        for stem in soup.select("div.TiMu"):
            if len(stem.parent.select("div.TiMu")) == 1:
                blocks.append(stem.parent)
            else:
                blocks.append(stem)
    counts = dict.fromkeys(("wrong", "correct", "partial", "unknown"), 0)
    wrong = []
    for number, block in enumerate(blocks, 1):
        verdict = _verdict(block)
        counts[verdict] += 1
        if verdict != "wrong":
            continue
        def parts(node):
            return read_parts(node, url, clean) if node else []

        def answer(selector, fallback):
            nodes = block.select(selector) or block.select(fallback)
            nodes = [node for node in nodes if not any(parent in nodes for parent in node.parents)]
            return [p for node in nodes for p in parts(node)]

        stem = block.select_one(".mark_name .qtContent, .Zy_TItle") or block.select_one(".TiMu, .Cy_TItle")
        choices = block.select(".mark_letter > li, .Zy_ulTop > li") or block.select(".answerBg")
        wrong.append({"number": number, "stem": parts(stem),
                      "choices": [parts(node) for node in choices],
                      "mine": answer(".stuAnswerContent", ".mark_key .colorDeep, .colorDeep"),
                      "correct": answer(".rightAnswerContent", ".mark_key .colorGreen, .colorGreen")})
    return title, counts, wrong


def export_review(client, html, url):
    title, counts, questions = _review_questions(html, url)
    report = {"title": title, "counts": counts, "markdown_path": None}
    if not questions:
        report["message"] = ("本页缺少可识别的批阅结果" if not sum(counts.values()) or counts["unknown"]
                             else "本页没有明确判错的题目")
        return report
    images = QuestionImages(client, count=80, budget=32 * 1024 * 1024)
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    destination = EXPORT_DIR / f"mistakes-{uuid4().hex}"
    missing = 0
    with TemporaryDirectory(dir=EXPORT_DIR) as temporary:
        staging = Path(temporary) / "notebook"
        staging.mkdir()
        paths = {}

        def render(parts, fallback="", *, in_cell=False):
            nonlocal missing
            pieces = []
            for part in parts:
                if isinstance(part, str):
                    pieces.append(escape(part) if in_cell else _markdown(part))
                    continue
                if "rows" in part:
                    table = table_html(part, lambda cell: render(cell, in_cell=True))
                    pieces.append(table if in_cell else "\n\n" + table + "\n\n")
                    continue
                source = part["url"]
                if source not in paths:
                    data = images.get(source)
                    paths[source] = None
                    if data:
                        (staging / "images").mkdir(exist_ok=True)
                        path = f"images/figure-{len(paths)}.png"
                        (staging / path).write_bytes(data)
                        paths[source] = path
                label = part.get("alt") or "题图"
                alt = escape(label) if in_cell else _markdown(label)
                if paths[source]:
                    pieces.append(f'<img src="{paths[source]}" alt="{alt}">' if in_cell
                                  else f"![{alt}]({paths[source]})")
                else:
                    pieces.append(f"（图片无法读取：{alt}）")
                    missing += 1
            return " ".join(pieces) or fallback

        lines = [f"# {_markdown(title)} · 错题本"]
        for q in questions:
            lines.extend(["", f"## 第 {q['number']} 题", "", render(q["stem"], "题干未显示"), ""])
            for choice in q["choices"]:
                lines.append("- " + render(choice, "选项未显示"))
            lines.extend(["", "**我的答案**　" + render(q["mine"], "页面未显示"),
                          "", "**参考答案**　" + render(q["correct"], "页面未显示")])
        (staging / "错题本.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        staging.rename(destination)
    return {**report, "markdown_path": str(destination / "错题本.md"), "unavailable_images": missing}
