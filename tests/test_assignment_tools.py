"""用同一个模拟学习通服务跑通草稿、待办分页和错题本的 MCP 入口。"""

import json
import unittest
from collections import Counter
from contextlib import ExitStack
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs
from unittest.mock import patch

import httpx
from mcp.shared.memory import create_connected_server_and_client_session
from PIL import Image

from superstar_checker import mistakes, server, work
from superstar_checker.client import ChaoxingClient


class AssignmentToolsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.folder = Path(stack.enter_context(TemporaryDirectory()))
        stack.enter_context(patch.object(mistakes, "EXPORT_DIR", self.folder))
        with patch("superstar_checker.session_store.load", return_value=None):
            self.client = ChaoxingClient(min_interval=0)
        self.client._client.close()
        self.client._client = stack.enter_context(httpx.Client(transport=httpx.MockTransport(self.route)))
        stack.enter_context(patch.object(self.client, "ensure_login"))
        stack.enter_context(patch.object(server, "get_client", return_value=self.client))
        self.addCleanup(work.clear_caches)
        self.calls = Counter()
        self.posts = []

    def route(self, request):
        path, params = request.url.path, request.url.params
        self.calls[path] += 1
        if path == "/mycourse/backclazzdata":
            return httpx.Response(200, json={"result": 1, "channelList": [
                {"content": {"id": i, "cpi": "p", "course": {"data": [{"name": f"课程{i}", "id": i}]}}}
                for i in (1, 2)]})
        if path == "/pc/notice/myNotice":
            return httpx.Response(200, headers={"set-cookie": "test=1; Path=/"})
        if path == "/pc/notice/getNoticeFolders":
            return httpx.Response(200, json={"status": True, "msg": [{"folderName": "合成", "uuid": "f"}]})
        if path == "/pc/notice/getNoticeList":
            folder = parse_qs(request.content.decode()).get("folderUUID", [""])[0]
            rows = [{"isread": 1, "attachment": json.dumps([{"att_web": {
                "examOrWorkId": wid, "courseId": 1, "clazzId": 1, "title": "通知" + wid}}])}
                for wid in ("a", "b", "z")] if folder else []
            return httpx.Response(200, json={"status": True, "notices": {"list": rows, "lastPage": True}})
        if path == "/visit/stucoursemiddle":
            return httpx.Response(200, text='<input id="workEnc" value="sample">')
        if path == "/mooc2/work/list":
            rows = [("a", "已提交"), ("b", "未交"), ("c", "未提交")] if params["courseId"] == "1" else []
            html = "".join(f'<li data="/view?workId={w}"><b class="overHidden2">作业{w}</b>'
                           f'<p class="status">{s}</p><p class="time">截止 2026-12-{day:02d}</p></li>'
                           for day, (w, s) in enumerate(rows, 5))
            return httpx.Response(200, text=html if params["pageNum"] == "1" else "")
        if path.endswith("/studentcourse"):
            return httpx.Response(200, text='<div class="chapter_unit"><li><div id="cur7"></div>'
                                  '<a>章节甲</a><input class="knowledgeJobCount" value="1"></li></div>')
        if path.endswith("/cards"):
            data = {"attachments": [{"jobid": "work-b", "isPassed": False, "property": {"name": "练习"}}]}
            return httpx.Response(200, text=f"mArg = {json.dumps(data)};" if params["num"] == "0" else "")
        if path.endswith("record-list"):
            return httpx.Response(200, text='<span class="viewScore">4分</span>')
        if path.endswith("record-detail"):
            blocks = []
            for mark in ["cuo", "dui", "bandui", "unknown"]:
                blocks.append(f'<div class="questionLi"><div class="mark_name"><p class="qtContent">'
                              f'中文题干{mark}<span data-latex="x^2"></span><img src="/figure.png"></p></div>'
                              '<ul class="mark_letter"><li>甲</li><li>乙</li></ul>'
                              f'<div class="mark_answer"><i class="marking_{mark}"></i>'
                              '<span class="stuAnswerContent">甲</span><span class="rightAnswerContent">乙</span>'
                              '</div></div>')
            return httpx.Response(200, text="<title>电路</title>" + "".join(blocks))
        if path == "/figure.png":
            image = BytesIO()
            Image.new("RGB", (8, 8), "red").save(image, "PNG")
            return httpx.Response(200, content=image.getvalue())
        if path == "/work/view":
            answer = "&lt;p&gt;甲&lt;/p&gt;" if self.posts else ""
            return httpx.Response(200, text=f'<form action="/work/addStudentWorkNew"><div class="singleQuesId"'
                                  f' data="q"><div class="TiMu" data="4,0">合成题</div>'
                                  f'<textarea name="blank1" id="answerEditorq1">{answer}</textarea>'
                                  '<textarea name="blank2" id="answerEditorq2"></textarea></div></form>')
        if path == "/work/addStudentWorkNew" and request.method == "POST":
            self.posts.append(parse_qs(request.content.decode()))
            return httpx.Response(200, json={"status": True})
        raise AssertionError(f"Unexpected route {path}")

    async def tool(self, mcp, name, arguments):
        reply = await mcp.call_tool(name, arguments)
        self.assertFalse(reply.isError, reply.content)
        return json.loads(reply.content[0].text)

    async def test_todos_resume_deduplicate_date_and_account(self):
        async with create_connected_server_and_client_session(server.mcp) as mcp:
            first = await self.tool(mcp, "get_todos", {"due_to": "2026-12-06"})
            cursor = first["next"]
            result = await self.tool(mcp, "get_todos", {"cursor": cursor})
            calls = self.calls.copy()
            again = await self.tool(mcp, "get_todos", {"cursor": cursor})
            self.assertEqual(again, result)
            self.assertEqual(self.calls, calls)
            while result["next"]:
                result = await self.tool(mcp, "get_todos", {"cursor": result["next"]})
            self.assertTrue(result["complete"])
            self.assertIn("截止时间（日期 / 剩余）", result["report_markdown"])
            self.assertIn("已提交", result["report_markdown"])
            self.assertEqual(result["warnings"], [])
            items = {(r["course_id"], r["work_id"]): r for r in result["items"]}
            self.assertEqual(set(items), {("1", "b"), ("1", "z"), ("2", "b")})
            self.assertEqual(items["1", "b"]["sources"], ["收件箱", "作业栏", "章节测验"])
            self.assertEqual(items["1", "b"]["status"], "待完成")
            self.assertEqual(items["1", "z"]["status"], "待确认")
            self.assertEqual(self.calls["/pc/notice/getNoticeList"], 2)
            self.client._uid = "another-fixture"
            denied = await self.tool(mcp, "get_todos", {"cursor": cursor})
            self.assertIn("error", denied)

    async def test_markdown_with_relative_images_and_only_explicit_wrong(self):
        async with create_connected_server_and_client_session(server.mcp) as mcp:
            result = await self.tool(mcp, "export_mistakes", {
                "course_id": "1", "class_id": "1", "cpi": "p", "work_id": "a", "work_answer_id": "attempt"
            })
        self.assertEqual(result["counts"], {"wrong": 1, "partial": 1, "correct": 1, "unknown": 1})
        file = Path(result["markdown_path"])
        note = file.read_text(encoding="utf-8")
        self.assertIn("中文题干cuo", note)
        self.assertNotIn("中文题干dui", note)
        self.assertIn("x^2", note)
        self.assertIn("**我的答案**　甲", note)
        self.assertIn("**参考答案**　乙", note)
        self.assertIn("](images/figure-1.png)", note)
        with Image.open(file.parent / "images/figure-1.png") as img:
            self.assertEqual(img.size, (8, 8))
        self.assertNotIn("https://", note)

    async def test_mcp_partial_draft(self):
        async with create_connected_server_and_client_session(server.mcp) as mcp:
            await mcp.call_tool("get_homework", {"work_id": "a", "detail_url": "https://mooc1.chaoxing.com/work/view"})
            result = await self.tool(mcp, "save_homework", {"work_id": "a", "answers": {"q": "甲|乙"}})
        self.assertTrue(result["platform_accepted"])
        self.assertFalse(result["status"])
        self.assertEqual(result["verification"]["items"][1], {"question": 1, "blank": 2, "id": "q", "status": "empty"})
        self.assertEqual([p["pyFlag"] for p in self.posts], [["1"]])
        self.assertEqual(self.posts[0]["blank2"], ["<p>乙</p>"])
