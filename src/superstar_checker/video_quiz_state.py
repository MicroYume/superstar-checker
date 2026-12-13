"""视频互动题的逐题判定。只持久化题目与答案的摘要及平台判定。"""

import hashlib
import json
import os
import re
import tempfile
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

from . import session_store
from .client import ChaoxingError


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False).encode()).hexdigest()


@dataclass(frozen=True)
class Question:
    id: str
    kind: str
    start: float
    description: str
    options: tuple[tuple[str, str], ...]
    answer: str | None
    total: int | None
    member: str = field(repr=False)

    def fingerprint(self, answer):
        return _digest([self.id, self.kind, self.start, self.description, self.options, answer])

    def normalize(self, answer: str) -> str:
        if self.kind not in ("单选题", "多选题", "判断题"):
            raise ChaoxingError("暂只支持单选题、多选题和判断题")
        names = [key for key, _ in self.options]
        if not names or len(names) != len(set(names)) or any(not re.fullmatch("[A-Z]", k) for k in names):
            raise ChaoxingError("选项字母缺失或重复，请在学习通核对")
        letters = re.sub(r"[\s,，]", "", answer).upper()
        if not letters or not set(letters) <= set(names) or len(set(letters)) != len(letters):
            raise ChaoxingError("请使用本题的选项字母，不可重复，多选示例 A,C")
        if self.kind != "多选题" and len(letters) != 1:
            raise ChaoxingError("单选题和判断题只能选择一项")
        return ",".join(k for k in names if k in letters)

    def saved(self) -> str | None:
        if not self.answer:
            return self.answer
        try:
            return self.normalize(self.answer)
        except ChaoxingError:
            return None


def _record_path(scope, question):
    return session_store.STORE_DIR / "video-quiz" / (_digest([scope, question.id]) + ".json")


def remember(scope, question: Question, right: bool) -> bool:
    """只在重新读取的答案和本次判定一致时调用。不同题各写一份，避免并发覆盖。"""
    target = _record_path(scope, question)
    record = {"fingerprint": question.fingerprint(question.saved()), "right": right}
    temp_path = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
            temp_path = Path(tmp.name)
            tmp.write(json.dumps(record).encode())
        os.replace(temp_path, target)
        return True
    except OSError:
        if temp_path is not None:
            with suppress(OSError):
                temp_path.unlink(missing_ok=True)
        return False


def _previous(scope, question):
    try:
        row = json.loads(_record_path(scope, question).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (isinstance(row, dict) and type(row.get("right")) is bool
            and row.get("fingerprint") == question.fingerprint(question.saved())):
        return row["right"]
    return None


def grade(scope, questions: list[Question], right_count: int | None) -> tuple[dict, dict]:
    """只有剩余题目必然全对或全错时，才从整段视频的总分推断逐题结果。"""
    size = len(questions)
    answers = {q.id: q.saved() for q in questions}
    answered = [q for q in questions if answers[q.id]]
    statuses = {key: ("unanswered", "answer") if value == "" else ("unknown", "unknown")
                for key, value in answers.items()}
    state = "unknown"
    issue = ""
    if not size:
        state = "none"
    elif any(q.total != size for q in questions) or None in answers.values():
        issue = "题目总数或作答记录不完整，待确认"
    elif right_count is None:
        issue = "暂时无法读取累计成绩，待确认"
    elif not 0 <= right_count <= len(answered):
        issue = "累计成绩与已答数量矛盾，待确认"
    elif right_count == size:
        statuses = {q.id: ("correct", "full_score") for q in questions}
        state = "all_correct"
    else:
        known = {q.id: _previous(scope, q) for q in answered}
        missing = list(known.values()).count(None)
        remaining = right_count - sum(value is True for value in known.values())
        if not 0 <= remaining <= missing:
            issue = "本地判定与累计成绩矛盾，待确认"
        else:
            for key, value in known.items():
                if value is not None:
                    statuses[key] = ("correct" if value else "incorrect", "record")
                elif remaining in (0, missing):
                    statuses[key] = ("correct" if remaining else "incorrect", "inferred")
            state = "pending"
    score = {"state": state, "total": size,
             "answered": sum(bool(q.answer) for q in questions), "right": right_count,
             "unanswered": [], "incorrect": [], "unknown": []}
    for key, (status, _) in statuses.items():
        if status != "correct":
            score[status].append(key)
    if issue:
        score["detail"] = issue
    return score, statuses
