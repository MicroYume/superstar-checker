"""按收件箱通知核对作业与考试，或按班级汇总作业和章节测验。"""

import re
import threading
import time
from datetime import date
from urllib.parse import urljoin
from uuid import uuid4

from . import exams, notice, todo_report, todo_time, work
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
    def __init__(self, client, due_from, due_to, scope, course_id="", class_id="", compact=True):
        if scope not in ("all", "inbox", "full"):
            raise ChaoxingError("scope 请选择 all、inbox 或 full")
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
        self.unclassified = {}
        self.finished_result = None
        self.warnings = set()
        self.step = 0
        self.touched = time.monotonic()
        self.lock = threading.Lock()
        self.compact = compact
        self.phase = "notices"
        self.pages_read = 0
        self.checked_courses = 0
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
        if source == "收件箱" and not all(key):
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
        if item["status"] != "待确认":
            item.pop("reason", None)
        elif source == "作业栏" and not fields.get("platform_status"):
            item["reason"] = "作业栏未明确显示提交状态"
        elif source == "章节测验" and "作业栏" not in item["sources"]:
            item["reason"] = "章节任务点未确认通过，无法判断是否提交"

    def _exam_notice(self, course, msg, notice_id):
        cid, clazz = (str(course[f] or "") for f in ("course_id", "class_id"))
        eid = str(msg.get("exam_id") or msg.get("homework_id") or "")
        key = (cid, clazz, ("exam", eid))
        if not all((cid, clazz, eid)):
            key += (("通知", notice_id) if notice_id else ("单条", len(self.items)),)
        self.items.setdefault(key, {"course_id": cid, "class_id": clazz, "exam_id": eid,
                                    "course": course["name"], "title": msg.get("title") or "",
                                    "status": "待确认", "deadline": "", "sources": ["收件箱"]})
        self.deadlines.setdefault(key, todo_time.Deadline("unknown"))

    def _scan_exams(self, course, targets):
        self.phase = "exams"
        try:
            rows = exams.list_exams(self.client, course["course_id"], course["class_id"], course["cpi"])
        except (SessionExpired, CaptchaRequired):
            raise
        except (ChaoxingError, ValueError) as exc:
            failure = str(exc) if isinstance(exc, exams.MissingExamList) else "考试栏读取失败"
            self.warnings.add(f"《{course['name']}》{failure}，结果可能不全")
            for key in targets:
                self.items[key]["reason"] = failure
            yield
            return
        for key in targets:
            item = self.items[key]
            matches = [r for r in rows if r["exam_id"] == item["exam_id"]]
            if not matches:
                item["reason"] = ("考试栏部分记录缺少编号，无法匹配" if any(not r["exam_id"] for r in rows)
                                  else "考试栏未找到对应编号")
            elif len(matches) > 1:
                item["reason"] = "考试栏有多条同编号记录"
            else:
                row = matches[0]
                raw = row["status"]
                state = _status(raw)
                if raw in ("已交卷", "已考完"):
                    state = "已完成"
                elif raw in ("待考", "未考", "考试中", "进行中", "未交卷"):
                    state = "待完成"
                elif raw in ("已结束", "已截止", "已过期", "已关闭", "缺考"):
                    state = "已关闭"
                item.update(title=row["title"] or item["title"], status=state, platform_status=raw,
                            deadline=row["deadline"], can_view_result=row["can_view_result"])
                item["sources"].append("考试栏")
                self.deadlines[key] = todo_time.parse_deadline(row["deadline"], todo_time.now())
                if state == "待确认":
                    item["reason"] = "考试栏未明确显示交卷状态"
        yield

    def _scan_notices(self):
        folders = self._read("收件箱文件夹", notice.list_folders) or []
        yield
        names = {"": "默认收件箱"}
        names.update({f["uuid"]: f.get("name") or "未命名文件夹" for f in folders if f.get("uuid")})
        for folder, name in names.items():
            after, seen = "", set()
            for page_num in range(1, notice.MAX_NOTICE_PAGES + 1):
                label = f"收件箱「{name}」第 {page_num} 页"
                page = self._read(label, notice.notice_page, folder, after=after, expand=True)
                if page:
                    self.pages_read += 1
                    rows, after, warning = page
                    if warning:
                        self.warnings.add(f"{label}：{warning}")
                    for msg in rows:
                        notice_id = (msg["id"], msg.get("attachment_index")) if msg.get("id") else None
                        if msg["type"] == "unknown" and not self.course_key:
                            self.unclassified[notice_id or len(self.unclassified)] = {
                                "title": msg.get("title") or "未命名通知", "reason": msg["reason"]}
                        if msg["type"] not in ("work", "exam"):
                            continue
                        cid, clazz = str(msg.get("course_id") or ""), str(msg.get("class_id") or "")
                        if self.course_key and (cid, clazz) != self.course_key:
                            continue
                        course = {"course_id": cid, "class_id": clazz, "name": "课程待确认"}
                        if msg["type"] == "exam":
                            self._exam_notice(course, msg, notice_id)
                        else:
                            self._add(course, msg.get("homework_id"), "收件箱", msg.get("title"), msg.get("url"),
                                      notice_id=notice_id)
                yield
                if not page or not after:
                    break
                if after in seen:
                    self.warnings.add(f"收件箱「{name}」第 {page_num} 页返回重复分页位置，后续通知未核对")
                    break
                seen.add(after)
            else:
                self.warnings.add(f"收件箱「{name}」已达到 {notice.MAX_NOTICE_PAGES} 页上限，后续通知未核对")

    def _scan_homeworks(self, course, wanted=None):
        self.phase = "homeworks"
        args = (course["course_id"], course["class_id"], course["cpi"])
        seen, titles = set(), {}
        reason = "作业栏未找到该编号"
        for page in range(1, 11):
            rows = self._read(f"{course['name']}作业栏第 {page} 页", work.list_homeworks, *args, page=page)
            new = set()
            for row in rows or []:
                wid = str(row["work_id"])
                new.add(wid)
                title = (row["title"] or "").strip()
                if title and wid:
                    titles.setdefault(title, {})[wid] = row["status"]
                if wanted is None or wid in wanted:
                    self._add(course, wid, "作业栏", row["title"], row["detail_url"],
                              _status(row["status"]), deadline=row["deadline"], platform_status=row["status"])
            yield
            if wanted is not None and wanted.issubset(seen | new):
                return
            if not (new - seen):
                if rows is None:
                    reason = "作业栏读取失败"
                elif rows:
                    reason = "作业栏分页重复，未能核对该编号"
                    if wanted is not None:
                        self.warnings.add(f"{course['name']}作业栏第 {page} 页重复，剩余通知未核对")
                break
            seen.update(new)
        else:
            reason = "已达到作业栏 10 页上限，未能核对该编号"
            self.warnings.add(f"{course['name']}作业栏已达到 10 页上限")

        pair = tuple(map(str, args[:2]))
        for key, item in self.items.items():
            if key[:2] != pair or not item.get("work_id") or "作业栏" in item["sources"]:
                continue
            item["reason"] = reason
            # 只提示同班级同名的其他记录，不能继承它的状态、编号或截止时间。
            same = titles.get(item["title"].strip(), {})
            if len(same) == 1:
                status = next(iter(same.values())) or "状态未知"
                item["reason"] += f"，另有同名作业（编号不同，{status}）"
            elif same:
                item["reason"] += f"，另有 {len(same)} 份不同编号的同名作业"

    def _targets(self, courses):
        by_ids = {(str(c["course_id"]), str(c["class_id"])): c for c in courses or []}
        targets = {}
        for key, item in self.items.items():
            pair = key[:2]
            exam = "exam_id" in item
            task_id = item.get("exam_id" if exam else "work_id")
            if pair in by_ids:
                item["course"] = by_ids[pair]["name"]
            if not all(pair):
                item["reason"] = "通知缺少课程或班级编号"
            elif not task_id:
                item["reason"] = "通知缺少考试编号" if exam else "通知缺少作业编号"
            elif courses is None:
                item["reason"] = "课程列表读取失败"
            elif pair not in by_ids:
                item["reason"] = "当前课程列表未匹配到该课程和班级"
            else:
                works, papers = targets.setdefault(pair, (set(), []))
                if exam:
                    papers.append(key)
                else:
                    works.add(task_id)
        return by_ids, targets

    def _scan(self):
        yield from self._scan_notices()
        if self.scope == "inbox" and not self.items:
            return
        courses = self._read("课程列表", work.list_courses)
        if self.course_key and courses is not None:
            courses = [c for c in courses if (str(c["course_id"]), str(c["class_id"])) == self.course_key]
            if not courses:
                self.warnings.add("课程列表中未匹配到指定班级")
        by_ids, targets = self._targets(courses)
        # 在读或显式指定的班级查整门课，其余班级按通知精确核验。
        whole = {pair for pair, c in by_ids.items() if self.scope != "inbox" and
                 (self.course_key or self.scope == "full" or c.get("active"))}
        self.total_courses = len(whole | targets.keys())
        self.phase = "courses"
        yield
        for pair, course in by_ids.items():
            wanted, papers = targets.get(pair, (set(), []))
            if pair in whole or wanted:
                yield from self._scan_homeworks(course, None if pair in whole else wanted)
            if papers:
                yield from self._scan_exams(course, papers)
            if pair not in whole:
                if wanted or papers:
                    self.checked_courses += 1
                continue
            self.phase = "quizzes"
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
            self.checked_courses += 1

    def result(self, cursor):
        if self.finished_result is not None:
            return self.finished_result
        progress = {"notice_pages": self.pages_read, "tasks_found": len(self.items),
                    "courses_checked": self.checked_courses,
                    "courses_total": None if cursor and self.phase == "notices" else self.total_courses}
        result = {"scope": self.scope, "total_courses": self.total_courses, "next": cursor,
                  "complete": not cursor, "phase": self.phase if cursor else "done", "progress": progress}
        if cursor:
            phase = {"notices": "读取各文件夹通知", "courses": "匹配课程班级", "homeworks": "核对作业栏",
                     "exams": "核对考试栏", "quizzes": "核对章节测验"}[self.phase]
            result["message"] = f"正在{phase}，核验尚未完成。请用 get_todos(cursor=next) 续查，最后一批提供完整报表。"
            if self.compact:
                return result
        checked = todo_time.now()
        rows = todo_report.prepare_rows(self.items, self.deadlines, checked, self.start, self.end)
        pending, exam_items = [], []
        for row in rows:
            item = row["item"]
            if "exam_id" not in item and todo_report.summary_state(row) in ("已完成", "已关闭", "无需操作"):
                continue
            due = row["deadline"].at
            target = exam_items if "exam_id" in item else pending
            target.append({**item, "sources": list(item["sources"]), "due_date": due.date().isoformat() if due else None,
                           "report_group": row["group"], "report_status": row["state"]})
            if self.compact:
                target[-1].pop("url", None)
        result.update(items=pending, exams=exam_items, unclassified=list(self.unclassified.values()),
                      warnings=sorted(self.warnings))
        if not cursor:
            history_key = (self.owner, self.scope, self.course_key, self.start, self.end)
            with _SCAN_LOCK:
                previous = _HISTORY.get(history_key) if self.owner else None
                result["report_markdown"] = todo_report.render(rows, checked, previous, result["warnings"], result["unclassified"])
                if self.owner and not self.warnings:
                    _HISTORY.pop(history_key, None)
                    _HISTORY[history_key] = todo_report.snapshot(rows)
                    if len(_HISTORY) > 32:
                        del _HISTORY[next(iter(_HISTORY))]
            self.finished_result = result
        return result


def list_todos(client, *, due_from="", due_to="", cursor="", scope="all", course_id="", class_id="", compact=True):
    if not cursor:
        token, step = uuid4().hex, 0
        scan = TodoScan(client, due_from, due_to, scope, course_id, class_id, compact)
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
                # 通知页只需一次请求，响应快时连读几页。章节和作业每步可能需要多次请求。
                for index in range(6):
                    next(scan.jobs)
                    if time.monotonic() - scan.touched >= 4 or (index >= 1 and scan.phase != "notices"):
                        break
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
