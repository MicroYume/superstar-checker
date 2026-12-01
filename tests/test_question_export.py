import base64
import json
import unittest
from contextlib import ExitStack
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import ElicitResult
from PIL import Image
from pypdf import PdfReader

from superstar_checker import question_pdf, server, study, work
from superstar_checker.client import ChaoxingClient


PAGE_URL = "https://mooc1.chaoxing.com/mooc2/work/view?workId=fixture"
PICTURE = "https://p.ananas.chaoxing.com/figure.png"
PAGE = """
<html lang="zh"><title>电路练习</title>
<form action="/addStudentWorkNewWeb">
  <input type="hidden" name="token" value="must-not-leave-server">
  <div class="singleQuesId" data="q1">
    <div class="TiMu" data="4,0"></div>
    <div class="Zy_TItle">按下图计算 <img src="/placeholder.png" data-src="/figure.png"
      alt="电路图"> 后计算 <math><mfrac><mi>V</mi><mi>R</mi></mfrac></math>。</div>
    <textarea id="answerEditorq11"></textarea><textarea id="answerEditorq12"></textarea>
  </div>
  <div class="singleQuesId" data="q2">
    <div class="TiMu" data="0,0"></div>
    <div class="Zy_TItle">选择正确图形</div>
    <ul><li>A. <img src="/figure.png"></li><li>B. 矩形</li></ul>
  </div>
  <div class="singleQuesId" data="q3">
    <div class="TiMu" data="2,0"></div>
    <div class="Zy_TItle">合成校验 <span data-latex="x^2"></span></div>
    <ul class="Zy_ulTk"><li>填写答案</li></ul>
  </div>
</form></html>
"""


class QuestionExportTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.calls = []
        self.export_dir = Path(stack.enter_context(TemporaryDirectory()))
        stack.enter_context(patch.object(question_pdf, "EXPORT_DIR", self.export_dir))
        stack.enter_context(patch.object(work, "_WORK_CACHE", {}))
        with patch("superstar_checker.session_store.load", return_value=None):
            client = ChaoxingClient(min_interval=0)
        client._client.close()
        client._client = stack.enter_context(httpx.Client(transport=httpx.MockTransport(self.route)))
        stack.enter_context(patch.object(client, "ensure_login"))
        stack.enter_context(patch.object(server, "get_client", return_value=client))
        image = BytesIO()
        Image.new("RGB", (240, 110), "skyblue").save(image, "PNG")
        self.image = image.getvalue()

    def route(self, request):
        url = str(request.url)
        self.calls.append(url)
        if url == PAGE_URL:
            return httpx.Response(200, text=PAGE)
        if request.url.path == "/mooc-ans/api/work":
            return httpx.Response(302, headers={"Location": PAGE_URL})
        if request.url.host == "mooc1.chaoxing.com" and request.url.path == "/figure.png":
            return httpx.Response(302, headers={"Location": PICTURE})
        if url == PICTURE:
            return httpx.Response(200, content=self.image, headers={"Content-Type": "image/png"})
        if request.url.path == "/redirect-test":
            return httpx.Response(302, headers={"Location": "https://example.invalid/private"})
        raise AssertionError(f"Unexpected request to {request.url.host}{request.url.path}")

    async def test_chat_fallback_then_compact_text_and_pagination(self):
        async with create_connected_server_and_client_session(server.mcp) as session:
            ask = await session.call_tool("extract_questions", {"page_url": PAGE_URL})
            self.assertEqual(json.loads(ask.content[0].text)["status"], "needs_user_choice")
            self.assertEqual(self.calls, [])

            result = await session.call_tool("extract_questions", {
                "page_url": PAGE_URL, "output": "text", "limit": 2,
            })
            self.assertFalse(result.isError, result.content)
            payload = json.loads(result.content[0].text)
            self.assertIsNone(result.structuredContent)
            self.assertEqual(payload["next_start"], 3)
            self.assertEqual(payload["questions"][0]["blanks"], 2)
            self.assertIn("按下图计算 [图1] 后计算 [公式 (V)/(R)]", payload["questions"][0]["stem"])
            self.assertEqual(payload["questions"][1]["options"], ["A. [图1]", "B. 矩形"])
            self.assertIn("image_refs", payload["questions"][1])
            self.assertEqual([part.type for part in result.content], ["text", "text", "image"])
            self.assertNotIn("must-not-leave-server", str(result))
            self.assertNotIn("placeholder.png", str(self.calls))

    async def test_mcp_form_and_pdf_resource(self):
        async def select_pdf(context, params):
            self.assertIn("需要导出为 PDF", params.message)
            self.assertEqual(self.calls, [])
            return ElicitResult(action="accept", content={"pdf": True})

        async with create_connected_server_and_client_session(
                server.mcp, elicitation_callback=select_pdf) as session:
            result = await session.call_tool("extract_questions", {"page_url": PAGE_URL})
            self.assertFalse(result.isError, result.content)
            self.assertEqual([part.type for part in result.content], ["text", "resource_link"])
            payload = json.loads(result.content[0].text)
            self.assertEqual(payload["format"], "pdf")
            self.assertEqual(payload["count"], 3)
            self.assertEqual(payload["unavailable_images"], 0)
            self.assertNotIn("questions", payload)
            file = Path(payload["pdf_path"])
            pdf = PdfReader(file)
            self.assertEqual(len(pdf.pages), 1)
            self.assertIn("电路练习", pdf.pages[0].extract_text())
            self.assertIn("矩形", pdf.pages[0].extract_text())
            self.assertGreaterEqual(len(pdf.pages[0].images), 1)
            resource = await session.read_resource(result.content[1].uri)
            self.assertEqual(base64.b64decode(resource.contents[0].blob), file.read_bytes())

    async def test_quiz_and_unsupported_redirect(self):
        async with create_connected_server_and_client_session(server.mcp) as session:
            with patch.object(study, "fetch_card_attachments", return_value=(
                [{"jobid": "work-q", "property": {"name": "章节练习"}}], {}
            )):
                quiz = await session.call_tool("extract_questions", {
                    "quiz": {"course_id": "c", "class_id": "a", "cpi": "p",
                             "knowledge_id": "k", "jobid": "work-q"},
                    "output": "text", "start": 3,
                })
            payload = json.loads(quiz.content[0].text)
            self.assertEqual(payload["jobid"], "work-q")
            self.assertIn("[公式 x^2]", payload["questions"][0]["stem"])
            self.assertNotIn("options", payload["questions"][0])
            blocked = await session.call_tool("extract_questions", {
                "page_url": "https://mooc1.chaoxing.com/redirect-test", "output": "text",
            })
            self.assertTrue(blocked.isError)
            self.assertFalse(any("example.invalid" in url for url in self.calls))


if __name__ == "__main__":
    unittest.main()
