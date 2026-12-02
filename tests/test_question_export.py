import base64
import json
import unittest
from contextlib import ExitStack
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from bs4 import BeautifulSoup
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import ElicitResult
from PIL import Image
from pypdf import PdfReader

from superstar_checker import question_html, question_pdf, question_markdown, server, study, work
from superstar_checker.export_files import export_path, find_export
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
        stack.enter_context(patch.object(question_html, "EXPORT_DIR", self.export_dir))
        stack.enter_context(patch.object(question_markdown, "EXPORT_DIR", self.export_dir))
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
            return httpx.Response(200, text=getattr(self, "page", PAGE))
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
            prompt = json.loads(ask.content[0].text)
            self.assertEqual(prompt["status"], "needs_user_choice")
            self.assertEqual(set(prompt["choices"]), {"html", "pdf", "md", "text"})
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
            self.assertIn("PDF", params.message)
            self.assertEqual(self.calls, [])
            return ElicitResult(action="accept", content={"output": "PDF 文件"})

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
            self.assertEqual(file.name, "电路练习.pdf")
            pdf = PdfReader(file)
            self.assertEqual(len(pdf.pages), 1)
            self.assertIn("电路练习", pdf.pages[0].extract_text())
            self.assertIn("矩形", pdf.pages[0].extract_text())
            self.assertGreaterEqual(len(pdf.pages[0].images), 1)
            resource = await session.read_resource(result.content[1].uri)
            self.assertEqual(base64.b64decode(resource.contents[0].blob), file.read_bytes())

    async def test_html_choice_embeds_math_and_images_without_page_fields(self):
        self.page = PAGE.replace("<mfrac>", '<mfrac class="source-only">').replace(
            "后计算", '<img alt="无地址"><img src="https://example.invalid/unavailable">后计算')
        async def select_html(context, params):
            labels = params.requestedSchema["properties"]["output"]["enum"]
            self.assertEqual(len(labels), 4)
            return ElicitResult(action="accept", content={"output": next(x for x in labels if "HTML" in x)})

        async with create_connected_server_and_client_session(
                server.mcp, elicitation_callback=select_html) as session:
            reply = await session.call_tool("extract_questions", {"page_url": PAGE_URL})
            self.assertFalse(reply.isError, reply.content)
            self.assertEqual([p.type for p in reply.content], ["text", "resource_link"])
            summary = json.loads(reply.content[0].text)
            path = Path(summary["html_path"])
            self.assertEqual(path.name, "电路练习.html")
            self.assertEqual(summary["unavailable_images"], 2)
            resource = await session.read_resource(reply.content[1].uri)
            html = path.read_text(encoding="utf-8")
            self.assertEqual(resource.contents[0].text, html)
            self.assertEqual(resource.contents[0].mimeType, "text/html")
        dom = BeautifulSoup(html, "html.parser")
        self.assertEqual(len(dom.select("article")), 3)
        self.assertEqual(len(dom.select("article:first-of-type .blank")), 2)
        self.assertEqual([n.text for n in dom.select("math > mfrac > mi")], ["V", "R"])
        self.assertIn("x^2", dom.select("article")[2].get_text())
        self.assertEqual(len(dom.select(".missing")), 2)
        self.assertEqual(len(dom.select(".option img")), 1)
        for img in dom.select("img"):
            self.assertTrue(img["src"].startswith("data:image/png;base64,"))
            with Image.open(BytesIO(base64.b64decode(img["src"].split(",")[1]))) as decoded:
                self.assertEqual(decoded.size, (240, 110))
        for private in ("must-not-leave-server", "example.invalid", "figure.png", "source-only", PAGE_URL):
            self.assertNotIn(private, html)
        self.assertFalse(dom.select("script, iframe, form, input, textarea, link"))
        self.assertEqual(self.calls.count(PICTURE), 1)

    async def test_html_default_all_and_explicit_range(self):
        self.page = "".join(f'<div class="singleQuesId" data="q{i}"><div class="Zy_TItle">题{i}</div></div>'
                            for i in range(1, 25))
        async with create_connected_server_and_client_session(server.mcp) as session:
            for args, expected in (({}, (1, 24)), ({"start": 21, "limit": 2}, (21, 22))):
                reply = await session.call_tool("extract_questions", {"page_url": PAGE_URL, "output": "html", **args})
                summary = json.loads(reply.content[0].text)
                self.assertEqual((summary["from"], summary["to"]), expected)
                dom = BeautifulSoup(Path(summary["html_path"]).read_bytes(), "html.parser")
                self.assertEqual(len(dom.select("article")), expected[1] - expected[0] + 1)

    async def test_cancel_does_not_access_work(self):
        async def cancel(context, params):
            return ElicitResult(action="cancel")
        async with create_connected_server_and_client_session(server.mcp, elicitation_callback=cancel) as session:
            reply = await session.call_tool("extract_questions", {"page_url": PAGE_URL})
            self.assertEqual(json.loads(reply.content[0].text)["status"], "cancelled")
        self.assertEqual(self.calls, [])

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

    def test_filename_compatibility_and_repeated_export(self):
        first = export_path(self.export_dir, "作业", "pdf", "CON.pdf")
        self.assertEqual(first.name, "_CON.pdf")
        second = export_path(self.export_dir, "作业", "pdf", "CON.pdf")
        self.assertNotEqual(first.parent, second.parent)
        legacy = self.export_dir / ("questions-" + "0" * 32 + ".pdf")
        legacy.write_bytes(b"legacy")
        self.assertEqual(find_export(self.export_dir, "0" * 32, "pdf"), legacy)
        self.assertEqual(export_path(self.export_dir, "章节: 一/二", "md").name, "章节_ 一_二.md")

    async def test_markdown_source_order_review_and_detects_swapped_file(self):
        self.page = """<title>学习通</title><h2 class="workTitle">随堂作业二</h2>
        <div class="singleQuesId" data="q"><div class="TiMu" data="0,0"></div>
        <div class="Zy_TItle">判断元件</div><ul class="Zy_ulTop">
        <li><input type="radio" value="C"><span>C</span><span>电阻</span><img src="/figure.png"></li>
        <li aria-label="A. 电容"><span>电容</span></li></ul></div>"""
        args = {"page_url": PAGE_URL, "output": "md"}
        async with create_connected_server_and_client_session(server.mcp) as session:
            async def call(tool, **kw):
                reply = await session.call_tool(tool, kw)
                self.assertFalse(reply.isError, reply.content[0])
                return json.loads(reply.content[0].text), reply.content

            pending, _ = await call("extract_questions", **args)
            self.assertEqual(pending["status"], "vision_required")
            self.assertEqual(self.calls, [])
            info, _ = await call("extract_questions", **args, can_review_images=True)
            file = Path(info["md_path"])
            self.assertEqual(file.name, "随堂作业二.md")
            original = file.read_text(encoding="utf-8")
            self.assertIn("- **C**　电阻", original)
            self.assertLess(original.index("**C**"), original.index("**A**"))
            self.assertIn("- **A**　电容", original)
            key = {"export_id": info["export_id"]}
            early, _ = await call("review_question_markdown", **key, verdict="matched")
            self.assertEqual(early["status"], "read_required")
            step, blocks = await call("review_question_markdown", **key)
            seen_images = []
            while step["status"] == "review_required":
                seen_images.extend(b for b in blocks if b.type == "image")
                step, blocks = await call("review_question_markdown", **key,
                                          cursor=step["cursor"], verdict="matched")
            self.assertEqual(step["status"], "verified")
            self.assertEqual(len(seen_images), 1)
            self.assertEqual(base64.b64decode(seen_images[0].data), next((file.parent / "images").glob("*.png")).read_bytes())
            file.write_text(original.replace("**C**", "**X**").replace("**A**", "**C**").replace("**X**", "**A**"), encoding="utf-8")
            changed, _ = await call("review_question_markdown", **key)
            self.assertEqual(changed["status"], "needs_attention")
            self.assertIn("第 1 题", changed["issues"][0])
            renamed, _ = await call("extract_questions", **args, filename="物理-随堂二.md", can_review_images=True)
            self.assertEqual(Path(renamed["md_path"]).name, "物理-随堂二.md")
            resource = await session.read_resource("questions-md://export/" + renamed["export_id"])
            self.assertEqual(resource.contents[0].text, original)

    async def test_wrong_picture_and_unreadable_original_block_verification(self):
        self.page = """<title>学习通</title><div class="singleQuesId" data="q">
        <div class="TiMu" data="0"></div><div class="Zy_TItle">x<sup>2</sup></div>
        <ul class="Zy_ulTop"><li><input type="radio" value="A">C. <img src="/figure.png"></li></ul>
        <div class="answerBg">D. <svg><path/></svg></div></div>"""
        async with create_connected_server_and_client_session(server.mcp) as session:
            async def call(tool, **kw):
                result = await session.call_tool(tool, kw)
                self.assertFalse(result.isError, result.content[0])
                return json.loads(result.content[0].text)
            with patch.dict(work._WORK_TITLES, {PAGE_URL + "&source=list": "老师命名的作业"}):
                info = await call("extract_questions", page_url=PAGE_URL, output="md", can_review_images=True)
            path = Path(info["md_path"])
            self.assertEqual(path.name, "老师命名的作业.md")
            self.assertIn("x^(2)", path.read_text(encoding="utf-8"))
            self.assertTrue(any("冲突" in s for s in info["issues"]))
            self.assertTrue(any("嵌入图形" in s for s in info["issues"]))
            key = {"export_id": info["export_id"]}
            step = await call("review_question_markdown", **key)
            while step["status"] == "review_required":
                step = await call("review_question_markdown", **key, cursor=step["cursor"], verdict="matched")
            self.assertEqual(step["status"], "needs_attention")

            self.page = self.page.replace('value="A"', 'value="C"').replace("<svg><path/></svg>", "无图")
            info = await call("extract_questions", page_url=PAGE_URL, output="md", can_review_images=True)
            self.assertEqual(info["issues"], [])
            file = Path(info["md_path"])
            self.assertEqual(file.name, "学习通题目.md")
            next((file.parent / "images").glob("*.png")).write_bytes(b"another picture")
            key = {"export_id": info["export_id"]}
            step = await call("review_question_markdown", **key)
            changed = await call("review_question_markdown", **key, cursor=step["cursor"], verdict="matched")
            self.assertEqual(changed["status"], "needs_attention")
            self.assertIn("第 1 题 · C", changed["issues"][0])

            for fmt in ("html", "pdf"):
                info = await call("extract_questions", page_url=PAGE_URL, output=fmt)
                file = Path(info[fmt + "_path"])
                if fmt == "html":
                    dom = BeautifulSoup(file.read_text(encoding="utf-8"), "html.parser")
                    self.assertEqual([n.text.strip() for n in dom.select(".option")], ["C.", "D. 无图"])
                else:
                    text = PdfReader(file).pages[0].extract_text()
                    self.assertIn("C.", text)
                    self.assertIn("D. 无图", text)
                    self.assertNotIn("A.", text)

    async def test_review_continues_after_unclear_question(self):
        self.page = """<div class="singleQuesId" data="q1"><div class="TiMu" data="0">选元件
        <ul class="Zy_ulTop"><li>C. 电阻</li><li>A. 电容</li></ul></div></div>
        <div class="singleQuesId" data="q2"><div class="Zy_TItle">说明理由</div></div>"""
        async with create_connected_server_and_client_session(server.mcp) as session:
            reply = await session.call_tool("extract_questions", {
                "page_url": PAGE_URL, "output": "md", "can_review_images": True})
            key = {"export_id": json.loads(reply.content[0].text)["export_id"]}
            review = await session.call_tool("review_question_markdown", key)
            rows = [json.loads(row.text) for row in review.content[1:]]
            self.assertEqual([row["label"] for row in rows], ["题干", "C", "A"])
            self.assertEqual(rows[0]["markdown"], "选元件")
            review = await session.call_tool("review_question_markdown", {**key, "verdict": "unreadable"})
            page = json.loads(review.content[0].text)
            self.assertEqual(json.loads(review.content[1].text)["question"], 2)
            final = await session.call_tool("review_question_markdown", {
                **key, "cursor": page["cursor"], "verdict": "matched"})
            outcome = json.loads(final.content[0].text)
            self.assertEqual(outcome["status"], "needs_attention")
            self.assertIn("第 1 题", outcome["issues"][0])


if __name__ == "__main__":
    unittest.main()
