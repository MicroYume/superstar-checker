"""按收件箱通知核对作业，或汇总在读课程的作业和章节测验。"""

import re
import threading
import time
from datetime import date
from urllib.parse import urljoin
from uuid import uuid4

from . import notice, todo_report, todo_time, work
from .client import CaptchaRequired, ChaoxingError, SessionExpired


def _status(text):
    if any(s in text for s in ("未交", "未提交", "未做", "待提交", "待重做", "已退回",
                                "未完成", "缺交", "未开始", "待完成", "已暂存", "待做")):
        return "待完成"
    if any(s in text for s in ("已交", "已提交", "已完成", "已批阅", "已批改", "待批阅", "待批改", "待审核")):
        return "已完成"
    return "待确认"


_SCANS = {}
_HISTORY = {}
_SCAN_LOCK = threading.Lock()
_TTL = 1800


class TodoScan:
    def __init__(self, client, due_from, due_to, scope, course_id="", class_id=""):
        if scope not in ("all", "inbox"):
            raise ChaoxingError("scope 请选择 all 或 inbox")
        self.scope = scope
        if bool(course_id) != bool(class_id):
            raise ChaoxingError("按课程查询时请同时提供 course_id 和 class_id")
        self.course_key = (str(course_id), str(class_id)) if course_id else None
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
        self.deadlines = {}
        self.finished_result = None
        self.warnings = set()
        self.step = 0
        self.touched = time.monotonic()
        self.lock = threading.Lock()
        self.total_courses = 0
        self.jobs = self._scan()

    def _read(self, label, fn, *args, **kwargs):
        try:
            return fn(self.client, *args, **kwargs)
        except (SessionExpired, CaptchaRequired):
            raise
        except (ChaoxingError, ValueError):
            self.warnings.add(f"{label}读取失败，结果可能不全")
            return None

    def _add(self, course, wid, source, title, url="", state="待确认", *, notice_id=None, **fields):
        key = (str(course["course_id"] or ""), str(course["class_id"] or ""), str(wid or ""))
        if self.scope == "inbox" and source == "收件箱" and not all(key):
            # 信息不全时只按同一通知合并，不能凭标题或残缺的作业编号猜测。
            key += (("通知", notice_id) if notice_id else ("单条", len(self.items)),)
        elif not wid:
            return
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
        if "deadline" in fields:
            self.deadlines[key] = todo_time.parse_deadline(fields["deadline"], todo_time.now())
        else:
            self.deadlines.setdefault(key, todo_time.Deadline("unknown"))

    def _scan_notices(self, by_ids):
        folders = self._read("收件箱文件夹", notice.list_folders) or []
        yield
        names = {"": "默认收件箱"}
        names.update({f["uuid"]: f.get("name") or "未命名文件夹" for f in folders if f.get("uuid")})
        for folder, name in names.items():
            after, seen = "", set()
            for page_num in range(1, 21):
                label = f"收件箱「{name}」第 {page_num} 页"
                page = self._read(label, notice.notice_page, folder, after=after, expand=self.scope == "inbox")
                if page:
                    rows, after, warning = page
                    if warning:
                        self.warnings.add(f"{label}：{warning}")
                    for msg in rows:
                        if msg["type"] != "work":
                            continue
                        cid, clazz = str(msg.get("course_id") or ""), str(msg.get("class_id") or "")
                        if self.course_key and (cid, clazz) != self.course_key:
                            continue
                        course = by_ids.get((cid, clazz))
                        if course is None:
                            if self.scope != "inbox":
                                continue
                            course = {"course_id": cid, "class_id": clazz, "name": "课程待确认"}
                        self._add(course, msg.get("homework_id"), "收件箱", msg.get("title"), msg.get("url"),
                                  notice_id=(msg["id"], msg.get("attachment_index")) if msg.get("id") else None)
                yield
                if not page or not after:
                    break
                if after in seen:
                    self.warnings.add(f"收件箱「{name}」第 {page_num} 页返回重复分页位置，后续通知未核对")
                    break
                seen.add(after)
            else:
                self.warnings.add(f"收件箱「{name}」已达到 20 页上限，后续通知未核对")

    def _scan_homeworks(self, course, wanted=None):
        args = (course["course_id"], course["class_id"], course["cpi"])
        seen = set()
        for page in range(1, 11):
            rows = self._read(f"{course['name']}作业栏第 {page} 页", work.list_homeworks, *args, page=page)
            new = set()
            for row in rows or []:
                wid = str(row["work_id"])
                new.add(wid)
                if wanted is None or wid in wanted:
                    self._add(course, wid, "作业栏", row["title"], row["detail_url"],
                              _status(row["status"]), deadline=row["deadline"], platform_status=row["status"])
            yield
            if wanted is not None and wanted.issubset(seen | new):
                return
            if not (new - seen):
                if rows and wanted is not None:
                    self.warnings.add(f"{course['name']}作业栏第 {page} 页重复，剩余通知未核对")
                return
            seen.update(new)
        self.warnings.add(f"{course['name']}作业栏已达到 10 页上限")

    def _scan(self):
        if self.scope == "inbox":
            yield from self._scan_notices({})
            if not self.items:
                return
            courses = self._read("课程列表", work.list_courses) or []
            by_ids = {(str(c["course_id"]), str(c["class_id"])): c for c in courses}
            targets = {}
            for item in self.items.values():
                key = (item["course_id"], item["class_id"])
                if all(key) and key in by_ids:
                    item["course"] = by_ids[key]["name"]
                    if item["work_id"]:
                        targets.setdefault(key, set()).add(item["work_id"])
            self.total_courses = len(targets)
            yield
            for key, wanted in targets.items():
                yield from self._scan_homeworks(by_ids[key], wanted)
            return

        courses = work.list_courses(self.client)
        if self.course_key:
            courses = [c for c in courses if (str(c["course_id"]), str(c["class_id"])) == self.course_key]
            if not courses:
                self.warnings.add("课程列表中未匹配到指定班级")
        else:
            courses = [c for c in courses if c["active"]]
        self.total_courses = len(courses)
        if not courses:
            return
        yield from self._scan_notices({(str(c["course_id"]), str(c["class_id"])): c for c in courses})
        for course in courses:
            yield from self._scan_homeworks(course)
            args = (course["course_id"], course["class_id"], course["cpi"])
            name = course["name"]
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
        if self.finished_result is not None:
            return self.finished_result
        checked = todo_time.now()
        rows = todo_report.prepare_rows(self.items, self.deadlines, checked, self.start, self.end)
        pending = []
        for row in rows:
            item = row["item"]
            if item["status"] == "已完成":
                continue
            due = row["deadline"].at
            pending.append({**item, "sources": list(item["sources"]), "due_date": due.date().isoformat() if due else None})
        result = {"items": pending, "scope": self.scope, "total_courses": self.total_courses, "next": cursor,
                  "complete": not cursor, "warnings": sorted(self.warnings)}
        if not cursor:
            history_key = (self.owner, self.scope, self.course_key, self.start, self.end)
            with _SCAN_LOCK:
                previous = _HISTORY.get(history_key) if self.owner else None
                result["report_markdown"] = todo_report.render(rows, checked, previous, result["warnings"])
                if self.owner and not self.warnings:
                    _HISTORY.pop(history_key, None)
                    _HISTORY[history_key] = todo_report.snapshot(rows)
                    if len(_HISTORY) > 32:
                        del _HISTORY[next(iter(_HISTORY))]
            self.finished_result = result
        return result


def list_todos(client, *, due_from="", due_to="", cursor="", scope="all", course_id="", class_id=""):
    if not cursor:
        token, step = uuid4().hex, 0
        scan = TodoScan(client, due_from, due_to, scope, course_id, class_id)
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
        _HISTORY.clear()
