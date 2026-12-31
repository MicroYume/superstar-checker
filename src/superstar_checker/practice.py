"""对话模型负责拟题；这里校验题卷并生成可在本机反复练习的文件。"""

import re
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, StrictBool, ValidationError, model_validator

from . import session_store
from .creator_import import import_summary, render_import
from .export_files import export_path
from .practice_html import render_quiz

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class PracticeQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["单选", "多选", "判断", "填空", "简答"]
    stem: Text
    choices: list[Text] = Field(default_factory=list, max_length=8, description="选择题按 A 起的顺序给选项正文，不带字母")
    answer: Text | Annotated[list[Text], Field(min_length=1, max_length=12)] = Field(
        description='单选 "B"，多选 "AC"，判断 "true" 或 "false"，填空按空给字符串数组，简答给参考答案')
    explanation: Text

    @model_validator(mode="after")
    def check_answer(self):
        if self.type in ("单选", "多选"):
            if len(self.choices) < 2 or len(set(self.choices)) != len(self.choices):
                raise ValueError("选择题需要 2 至 8 个互不重复的选项")
            if not isinstance(self.answer, str):
                raise ValueError("选择题答案请用字母字符串")
            letters = self.answer.upper()
            if len(set(letters)) != len(letters) or not set(letters) <= set("ABCDEFGH"[:len(self.choices)]):
                raise ValueError("答案字母重复或超出选项范围")
            if (self.type == "单选") != (len(letters) == 1):
                raise ValueError("单选只给一个字母，多选至少给两个字母")
            self.answer = "".join(sorted(letters))
        elif self.choices:
            raise ValueError("只有单选和多选需要 choices")
        elif self.type == "判断" and self.answer not in ("true", "false"):
            raise ValueError('判断题答案请用字符串 "true" 或 "false"')
        elif self.type == "填空":
            if not isinstance(self.answer, list) or self.stem.count("___") != len(self.answer):
                raise ValueError("填空题每空用 ___ 标记，answer 数组长度须与空数一致")
        elif self.type == "简答" and not isinstance(self.answer, str):
            raise ValueError("简答题请给一段参考答案")
        return self


class PracticeQuiz(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    questions: list[PracticeQuestion] = Field(min_length=1, max_length=50)


def duplicate_groups(questions):
    by_stem = {}
    for n, q in enumerate(questions, 1):
        key = ' '.join(re.sub(r'\[\[img:\d+\]\]', '[图]', q.stem).split()).replace('？', '?')
        by_stem.setdefault(key, []).append(n)
    return [g for g in by_stem.values() if len(g) > 1]


def resolve_duplicates(quiz, keep):
    groups = duplicate_groups(quiz.questions)
    if not groups or keep is True:
        return quiz, None
    if keep is None:
        return quiz, dict(status='needs_user_choice', question='有重复的题，是否要保留？',
                          default='keep', duplicate_groups=groups, count=len(quiz.questions),
                          message='默认建议保留。请先询问用户；不保留只去掉各字段完全相同的题。')
    unique = []
    for q in quiz.questions:
        if q not in unique:
            unique.append(q)
    return quiz.model_copy(update={'questions': unique}), None


def read_quiz(path: str | Path) -> PracticeQuiz:
    with Path(path).open("rb") as source:
        data = source.read(2 * 1024 * 1024 + 1)
    if len(data) > 2 * 1024 * 1024:
        raise ValueError("练习卷 JSON 不能超过 2 MiB")
    try:
        return PracticeQuiz.model_validate_json(data.decode("utf-8-sig"))
    except UnicodeDecodeError:
        raise ValueError("请将题库保存为 UTF-8 编码的 JSON 文件") from None
    except ValidationError as exc:
        # 不在命令行或 MCP 错误中回显整道题及答案。
        error = exc.errors(include_url=False, include_input=False)[0]
        loc = error["loc"]
        if len(loc) >= 2 and loc[0] == "questions" and isinstance(loc[1], int):
            where = f"第 {loc[1] + 1} 题" + (f"的 {loc[2]}" if len(loc) > 2 else "")
        else:
            where = str(loc[0]) if loc else "题库"
        reason = error.get("ctx", {}).get("error") if error["type"] == "value_error" else None
        reason = reason or {"missing": "缺少必填项", "json_invalid": "JSON 格式有误，请检查引号和逗号",
                            "literal_error": "题型请用单选、多选、判断、填空或简答",
                            "extra_forbidden": "多余字段，请删除"}.get(error["type"], "格式或长度有误，请核对使用说明中的题库示例")
        raise ValueError(f"{where}：{reason}") from None


def write_quiz(quiz: PracticeQuiz, *, prepare_import: bool = False) -> dict:
    bank = quiz.model_dump_json(indent=2).encode("utf-8")
    if len(bank) > 2 * 1024 * 1024:
        raise ValueError("题库超过 2 MiB，请分成多份练习卷")
    text = render_import(quiz).encode("utf-8") if prepare_import else None
    html = render_quiz(quiz)
    page = export_path(session_store.STORE_DIR / "exports" / "practice", quiz.title, "html")
    source = page.with_suffix(".json")
    files = [(source, bank), (page, html.encode("utf-8"))]
    if text is not None:
        files.append((page.with_suffix(".txt"), text))
    created = []
    try:
        for path, content in files:
            with path.open("xb") as out:
                created.append(path)
                out.write(content)
    except OSError:
        for path in created:
            path.unlink(missing_ok=True)
        if not any(page.parent.iterdir()):
            page.parent.rmdir()
        raise
    result = {"title": quiz.title, "count": len(quiz.questions), "practice_id": page.parent.name,
              "html_path": str(page), "json_path": str(source),
              "message": "打开 HTML 离线练习。JSON 含答案和解析，可用于重新生成。"}
    if text is not None:
        result.update(import_summary(quiz, page.with_suffix(".txt")))
        result["message"] += "同目录 TXT 用于智能导入，尚未上传或发布。"
    return result


def register(guard, list_tool):
    @list_tool
    @guard
    def create_practice_quiz(quiz: PracticeQuiz, prepare_import: bool = False,
                             keep_duplicates: StrictBool | None = None) -> dict:
        """AI 出题：根据资料拟题或整理用户提供的原题，每卷 1–50 题，传标题、题目、答案与解析。
        支持单选、多选、判断、填空（每空写 ___）和简答。只生成本地 HTML 和可复用 JSON，
        无需登录，不上传。重复题先问用户，默认建议保留。需要本机导题文本时传 prepare_import=true，同时生成含答案的智能导入 TXT 和 import_uri。
        导入时每个字段只写一行，不带题型和题号，填空每空只给一个不含分号或空白的答案。
        也可稍后用 practice_id 导出文本。给用户 HTML 入口，除非要求，先别展示答案。"""
        quiz, prompt = resolve_duplicates(quiz, keep_duplicates)
        return prompt or write_quiz(quiz, prepare_import=prepare_import)
