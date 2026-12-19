"""收件箱模式的离线回归。通知使用平台的附件格式，课程作业栏由模拟数据提供。"""

import json
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import Mock, patch

from mcp.shared.memory import create_connected_server_and_client_session

from superstar_checker import notice, server, todos, work
from superstar_checker.client import ChaoxingError


def assignment(course, clazz, wid, title):
    return {"idCode": title, "isread": 1, "attachment": json.dumps([{"att_web": {
        "examOrWork": "work", "courseId": course, "clazzId": clazz,
        "examOrWorkId": wid, "title": title,
    }}])}


def row(wid, status):
    return {"work_id": wid, "status": status, "title": f"作业{wid}", "detail_url": "", "deadline": ""}


class InboxTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = SimpleNamespace(uid="test", ensure_login=Mock())
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.addCleanup(todos.clear_scans)
        stack.enter_context(patch.object(server, "get_client", return_value=self.client))
        self.catalog = stack.enter_context(patch.object(work, "list_courses", return_value=[
            {"course_id": 1, "class_id": 10, "cpi": "p", "name": "甲", "active": False},
            {"course_id": 1, "class_id": 20, "cpi": "q", "name": "乙", "active": False},
            {"course_id": 2, "class_id": 30, "cpi": "r", "name": "丙", "active": True},
        ]))
        stack.enter_context(patch.object(notice, "list_folders", return_value=[{"uuid": "f", "name": "归档"}]))
        stack.enter_context(patch.object(notice, "_ensure_session"))
        self.pages = stack.enter_context(patch.object(notice, "_raw_notices"))
        self.works = stack.enter_context(patch.object(work, "list_homeworks"))
        stack.enter_context(patch.object(work, "quiz_chapters", side_effect=AssertionError("收件箱不扫章节")))

    async def scan(self):
        async with create_connected_server_and_client_session(server.mcp) as mcp:
            args = {"scope": "inbox"}
            for _ in range(40):
                reply = await mcp.call_tool("get_todos", args)
                self.assertFalse(reply.isError, reply.content)
                result = json.loads(reply.content[0].text)
                self.assertEqual(result["scope"], "inbox")
                if result["complete"]:
                    self.assertIsNone(result["next"])
                    return result
                args = {"cursor": result["next"]}
            self.fail("查询未结束")

    async def test_retired_classes_verify_only_notified_assignments(self):
        a, b, c = (assignment(1, 10, "a", "第一份"), assignment(1, 10, "b", "第二份"),
                   assignment(1, 20, "a", "另一班同编号"))
        unknown = assignment(1, 99, "a", "未知班级")
        incomplete = assignment(1, 10, None, "无作业编号")
        link = {"attachment": json.dumps([{"att_web": {"title": "普通链接", "url": "/news"}}])}
        self.pages.side_effect = lambda client, folder, keyword, after: {"notices": {
            "list": ([a, c, link] if not folder else [b, unknown, incomplete] if after else [a, incomplete]),
            "lastPage": not folder or bool(after), "lastGetId": "next",
        }}
        state = "未交"

        def homework(client, cid, clazz, cpi, *, page):
            return {(10, 1): [row("extra", "未交"), row("a", "未提交")],
                    (10, 2): [row("b", state)], (20, 1): [row("a", "未交")]}[clazz, page]

        self.works.side_effect = homework
        for state, count in [("未交", 3), ("待批阅", 2)]:
            result = await self.scan()
            pending = [i for i in result["items"] if i["status"] == "待完成"]
            keys = {(i["class_id"], i["work_id"]) for i in pending}
            self.assertEqual(keys, {("10", "a"), ("20", "a")} | ({("10", "b")} if count == 3 else set()))
            self.assertEqual(len(pending), count)
            self.assertCountEqual([i["title"] for i in result["items"] if i["status"] == "待确认"],
                                  ["无作业编号", "未知班级"])
            self.assertEqual(result["total_courses"], 2)
            self.assertEqual(result["warnings"], [])
            self.assertEqual(self.works.call_count, 3)
            self.works.reset_mock()

    async def test_missing_catalog_and_repeated_folder_cursor_keep_notices(self):
        self.catalog.side_effect = ChaoxingError("合成课程列表故障")
        self.pages.side_effect = lambda client, folder, keyword, after: {"notices": {
            "list": [assignment(1, 10, "a", "保留通知")] if folder else [],
            "lastGetId": "stuck" if folder else "", "lastPage": False,
        }}
        result = await self.scan()
        self.assertEqual([(i["title"], i["status"]) for i in result["items"]], [("保留通知", "待确认")])
        self.assertTrue(any("归档" in w and "重复" in w for w in result["warnings"]))
        self.assertTrue(any("课程列表" in w for w in result["warnings"]))
        self.assertEqual(self.pages.call_count, 3)
        self.works.assert_not_called()

    async def test_failed_folder_and_homework_page_report_sources(self):
        def notices(client, folder, keyword, after):
            if folder:
                raise ChaoxingError("合成文件夹故障")
            return {"notices": {"list": [assignment(1, 10, "a", "作业甲")], "lastPage": True}}

        self.pages.side_effect = notices
        self.works.side_effect = ChaoxingError("合成作业栏故障")
        result = await self.scan()
        self.assertEqual(result["items"][0]["status"], "待确认")
        self.assertTrue(any("归档" in w and "第 1 页" in w for w in result["warnings"]))
        self.assertTrue(any("甲作业栏第 1 页" in w for w in result["warnings"]))

    async def test_multiple_attachments_survive_missing_next_cursor(self):
        atts = [{"att_web": {"examOrWork": "exam", "title": "第一项考试"}}]
        for title in ("第二项作业", "第三项作业"):
            atts.extend(json.loads(assignment(1, 10, None, title)["attachment"]))
        msg = {"idCode": "bundle", "attachment": json.dumps(atts)}
        self.pages.side_effect = lambda client, folder, keyword, after: {"notices": {
            "list": [msg] if not folder else [], "lastPage": bool(folder),
        }}
        result = await self.scan()
        self.assertCountEqual([i["title"] for i in result["items"]], ["第二项作业", "第三项作业"])
        self.assertTrue(any("默认收件箱" in w and "分页位置" in w for w in result["warnings"]))
        self.assertTrue(all(i["status"] == "待确认" for i in result["items"]))
        self.assertEqual([i["title"] for i in notice.list_notices(self.client)], ["第一项考试"])

    async def test_paging_caps_name_folder_and_course(self):
        page_cap = 20
        pages = iter(range(1, page_cap + 1))
        self.pages.side_effect = lambda client, folder, keyword, after: {"notices": {
            "list": [assignment(1, 10, "target", "原通知")] if folder else [],
            "lastPage": not folder, "lastGetId": str(next(pages)) if folder else "",
        }}
        self.works.side_effect = lambda client, cid, clazz, cpi, *, page: [row(str(page), "未交")]
        with patch.object(notice, "MAX_NOTICE_PAGES", page_cap):
            result = await self.scan()
        self.assertEqual(result["items"][0]["status"], "待确认")
        self.assertTrue(any("归档" in w and f"{page_cap} 页" in w for w in result["warnings"]))
        self.assertTrue(any("甲作业栏" in w and "10 页" in w for w in result["warnings"]))
