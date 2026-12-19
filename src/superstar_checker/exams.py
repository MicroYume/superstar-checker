"""学生端考试列表和已交试卷的成绩摘要。只访问列表与查看结果两个固定地址。"""

import re

from bs4 import BeautifulSoup

from . import work
from .client import ChaoxingError

_LIST = work.MOOC1 + "/exam-ans/mooc2/exam/exam-list"
_RESULT = work.MOOC1 + "/exam-ans/exam/test/look"
_ACTION = re.compile(r"(?:^|\s)(goTest|viewExamAnswer)\s*\(([^()]*)\)")


class MissingExamList(ChaoxingError):
    """课程页没有提供学生考试列表入口。"""


def _value(page, name):
    node = page.find("input", id=name)
    return node.get("value", "").strip() if node else ""


def _check_ids(page, **expected):
    for field, value in expected.items():
        actual = _value(page, field)
        if actual and actual != str(value):
            raise ChaoxingError("考试页与请求的课程、班级或作答编号不一致")


def _text(node, selector):
    el = node.select_one(selector)
    return el.get_text(" ", strip=True) if el else ""


def _row(li):
    # goTest 的第二个参数是考试编号，第三个是用户关系编号。只读字符串，不执行页面脚本。
    eid = answer_id = end = ""
    for el in [li, *li.select("[onclick]")]:
        match = _ACTION.search(el.get("onclick", ""))
        if not match:
            continue
        args = [v.strip().strip("'\"") for v in match[2].split(",")]
        if match[1] == "viewExamAnswer" and len(args) == 2:
            if all(re.fullmatch(r"[0-9]+", arg) for arg in args):
                eid, answer_id = args
                break
        elif match[1] == "goTest" and len(args) >= 4 and re.fullmatch(r"[0-9]+", args[1]):
            eid = args[1]
            if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}(:[0-9]{2}(\.0+)?)?", args[3]):
                end = args[3][:16]
    return {"exam_id": eid, "answer_id": answer_id, "title": _text(li, ".overHidden2"),
            "status": _text(li, ".status"), "deadline": end or _text(li, ".time"),
            "can_view_result": bool(answer_id)}


def list_exams(client, course_id, class_id, cpi):
    course = work.course_page(client, course_id, class_id, cpi)
    if course.status_code != 200:
        raise ChaoxingError(f"课程页返回 HTTP {course.status_code}")
    page = BeautifulSoup(course.text, "html.parser")
    _check_ids(page, courseid=course_id, clazzid=class_id, cpi=cpi)
    enc, openc = _value(page, "examEnc"), _value(page, "openc")
    if not enc or not openc:
        raise MissingExamList("当前课程页未提供考试列表入口")
    response = client.request("GET", _LIST, params={
        "courseid": course_id, "clazzid": class_id, "cpi": cpi, "ut": "s",
        "t": _value(page, "t"), "enc": enc, "openc": openc,
    }, max_bytes=work._PAGE_LIMIT, headers={"Referer": "https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/stu"})
    if response.status_code != 200:
        raise ChaoxingError(f"考试列表返回 HTTP {response.status_code}")
    page = BeautifulSoup(response.text, "html.parser")
    _check_ids(page, courseId=course_id, classId=class_id, cpi=cpi)
    if not page.select_one(".bottomList"):
        raise ChaoxingError("未读到学生考试列表")
    rows = [_row(li) for li in page.select(".bottomList li")]
    for row in rows:
        if not row["exam_id"]:
            row["reason"] = "考试列表未提供可识别的考试编号"
    return rows


def exam_score(client, course_id, class_id, cpi, exam_id):
    rows = list_exams(client, course_id, class_id, cpi)
    matches = [r for r in rows if r["exam_id"] and r["exam_id"] == str(exam_id)]
    if len(matches) != 1 or not matches[0]["can_view_result"]:
        raise ChaoxingError("考试列表中未找到唯一可查看的成绩记录")
    row = matches[0]
    response = client.request("GET", _RESULT, params={
        "courseId": course_id, "classId": class_id, "cpi": cpi,
        "examId": row["exam_id"], "examAnswerId": row["answer_id"],
    }, headers={"Referer": _LIST}, max_bytes=work._PAGE_LIMIT)
    if response.status_code != 200:
        raise ChaoxingError(f"考试成绩页返回 HTTP {response.status_code}")
    page = BeautifulSoup(response.text, "html.parser")
    _check_ids(page, courseId=course_id, classId=class_id, cpi=cpi, examId=row["exam_id"],
               answerId=row["answer_id"], examAnswerId=row["answer_id"])
    score = re.fullmatch(r"本次成绩\s*[:：]?\s*(\d+(?:\.\d+)?)\s*分", _text(page, ".result_number"))
    return {**row, "score": score[1] if score else None,
            "score_note": "成绩页显示的本次成绩" if score else "成绩页未明确显示本次成绩"}
