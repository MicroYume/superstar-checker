"""把 PracticeQuiz 渲染成学习通教师端「智能导入」可粘贴的纯文本。

按网页实测的五题混合卷格式输出。缺少题号和题型时，多道题可能被合并；
填空题用全角分号划分不同空。本模块只生成本地文件，不接触平台。
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING

from . import session_store
from .export_files import export_path, find_export

if TYPE_CHECKING:
    from .practice import PracticeQuestion, PracticeQuiz


def _check_single_line(text: str, field: str, question_index: int) -> str:
    """字段必须是单行纯文本：换行会把一题拆成多题，官方识别按行切分。"""
    if text.splitlines() != [text]:
        raise ValueError(
            f"第 {question_index + 1} 题的{field}含换行，智能导入按行识别题目，"
            "多行内容会被拆成多题，请先改成单行。"
        )
    if "\x00" in text or "{{" in text or "}}" in text:
        raise ValueError(f"第 {question_index + 1} 题的{field}含特殊控制符或复合题标记，请改写。")
    return text


def _render_choices(question: PracticeQuestion, index: int) -> list[str]:
    lines = []
    for offset, choice in enumerate(question.choices):
        letter = chr(ord("A") + offset)
        text = _check_single_line(choice, f"选项 {letter}", index)
        if re.match(r"^[A-H][.．、]\s*", text):
            raise ValueError(f"第 {index + 1} 题选项 {letter} 请只写正文，去掉自带的选项字母。")
        lines.append(f"{letter}.{text}")
    return lines


def _render_answer(question: PracticeQuestion, index: int) -> str:
    if question.type == "判断":
        return "答案：" + ("对" if question.answer == "true" else "错")
    if question.type == "填空":
        blanks = [
            _check_single_line(item, f"填空答案第 {n + 1} 空", index)
            for n, item in enumerate(question.answer)
        ]
        if re.findall(r"_+", question.stem) != ["___"] * len(blanks):
            raise ValueError(f"第 {index + 1} 题请用独立的 ___ 表示每一空，空与空之间加分隔文字。")
        for n, blank in enumerate(blanks, 1):
            if re.search(r"[\s;；]", blank):
                raise ValueError(f"第 {index + 1} 题第 {n} 空不能含空白或分号，请每空只写一个答案。")
        return "答案：" + "；".join(blanks)
    return "答案：" + _check_single_line(question.answer, "答案", index)


def render_import(quiz: PracticeQuiz) -> str:
    """渲染成泛雅智能导入编辑区可整体粘贴的纯文本。

    只输出实测支持的题型：单选、多选、判断、填空、简答。
    任何一题不满足单行约束就整体报错，避免部分成功。
    """
    blocks = []
    for index, question in enumerate(quiz.questions):
        if question.type not in ("单选", "多选", "判断", "填空", "简答"):
            raise ValueError(f"第 {index + 1} 题题型「{question.type}」没有验证过导入格式，暂不支持。")
        stem = _check_single_line(question.stem, "题干", index)
        explanation = _check_single_line(question.explanation, "解析", index)
        if re.match(r"^(?:答案(?:解析)?|解析|难易程度|知识点|课程目标)\s*[:：]", stem):
            raise ValueError(f"第 {index + 1} 题题干开头与智能导入字段冲突，请改写。")
        if re.match(r"^(?:【[^】]+】|\d+(?:[、．]|\.(?!\d)))", stem):
            raise ValueError(f"第 {index + 1} 题请去掉题干开头的题型标记或题号。")
        lines = [f"{index + 1}.【{question.type}题】{stem}"]
        if question.choices:
            lines.extend(_render_choices(question, index))
        lines.append(_render_answer(question, index))
        lines.append("答案解析：" + explanation)
        blocks.append("\n".join(lines))
    text = "\n\n".join(blocks) + "\n"
    if len(text.encode("utf-8")) > 2 * 1024 * 1024:
        raise ValueError("导入文本超过 2 MiB，请分卷")
    return text


def import_counts(quiz: PracticeQuiz) -> dict:
    return {"type_counts": dict(Counter(q.type for q in quiz.questions)),
            "blank_counts": {str(i): len(q.answer) for i, q in enumerate(quiz.questions, 1) if q.type == "填空"}}


def import_summary(quiz: PracticeQuiz, path: Path) -> dict:
    """让操作网页的 AI 能读取同一份文本并检查识别结果，默认回复不泄露答案。"""
    folder = path.parent
    return {"text_path": str(path), "import_uri": f"question-import://{folder.parent.name}/{folder.name}",
            **import_counts(quiz),
            "import_status": "local_only"}


def read_import_text(kind: str, export_id: str) -> str:
    if kind not in ("practice", "question-import"):
        raise ValueError("导入文本目录无效")
    root = session_store.STORE_DIR / "exports" / kind
    path = find_export(root, export_id, "txt")
    if path.resolve().parent != root.resolve() / export_id or path.is_symlink():
        raise ValueError("导入文本路径无效")
    with path.open("rb") as source:
        data = source.read(2 * 1024 * 1024 + 1)
    if len(data) > 2 * 1024 * 1024:
        raise ValueError("导入文本超过 2 MiB，请分卷")
    return data.decode("utf-8")


def write_import(quiz: PracticeQuiz) -> dict:
    """整卷校验通过后再分配目录；只返回摘要和入口，避免直接展示答案。"""
    data = render_import(quiz).encode("utf-8")
    path = export_path(session_store.STORE_DIR / "exports" / "question-import", quiz.title, "txt")
    created = False
    try:
        with path.open("xb") as out:
            created = True
            out.write(data)
    except OSError:
        if created:
            path.unlink(missing_ok=True)
        if not any(path.parent.iterdir()):
            path.parent.rmdir()
        raise
    return {"title": quiz.title, "count": len(quiz.questions), **import_summary(quiz, path),
            "message": "仅生成本地 TXT，含答案和解析。复制到学习通「题库 → 批量导入 → 智能导入」，"
                       "识别后核对题型、空数和答案。尚未上传或发布。"}
