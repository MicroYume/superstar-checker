import io
import json
import unittest
from contextlib import ExitStack, redirect_stdout
from html import escape
from urllib.parse import parse_qs
from unittest.mock import patch

import httpx
from mcp.shared.memory import create_connected_server_and_client_session
from PIL import Image

from superstar_checker import cli, server, work
from superstar_checker.client import ChaoxingClient


URL = "https://mooc1.chaoxing.com/work/view?workId=private-work&enc=private-token"
ANSWERS = {"private-q": ["|x|", "private-answer"], "legacy": ["a|b", "<5"]}


class HomeworkReportTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch("superstar_checker.session_store.load", return_value=None))
        self.client = ChaoxingClient(min_interval=0)
        self.client._client.close()
        self.client._client = stack.enter_context(httpx.Client(transport=httpx.MockTransport(self.route)))
        stack.enter_context(patch.object(self.client, "ensure_login"))
        stack.enter_context(patch.object(server, "get_client", return_value=self.client))
        stack.enter_context(patch.object(work, "_WORK_CACHE", {}))
        stack.enter_context(patch.object(work, "_LIST_CACHE", {}))
        self.requests, self.posts = [], []
        self.record = "private-record"
        image = io.BytesIO()
        Image.new("RGB", (1, 1)).save(image, "PNG")
        self.image = image.getvalue()

    def route(self, req):
        self.requests.append((req.method, req.url.path))
        if req.url.path == "/work/save" and req.method == "POST":
            self.posts.append(parse_qs(req.content.decode()))
            return httpx.Response(200, json={"status": True, "message": "private-platform"})
        if req.url.path == "/work/view" and req.method == "GET":
            data = self.posts[-1] if self.posts else {}
            first, old = (escape(data.get(k, [""])[0]) for k in ("field-one", "answerlegacy"))
            return httpx.Response(200, text=f"""
                <form action="/work/save"><input type="hidden" name="workAnswerId" value="{self.record}">
                <div class="singleQuesId" data="private-q"><div class="TiMu" data="2,0"></div>
                <div class="Zy_TItle">private-stem<img src="/figure" alt="private-alt">
                <img src="/missing?token=private-token"><img alt="private-caption"></div>
                <textarea id="answerEditorprivate-q1" name="field-one">{first}</textarea>
                <textarea id="answerEditorprivate-q2" name="field-two"></textarea></div>
                <div class="singleQuesId" data="legacy"><div class="TiMu" data="4,0">合成</div>
                <input type="hidden" name="tiankongsizelegacy" value="2">
                <textarea name="answerlegacy">{old}</textarea></div></form>""")
        if req.url.path == "/figure":
            return httpx.Response(200, content=self.image, headers={"content-type": "image/png"})
        if req.url.path == "/missing":
            return httpx.Response(404)
        raise AssertionError("unexpected endpoint")

    async def test_public_mcp_list_partial_save_and_shareable_report(self):
        async with create_connected_server_and_client_session(server.mcp) as mcp:
            source = {"work_id": "private-work", "detail_url": URL}
            await mcp.call_tool("get_homework", source)
            saved = await mcp.call_tool("save_homework", {"work_id": "private-work", "answers": ANSWERS})
            result = json.loads(saved.content[0].text)
            self.assertTrue(result["platform_accepted"])
            self.assertEqual(result["verification"]["counts"], {
                "matched": 3, "empty": 1, "different": 0, "unverifiable": 0})
            self.assertEqual(self.posts[0]["field-one"], ["<p>|x|</p>"])
            self.assertEqual(self.posts[0]["answerlegacy"], ["<p>a|b</p><p>&lt;5</p>"])
            self.assertEqual(self.posts[0]["pyFlag"], ["1"])
            await mcp.call_tool("get_homework", source)
            start = len(self.requests)
            reply = await mcp.call_tool("diagnose_homework", {"work_id": "private-work"})
            self.assertFalse(reply.isError)
            payload = json.loads(reply.content[0].text)
            self.assertEqual(set(payload), {"report"})
            report = payload["report"]
            for phrase in ("2 个独立填空编辑器", "第 1 空已有内容", "2 个答案", "第 2 空为空",
                           "图 1 可读取", "图 2 无法读取", "图 3 缺少图片地址"):
                self.assertIn(phrase, report)
            self.assertNotIn("private-", str(reply))
            self.assertNotIn("|x|", str(reply))
            self.assertEqual(self.requests[start:], [("GET", p) for p in ("/work/view", "/figure", "/missing")])
            legacy = await mcp.call_tool("diagnose_homework", {"detail_url": URL, "question_number": 2})
            legacy_report = json.loads(legacy.content[0].text)["report"]
            self.assertIn("第 2 空已有内容", legacy_report)
            self.assertIn("第 2 空一致", legacy_report)
            self.record = "private-new-record"
            changed = await mcp.call_tool("diagnose_homework", {"work_id": "private-work"})
            self.assertIn("没有这道题的暂存记录", json.loads(changed.content[0].text)["report"])
            different = await mcp.call_tool("save_homework", {"work_id": "private-work", "answers": ANSWERS})
            check = json.loads(different.content[0].text)["verification"]
            self.assertEqual(check["status"], "unverifiable")
            self.assertEqual(check["counts"]["unverifiable"], 4)

    async def test_wrong_number_and_empty_blank_rejected_before_post(self):
        async with create_connected_server_and_client_session(server.mcp) as mcp:
            await mcp.call_tool("get_homework", {"work_id": "private-work", "detail_url": URL})
            start = len(self.requests)
            for key, answer, message in (("private-q", ["甲"], "第 1 题有 2 个空"),
                                         ("legacy", ["甲"], "第 2 题有 2 个空"),
                                         ("private-q", ["甲", "  "], "第 2 空为空")):
                reply = await mcp.call_tool("save_homework", {
                    "work_id": "private-work", "answers": {**ANSWERS, key: answer}})
                self.assertIn(message, json.loads(reply.content[0].text)["error"])
            self.assertEqual(len(self.requests), start)

    def test_cli_checks_current_page_without_save_history(self):
        with patch("superstar_checker.client.ChaoxingClient", return_value=self.client), \
                patch("sys.argv", ["superstar-checker", "diagnose-homework", URL, "--question", "1"]), \
                redirect_stdout(io.StringIO()) as out:
            cli.main()
        self.assertIn("第 1 空为空", out.getvalue())
        self.assertIn("没有这道题的暂存记录", out.getvalue())
        self.assertNotIn("private-", out.getvalue())
        self.assertFalse(self.posts)

    def test_init_failure_does_not_print_exception_or_local_path(self):
        with patch("superstar_checker.client.ChaoxingClient", side_effect=ValueError("private-path")), \
                patch("sys.argv", ["superstar-checker", "diagnose-homework", URL]), \
                redirect_stdout(io.StringIO()) as out:
            cli.main()
        self.assertIn("未能完成", out.getvalue())
        self.assertNotIn("private-", out.getvalue())


if __name__ == "__main__":
    unittest.main()
