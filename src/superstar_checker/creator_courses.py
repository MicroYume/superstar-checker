"""只读解析「我教的课」。教师频道的班级在 clazz，学生频道则使用 course.data。"""

from .client import ChaoxingClient, ChaoxingError
from .work import read_course_response


def _clean(value) -> str:
    # 不把布尔值、嵌套对象等异常数据转成编号或带出到工具结果中。
    return str(value).strip() if type(value) in (str, int) else ""


def _add_classes(course: dict, rows, seen: set[str]) -> bool:
    """在同一课程内合并班级；只有明确的 0 人才显示为空班。"""
    if not isinstance(rows, list):
        return False
    complete = True
    for row in rows:
        class_id = _clean(row.get("clazzId")) if isinstance(row, dict) else ""
        if not class_id:
            complete = False
            continue
        if class_id in seen:
            continue
        seen.add(class_id)
        count = _clean(row.get("clazzStudentCount"))
        course["classes"].append({
            "class_id": class_id, "name": _clean(row.get("clazzName")),
            "student_count": int(count) if count.isdecimal() and len(count) <= 10 else None,
        })
    return complete


def parse_created_courses(body: dict) -> dict:
    """只提取教师课程和班级；若还有下一页或记录损坏，保留可用结果并标记不完整。"""
    if not isinstance(body, dict):
        raise ChaoxingError("课程响应不是 dict，无法解析教师频道")
    if body.get("result") != 1:
        raise ChaoxingError("课程列表接口未返回成功状态")
    channels = body.get("channelList")
    if not isinstance(channels, list):
        raise ChaoxingError("课程响应缺少 channelList，无法解析教师频道")

    more = body.get("hasMore")
    complete = more is False or _clean(more).lower() in ("false", "0")
    courses: dict[str, dict] = {}
    seen_classes: dict[str, set[str]] = {}
    student_classes: set[tuple[str, str]] = set()
    for channel in channels:
        content = channel.get("content") if isinstance(channel, dict) else None
        if not isinstance(content, dict):
            complete = False
            continue
        if _clean(content.get("roletype")) == "3" and _clean(content.get("isretire", 0)) == "0":
            info = content.get("course")
            rows = info.get("data") if isinstance(info, dict) else None
            if isinstance(rows, list):
                for row in rows:
                    if isinstance(row, dict):
                        student_classes.add((_clean(row.get("id")), _clean(content.get("id"))))
        if content.get("dtype") != "Course" or _clean(content.get("roletype")) != "1":
            continue
        course_id = _clean(content.get("id"))
        if not course_id:
            complete = False
            continue
        course = courses.setdefault(course_id, {
            "course_id": course_id, "name": _clean(content.get("name")), "classes": [],
        })
        if not _add_classes(course, content.get("clazz"), seen_classes.setdefault(course_id, set())):
            complete = False
    # 按课程和班级编号同时匹配；教师预览或同名班级都不能替代学生记录。
    for course_id, course in courses.items():
        for group in course["classes"]:
            found = (course_id, group["class_id"]) in student_classes
            group["listed_as_student"] = found if found or complete else None
    return {"courses": list(courses.values()), "count": len(courses), "complete": complete}


def list_created_courses(client: ChaoxingClient) -> dict:
    return parse_created_courses(read_course_response(client))
