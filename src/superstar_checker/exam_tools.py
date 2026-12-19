"""注册学生端只读考试查询工具。"""

from typing import Any

from . import exams


def register(mcp, get_client, guard, list_tool):
    @list_tool
    @guard
    def get_exams(course_id: str, class_id: str, cpi: str) -> Any:
        """只读课程考试列表，返回考试编号、标题、平台状态和截止时间。can_view_result 表示有查看结果入口。"""
        client = get_client()
        client.ensure_login()
        return exams.list_exams(client, course_id, class_id, cpi)

    @mcp.tool()
    @guard
    def get_exam_score(course_id: str, class_id: str, cpi: str, exam_id: str) -> dict:
        """只读查看考试结果页的本次成绩。exam_id 来自 get_exams，分数未公布时返回空值和原因。"""
        client = get_client()
        client.ensure_login()
        return exams.exam_score(client, course_id, class_id, cpi, exam_id)
