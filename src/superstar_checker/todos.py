"""合并在读课程的作业、收件箱通知和章节测验。在同一会话分批读取并合并。"""

import re
import threading
import time
from datetime import date, datetime
from urllib.parse import urljoin
from uuid import uuid4

from . import notice, work
from .client import CaptchaRequired, ChaoxingError, SessionExpired


def _deadline(text):
    # 有的页面同时列出开始、结束时间，取最后一个完整日期。
    matches = re.findall(r"(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})日?"
                         r"(?:[ T]+(\d{1,2}):(\d{2})(?::(\d{2}))?)?", text or "")
    if matches:
        try:
            return datetime(*(int(v or 0) for v in matches[-1]))
        except ValueError:
            pass
    return None


def _status(text):
    if any(s in text for s in ("未交", "未提交", "未做", "待提交", "待重做", "已退回",
                                "未完成", "缺交", "未开始", "待完成", "已暂存", "待做")):
        return "待完成"
    if any(s in text for s in ("已交", "已提交", "已完成", "已批阅", "已批改", "待批阅", "待批改")):
        return "已完成"
    return "待确认"


_SCANS = {}
_SCAN_LOCK = threading.Lock()
_TTL = 1800


class TodoScan:
    def __init__(self, client, due_from, due_to):
        try:
            self.start = date.fromisoformat(due_from) if due_from else None
            self.end = date.fromisoformat(due_to) if due_to else None
        except ValueError as exc:
            raise ChaoxingError("日期请用 YYYY-MM-DD") from exc
        if self.start and self.end and self.start > self.end:
            raise ChaoxingError("起始日期晚于结束日期")
        self.client = client
        self.owner = str(client.uid)
        self.items = {}
        self.warnings = set()
        self.step = 0
        self.touched = time.monotonic()
        self.lock = threading.Lock()
        self.courses = [c for c in work.list_courses(client) if c["active"]]
        self.jobs = self._scan()

    def _read(self, label, fn, *args, **kwargs):
        try:
            return fn(self.client, *args, **kwargs)
        except (SessionExpired, CaptchaRequired):
            raise
        except (ChaoxingError, ValueError):
            self.warnings.add(f"{label}读取失败，结果可能不全")
            return None

    def _add(self, course, wid, source, title, url="", state="待确认", **fields):
        if not wid:
            return
        key = (str(course["course_id"]), str(course["class_id"]), str(wid))
        item = self.items.setdefault(key, {"course_id": key[0], "class_id": key[1], "work_id": key[2],
                                           "course": course["name"], "title": "", "status": "待确认",
                                           "deadline": "", "url": "", "sources": []})
        if source not in item["sources"]:
            item["sources"].append(source)
        if title and (not item["title"] or source == "作业栏"):
            item["title"] = title
        url = urljoin(work.MOOC1, url) if url else ""
        if work.is_chaoxing_url(url) and (not item["url"] or source == "作业栏"):
            item["url"] = url
        if state != "待确认" and (item["status"] == "待确认" or source == "作业栏"):
            item["status"] = state
        item.update(fields)

    def _scan(self):
        if not self.courses:
            return
        by_ids = {(str(c["course_id"]), str(c["class_id"])): c for c in self.courses}
        folders = self._read("收件箱文件夹", notice.list_folders) or []
        yield
        for folder in dict.fromkeys(["", *(f["uuid"] for f in folders if f.get("uuid"))]):
            after, seen = "", set()
            for _ in range(20):
                page = self._read("收件箱通知", notice.notice_page, folder, after=after)
                if page:
                    rows, after = page
                    for msg in rows:
                        course = by_ids.get((str(msg.get("course_id")), str(msg.get("class_id"))))
                        if course and msg["type"] == "work":
                            self._add(course, msg.get("homework_id"), "收件箱", msg.get("title"), msg.get("url"))
                yield
                if not page or not after:
                    break
                if after in seen:
                    self.warnings.add("收件箱返回重复分页位置，已停止读取该文件夹")
                    break
                seen.add(after)
            else:
                self.warnings.add("部分收件箱文件夹已达到 20 页上限")
        for course in self.courses:
            args = (course["course_id"], course["class_id"], course["cpi"])
            name = course["name"]
            seen = set()
            for page in range(1, 11):
                rows = self._read(f"{name}作业栏第 {page} 页", work.list_homeworks, *args, page=page) or []
                new = {row["work_id"] for row in rows} - seen
                for row in rows:
                    self._add(course, row["work_id"], "作业栏", row["title"], row["detail_url"],
                              _status(row["status"]), deadline=row["deadline"], platform_status=row["status"])
                yield
                if not new:
                    break
                seen.update(new)
            else:
                self.warnings.add(f"{name}作业栏已达到 10 页上限")
            chapters = self._read(f"{name}章节列表", work.quiz_chapters, *args) or []
            yield
            for ch in chapters:
                quizzes = self._read(f"{name}《{ch['title']}》", work.chapter_quizzes, *args, ch)
                for quiz in quizzes or []:
                    passed = str(quiz.get("isPassed")).lower() in ("true", "1")
                    self._add(course, quiz["jobid"].removeprefix("work-"), "章节测验", quiz["name"] or ch["title"],
                              quiz["url"], "已完成" if passed else "待确认", knowledge_id=ch["knowledge_id"],
                              jobid=quiz["jobid"], cpi=str(course["cpi"]))
                yield

    def result(self, cursor):
        pending = []
        for item in self.items.values():
            if item["status"] == "已完成":
                continue
            due = _deadline(item["deadline"])
            if due and ((self.start and due.date() < self.start) or (self.end and due.date() > self.end)):
                continue
            pending.append({**item, "sources": list(item["sources"]), "due_date": due.date().isoformat() if due else None})
        pending.sort(key=lambda row: (_deadline(row["deadline"]) or datetime.max, row["course"], row["title"]))
        return {"items": pending, "total_courses": len(self.courses), "next": cursor,
                "complete": not cursor, "warnings": sorted(self.warnings)}


def list_todos(client, *, due_from="", due_to="", cursor=""):
    if not cursor:
        token, step = uuid4().hex, 0
        scan = TodoScan(client, due_from, due_to)
        with _SCAN_LOCK:
            now = time.monotonic()
            for key in list(_SCANS):
                if now - _SCANS[key].touched > _TTL:
                    _SCANS.pop(key)
            if len(_SCANS) >= 8:
                _SCANS.pop(min(_SCANS, key=lambda key: _SCANS[key].touched))
            _SCANS[token] = scan
    else:
        match = re.fullmatch(r"([a-f0-9]{32}):(\d{1,9})", cursor)
        if not match:
            raise ChaoxingError("待办续查编号无效")
        token, step = match[1], int(match[2])
        with _SCAN_LOCK:
            scan = _SCANS.get(token)
        if not scan or scan.client is not client or scan.owner != str(client.uid) or time.monotonic() - scan.touched > _TTL:
            raise ChaoxingError("待办续查已失效，请重新查询")
    with scan.lock:
        scan.touched = time.monotonic()
        if step > scan.step:
            raise ChaoxingError("待办续查位置无效")
        if scan.jobs is not None and step == scan.step:
            try:
                for _ in range(2):
                    next(scan.jobs)
            except StopIteration:
                scan.jobs = None
            except Exception:
                with _SCAN_LOCK:
                    _SCANS.pop(token, None)
                raise
            scan.step += 1
        return scan.result(f"{token}:{scan.step}" if scan.jobs is not None else None)


def clear_scans():
    with _SCAN_LOCK:
        _SCANS.clear()
