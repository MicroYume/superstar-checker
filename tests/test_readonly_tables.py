"""从 MCP 入口核对只读作业和连续的数据表。所有页面、图片及请求均为合成样本。"""

import json
import unittest
from contextlib import ExitStack
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from bs4 import BeautifulSoup
from PIL import Image
from pypdf import PdfReader

from superstar_checker import question_html, question_markdown, question_pdf, server, study, work
from superstar_checker.client import ChaoxingClient, ChaoxingError
from superstar_checker.decode import parse_work_page
from superstar_checker.question_export import number_parts, parts_as_text

URL = "https://mooc1.chaoxing.com/work/open?workId=demo"
VIEW = "https://mooc1.chaoxing.com/work/review?workId=demo"
TABLES = """<table><thead><tr><th>项目</th><th>数量</th></tr></thead>
<tbody><tr><td>甲</td><td>12</td></tr><tr><td>丙</td><td>56</td></tr></tbody></table>
<table><caption>第二组</caption><tr><td>乙</td><td>34</td></tr>
<tr><td><math><msup><mi>x</mi><mn>2</mn></msup></math></td>
<td><img src="/fig" alt="测量图"></td></tr></table>"""
QUESTION = f"""<h2 class="workTitle">读表练习</h2><div class="singleQuesId" data="q1">
<div class="TiMu" data="0"></div><div class="Zy_TItle">读表{TABLES}请选择</div>
<ul class="Zy_ulTop"><li>A. <table><tr><td>甲</td><td><img src="/fig"></td></tr></table></li>
<li>B. 其他</li></ul></div>"""
READONLY = '<form action="/feedback"><input name="comment"></form>' + QUESTION
EDITABLE = '<form><input type="hidden" name="answerwqbid">' + QUESTION + "</form>"


class ReadonlyTableTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        with patch("superstar_checker.session_store.load", return_value=None):
            self.client = ChaoxingClient(min_interval=0)
        self.client._client.close()
        png = BytesIO()
        Image.new("RGB", (30, 16), "skyblue").save(png, "PNG")
        self.requests, self.editable = [], False

        def route(request):
            self.requests.append((request.method, request.url.path))
            if request.method == "POST":
                return httpx.Response(200, json={"status": True})
            if request.url.path == "/fig":
                return httpx.Response(200, content=png.getvalue(), headers={"Content-Type": "image/png"})
            if str(request.url) == VIEW:
                return httpx.Response(200, text=READONLY)
            return (httpx.Response(200, text=EDITABLE) if self.editable
                    else httpx.Response(302, headers={"Location": VIEW}))

        self.client._client = stack.enter_context(httpx.Client(transport=httpx.MockTransport(route)))
        stack.enter_context(patch.object(work, "_WORK_CACHE", {}))
        stack.enter_context(patch.object(self.client, "ensure_login"))
        stack.enter_context(patch.object(server, "get_client", return_value=self.client))
        directory = Path(stack.enter_context(TemporaryDirectory()))
        for module in (question_markdown, question_html, question_pdf):
            stack.enter_context(patch.object(module, "EXPORT_DIR", directory))

    def export(self, fmt):
        result = server._extract_questions(URL, "", None, fmt, 1, None)
        return json.loads(result.content[0].text), result

    def test_redirect_revokes_cached_draft_for_homework_and_quiz(self):
        for rich in (False, True):
            for quiz in (False, True):
                with self.subTest(rich=rich, quiz=quiz), patch.object(
                    study, "fetch_card_attachments", return_value=([{"jobid": "work-demo"}], {})
                ):
                    def read():
                        if quiz:
                            return work.fetch_quiz_questions(self.client, "c", "a", "p", "k",
                                                             "work-demo", with_content=rich)
                        return work.fetch_homework(self.client, "demo", URL, with_content=rich)

                    self.editable = True
                    self.assertFalse(read()["read_only"])
                    self.editable = False
                    result = read()
                    self.assertTrue(result["read_only"])
                    self.assertIn("无法暂存", result["message"])
                    self.assertIn("甲 | 12", result["questions"][0]["title"])
                    with self.assertRaisesRegex(ChaoxingError, "只读"):
                        work.save_homework(self.client, "work-demo" if quiz else "demo", {"q1": "A"})
        self.assertEqual([r for r in self.requests if r[0] == "POST"], [])

    def test_writable_form_without_action_keeps_draft_endpoint(self):
        self.editable = True
        work.fetch_homework(self.client, "demo", URL)
        work.save_homework(self.client, "demo", {"q1": "A"})
        self.assertEqual([r for r in self.requests if r[0] == "POST"], [("POST", "/work/addStudentWorkNewWeb")])

    def test_readonly_review_keeps_score_id_and_ignores_feedback_or_disabled_fields(self):
        graded = """<form><input type="hidden" name="workAnswerId" value="graded">
        <div class="questionLi"><div class="mark_name"><span class="qtContent">题目</span></div></div></form>"""
        form = '<form action="/feedback"><textarea name="answerComment"></textarea></form>'
        page = parse_work_page(form + graded)
        self.assertEqual(page["hidden"], {"workAnswerId": "graded"})
        self.assertFalse(page["action"])
        for control in ('<textarea name="answerq1" readonly></textarea>',
                        '<fieldset disabled><input type="hidden" name="answerwqbid"></fieldset>'):
            page = parse_work_page('<form action="/work/addStudentWorkNewWeb">' +
                                   QUESTION.replace('</ul>', '</ul>' + control) + '</form>')
            self.assertFalse(page["action"])

    def test_pending_review_with_only_question_type_markers_is_readonly(self):
        marker = '<input type="hidden" name="answertypeq1" value="0">'
        html = '<form>待批阅' + QUESTION.replace('</ul>', '</ul>我的答案：A' + marker) + '</form>'
        self.assertFalse(parse_work_page(html)["action"])
        review = html.replace('<form>', '<form action="addStudentWorkNewWeb"><input type="hidden" name="answerId" value="r">')
        self.assertFalse(parse_work_page(review)["action"])
        # 旧版单选题可用隐藏答案字段记录选项。
        answer = '<input type="hidden" name="answerq1" value="A">'
        self.assertTrue(parse_work_page(html.replace('待批阅', '').replace(marker, marker + answer))["action"])

    def test_scan_includes_named_homework_without_task_count(self):
        chapters = [{"title": title, "job_count": count} for title, count in
                    [("课件", 1), ("1.2 作业", 0), ("简介", 0), ("章末测验", 1)]]
        with patch.object(study, "fetch_chapters", return_value=chapters):
            found = work.quiz_chapters(self.client, "course", "class", "cpi")
        self.assertEqual([ch["title"] for ch in found], ["1.2 作业", "章末测验", "课件"])

    def test_direct_url_without_work_id_revokes_known_draft(self):
        url = URL.split("?")[0] + "?answerId=a"
        self.editable = True
        work.fetch_homework(self.client, "known-key", url)
        self.editable = False
        work.fetch_homework(self.client, "", url, with_content=True)
        with self.assertRaisesRegex(ChaoxingError, "只读"):
            work.save_homework(self.client, "known-key", {"q1": "A"})
        self.assertFalse(any(method == "POST" for method, _ in self.requests))

    def test_text_and_html_keep_boundaries_and_cell_media(self):
        info, result = self.export("text")
        item = info["questions"][0]
        self.assertTrue(info["read_only"])
        self.assertEqual(item["stem"].count("[表格]"), 2)
        self.assertIn("项目 | 数量\n甲 | 12\n丙 | 56\n[表格结束]", item["stem"])
        self.assertIn("乙 | 34\n[公式 x^(2)] | [图1]", item["stem"])
        self.assertIn("甲 | [图2]", item["options"][0])
        self.assertEqual(item["image_refs"]["2"], {"number": 1, "image": 1})
        self.assertEqual(sum(block.type == "image" for block in result.content), 1)
        info, _ = self.export("html")
        doc = BeautifulSoup(Path(info["html_path"]).read_text("utf-8"), "html.parser")
        first, second = doc.select(".stem > table")
        self.assertEqual([cell.text for cell in first.select("th")], ["项目", "数量"])
        self.assertEqual([[c.text for c in row.select("td")] for row in first.select("tr")[1:]],
                         [["甲", "12"], ["丙", "56"]])
        self.assertEqual(second.caption.text, "第二组")
        self.assertIsNotNone(second.select_one("td > math"))
        self.assertTrue(second.select_one("td > img")["src"].startswith("data:image/png"))
        self.assertIsNotNone(doc.select_one(".option table img"))

    def test_markdown_review_covers_all_tables_and_detects_edited_cell(self):
        info, _ = self.export("md")
        path = Path(info["md_path"])
        draft = path.read_text("utf-8")
        self.assertEqual(draft.count("<table>"), 3)
        self.assertIn("</table>\n\n<table>", draft)
        self.assertIn('<img alt="测量图" src="images/', draft)
        self.assertEqual(info["issues"], [])
        reply = question_markdown.review(info["export_id"], 0, "read")
        stem = json.loads(reply.content[1].text)
        self.assertEqual(stem["source"].count("<table>"), 2)
        self.assertIn("<td>34</td>", stem["markdown"])
        path.write_text(draft.replace("<td>34</td>", "<td>43</td>"), "utf-8")
        changed = question_markdown.review(info["export_id"], 0, "matched")
        self.assertIn("第 1 题的题干", json.loads(changed.content[0].text)["issues"][0])

    def test_pdf_contains_cells_and_figure(self):
        info, _ = self.export("pdf")
        page = PdfReader(info["pdf_path"]).pages[0]
        self.assertEqual(info["unavailable_images"], 0)
        text = page.extract_text()
        self.assertTrue(all(s in text for s in ("数量", "12", "56", "第二组", "34", "测量图")))
        self.assertTrue(page.images)

    def test_merged_cells_keep_original_coordinates(self):
        body = '<table><tr><th rowspan="2">组</th><td colspan="2">测量</td></tr><tr><td>甲</td><td>乙</td></tr></table>'
        q = parse_work_page(QUESTION.replace(TABLES, body), with_content=True)["questions"][0]
        text = parts_as_text(next(number_parts(q)))
        self.assertIn("第1列（跨2行）：组 | 第2至3列：测量", text)
        self.assertIn("第2列：甲 | 第3列：乙", text)

    def test_optional_end_tags_and_nested_tables(self):
        body = "<table><tr><td>甲<td>12<tr><td>乙<td><table><tr><td>34<td>56</table></table>"
        q = parse_work_page(QUESTION.replace(TABLES, body), with_content=True)["questions"][0]
        text = parts_as_text(next(number_parts(q)))
        self.assertIn("甲 | 12\n乙 | ", text)
        self.assertIn("34 | 56", text)
        self.assertEqual(text.count("[表格]"), 2)

    def test_pdf_for_merged_region_taller_than_a_page(self):
        body = ('<table><tr><th rowspan="65">组</th><td>Seq1</td></tr>'
                + ''.join(f'<tr><td>Seq{i}</td></tr>' for i in range(2, 66)) + '</table>')
        q = parse_work_page(QUESTION.replace(TABLES, body), with_content=True)["questions"][0]
        from superstar_checker.question_export import QuestionImages
        path, _ = question_pdf.write_pdf("长表", [{**q, "number": 1}],
                                         QuestionImages(self.client, count=12, budget=65536))
        pages = PdfReader(path).pages
        self.assertGreater(len(pages), 1)
        self.assertIn("Seq65", pages[-1].extract_text())
