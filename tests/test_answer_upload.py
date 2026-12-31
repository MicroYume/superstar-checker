"""用真实 MCP 协议、合成作答表单及 MockTransport 检查附件暂存。"""

import base64
import json
import tempfile
import unittest
from contextlib import ExitStack
from email import policy
from email.parser import BytesParser
from html import escape
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, unquote

import httpx
from bs4 import BeautifulSoup
from docx import Document
from mcp.shared.memory import create_connected_server_and_client_session
from PIL import Image
from reportlab.pdfgen.canvas import Canvas

from superstar_checker import server, work
from superstar_checker.answer_media import AnswerMedia, size_label, split_media
from superstar_checker.answer_upload import _local_file
from superstar_checker.client import ChaoxingClient, ChaoxingError
from superstar_checker.decode import parse_work_page
from superstar_checker.draft_check import verify_draft


URL = "https://mooc1.chaoxing.com/mooc-ans/work/view?workId=w"
UPLOAD = "/upload-ans/ueditorupload/attachment"
DRAFT = "/mooc-ans/work/addStudentWorkNewWeb"
ANSWERS = {"11": "A", "22": "过程 <img src='fake'> & 电路", "33": "", "44": ["a", "b"]}
SOURCE = {"work_id": "w", "detail_url": URL}


def page(data=None, *, disabled="", record="r", stamp=1, action="addStudentWorkNewWeb?token=fake"):
    data = data or {}

    def body(key):
        return escape(data.get(key, ""))

    return f'''<html><head><script>
      window.UEDITOR_CONFIG.fileUrl = ServerHost.uploadDomain + "/ueditorupload/attachment?uploadtype=work";
      var moudesArray = "{disabled}".split(",");
    </script></head><body><form action="{action}" method="post">
      <input type="hidden" name="userId" id="userId" value="123">
      <input type="hidden" name="workId" value="w"><input type="hidden" name="workAnswerId" value="{record}">
      <input type="hidden" id="uploadEnc" value="{'a' * 30}{stamp:02d}">
      <input type="hidden" id="uploadTimeStamp" value="1700000000000"><input type="hidden" name="pyFlag" value="0">
      <div class="singleQuesId" data="11"><div class="TiMu" data="0"><div class="Zy_TItle">选择</div></div>
        <input name="answer11" type="hidden" value="{body('answer11')}"></div>
      <div class="singleQuesId" data="22"><div class="TiMu" data="4"><div class="Zy_TItle">简答</div>
        <textarea name="answer22" id="answer22">{body('answer22')}</textarea><script>UE.getEditor('answer22')</script>
      </div></div>
      <div class="singleQuesId" data="33"><div class="TiMu" data="6"><div class="Zy_TItle">论述</div>
        <textarea name="answer33" id="answer33">{body('answer33')}</textarea><script>UE.getEditor('answer33')</script>
      </div></div>
      <div class="singleQuesId" data="44"><div class="TiMu" data="2"><div class="Zy_TItle">填空</div>
        <textarea id="answerEditor441" name="blank1">{body('blank1')}</textarea>
        <textarea id="answerEditor442" name="blank2">{body('blank2')}</textarea></div></div>
    </form></body></html>'''


class AnswerUploadTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch("superstar_checker.session_store.load", return_value=None))
        transport = stack.enter_context(httpx.Client(transport=httpx.MockTransport(self.route)))
        with patch("superstar_checker.client.httpx.Client", return_value=transport):
            self.client = ChaoxingClient(min_interval=0)
        self.client._uid = "123"
        stack.enter_context(patch.object(self.client, "ensure_login"))
        stack.enter_context(patch.object(server, "get_client", return_value=self.client))
        for name in ("_WORK_CACHE", "_LIST_CACHE", "_LIST_ROWS", "_NOTICE_CLASSES"):
            stack.enter_context(patch.object(work, name, {}))
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.img = self.root / "电路.png"
        self.pdf = self.root / "解答 & 计算's.pdf"
        self.word = self.root / "答案.docx"
        Image.new("RGB", (8, 9), "red").save(self.img)
        doc = Canvas(str(self.pdf))
        doc.drawString(10, 10, "solution")
        doc.save()
        Document().save(self.word)
        self.files = {"22": [str(self.img), str(self.pdf)], "33": [str(self.word)]}
        self.calls, self.uploads, self.posts = [], [], []
        self.stamp = 0
        self.page_args = {}
        self.values = {}
        self.receipt = lambda item: httpx.Response(200, json=item)
        self.draft = lambda: httpx.Response(200, json={"status": True, "detail": "private-receipt"})
        self.readback = lambda data: data

    def route(self, req):
        self.assertEqual(req.url.host, "mooc1.chaoxing.com")
        self.calls.append((req.method, req.url.path))
        if req.method == "GET" and str(req.url) == URL:
            self.stamp += 1
            values = self.readback(dict(self.posts[-1])) if self.posts else self.values
            return httpx.Response(200, text=page(values, stamp=self.stamp, **self.page_args))
        self.assertEqual(req.method, "POST")
        self.assertEqual(req.headers["referer"], URL)
        if req.url.path == UPLOAD:
            self.assertEqual(dict(req.url.params), {"source": "1", "uid": "123", "uploadtype": "work",
                             "enc2": "a"*30 + f"{self.stamp:02d}", "t": "1700000000000"})
            raw = ("Content-Type: " + req.headers["content-type"] + "\r\n\r\n").encode() + req.content
            parts = BytesParser(policy=policy.default).parsebytes(raw)
            files = [p for p in parts.iter_parts() if p.get_filename()]
            self.assertEqual(len(files), 1)
            part = files[0]
            self.assertEqual(part.get_param("name", header="content-disposition"), "upfile")
            name, data = part.get_filename(), part.get_payload(decode=True)
            self.assertEqual(data, (self.root/name).read_bytes())
            self.uploads.append(name)
            ext = Path(name).suffix
            oid = str(len(self.uploads)) * 32
            return self.receipt({"state": "SUCCESS", "original": name, "size": len(data), "fileType": ext,
                                 "url": f"/mooc-ans/ueditorupload/read?objectId={oid}{ext}"})
        self.assertEqual(req.url.path, DRAFT)
        fields = parse_qs(req.content.decode(), keep_blank_values=True)
        self.assertEqual(fields["pyFlag"], ["1"])
        self.assertEqual(fields["answerwqbid"], ["11,22,33,44,"])
        self.assertEqual(fields["uploadEnc"], ["a"*30 + f"{self.stamp:02d}"])
        self.posts.append({k: v[0] for k, v in fields.items()})
        return self.draft()

    def read(self):
        return work.fetch_homework(self.client, **SOURCE, with_content=True)

    def save(self, **kwargs):
        args = dict(answers=ANSWERS, attachments=self.files, confirm_upload=True)
        return work.save_homework(self.client, "w", **{**args, **kwargs})

    async def test_mcp_preview_then_mixed_answer_and_preserve_on_text_edit(self):
        async with create_connected_server_and_client_session(server.mcp) as mcp:
            async def call(name, args):
                reply = await mcp.call_tool(name, args)
                self.assertFalse(reply.isError, reply.content)
                data = json.loads(reply.content[0].text)
                for private in (str(self.root), "private-receipt", "a"*30, "2"*32, "uploadEnc"):
                    self.assertNotIn(private, str(data))
                self.assertNotIn("error", data)
                return data

            schema = next(t.inputSchema for t in (await mcp.list_tools()).tools if t.name == "save_homework")
            self.assertEqual(set(schema["required"]), {"work_id", "answers"})
            self.assertFalse(schema["properties"]["confirm_upload"]["default"])
            result = await call("get_homework", SOURCE)
            q1, q2, q3, q4 = result["questions"]
            self.assertNotIn("attachment_types", q1)
            self.assertNotIn("attachment_types", q4)
            self.assertEqual(q2["type_name"], "简答")
            self.assertEqual(q2["attachment_types"], ["image", "file"])
            args = {"work_id": "w", "answers": ANSWERS, "attachments": self.files}
            preview = await call("save_homework", args)
            self.assertEqual(preview["stage"], "preview")
            self.assertEqual([(x["question"], x["type"]) for x in preview["files"]],
                             [(2, "image"), (2, "file"), (3, "file")])
            self.assertEqual(len(self.calls), 1)
            result = await call("save_homework", {**args, "confirm_upload": True})
            self.assertTrue(result["status"], result)
            self.assertEqual(result["uploaded_count"], 3)
            self.assertEqual([x[0] for x in self.calls], ["GET", "GET", "POST", "POST", "POST", "POST", "GET"])
            self.assertEqual(self.uploads, [self.img.name, self.pdf.name, self.word.name])
            rows = result["verification"]["items"]
            self.assertEqual(rows[1]["attachments"], {"expected": 2, "observed": 2, "status": "matched"})
            self.assertEqual(rows[2]["attachments"]["observed"], 1)
            self.assertEqual([x["blank"] for x in rows[3:]], [1, 2])
            body = BeautifulSoup(self.posts[0]["answer22"], "html.parser")
            self.assertEqual(body.get_text(), ANSWERS["22"])
            self.assertEqual(len(body.find_all("img")), 1)
            self.assertEqual(body.img["src"], "https://p.ananas.chaoxing.com/star4/" + "1"*32 + "/origin.png")
            self.assertEqual(body.iframe["module"], "insertAttach")
            card = json.loads(unquote(base64.b64decode(body.iframe["name"]).decode()))
            self.assertEqual(card, {"objectid": "2"*32 + ".pdf", "name": self.pdf.name, "type": "pdf",
                                    "size": size_label(self.pdf.stat().st_size)})
            self.assertIn(self.word.name, self.posts[0]["answer33"])
            self.assertNotIn(self.word.name, self.posts[0]["answer22"])
            reread = await call("get_homework", SOURCE)
            self.assertEqual(reread["questions"][1]["attachment_count"], 2)
            self.assertNotIn("attachment_types", reread["questions"][1])
            result = await call("save_homework", {"work_id": "w", "answers": {**ANSWERS, "22": "改正文"}})
            self.assertTrue(result["status"], result)
            self.assertEqual(result["uploaded_count"], 0)
            self.assertIn("改正文", self.posts[-1]["answer22"])
            self.assertIn("2"*32, self.posts[-1]["answer22"])
            self.assertEqual(len(self.uploads), 3)

    def test_invalid_plan_never_uploads_even_when_later_file_or_answer_invalid(self):
        self.read()
        spoof = self.root / "wrong.png"
        spoof.write_bytes(b"not an image")
        empty = self.root / "empty.pdf"
        empty.touch()
        for files in ({"33": []}, {"33": [str(self.img)] * 6}, {"33": [str(self.img)] * 2}, {"33": [str(spoof)]},
                      {"33": [str(empty)]}, {"33": ["https://invalid.invalid/demo.pdf"]}, {"33": ["relative.docx"]},
                      {"33": [str(self.img), str(self.root / "missing.doc")]}, {"33": [str(self.img), "//share/t.pdf"]},
                      {"33": [str(self.root / "file.exe")]}, {**self.files, "44": [str(self.img)]},
                      {**self.files, "11": [str(self.img)]}, {**self.files, "unknown": [str(self.img)]}, {}):
            with self.subTest(files=files), self.assertRaises(ChaoxingError):
                self.save(attachments=files)
        for changes in ({"44": ["a"]}, {"11": "?"}, {"22": []}, {"33": []}):
            with self.assertRaises(ChaoxingError):
                self.save(answers={**ANSWERS, **changes})
        self.assertEqual(len(self.calls), 1)

    def test_disabled_upload_or_question(self):
        self.page_args["disabled"] = "attachment_new"
        self.assertEqual(self.read()["questions"][1]["attachment_types"], ["image"])
        with self.assertRaises(ChaoxingError):
            self.save()
        for raw in (page(disabled="insertimage,attachment_new"), page(action="/other"),
                    page().replace('id="answer22"', 'disabled id="answer22"'),
                    page().replace("UE.getEditor('answer22')", ""),
                    page().replace("var moudesArray", "window.UEDITOR_CONFIG.toolbars = [['bold']]; var moudesArray"),
                    page().replace('id="uploadEnc"', 'id="unrelated"'),
                    page().replace("uploadtype=work", "uploadtype=exam")):
            self.assertNotIn("attachment_types", parse_work_page(raw)["questions"][1])
        self.assertEqual(len(self.calls), 1)

    def test_changed_page_account_or_destination_stops_before_write(self):
        for args in ({"record": "different"}, {"disabled": "insertimage"},
                     {"action": "https://other.chaoxing.com/addStudentWorkNewWeb"},
                     {"action": "addStudentWorkNewWeb?workid=other"},
                     {"action": "addStudentWorkNewWeb?pyFlag=0"}):
            self.page_args = {}
            self.read()
            self.page_args = args
            with self.assertRaises(ChaoxingError):
                self.save()
        self.page_args = {}
        self.read()
        self.client._uid = "456"
        with self.assertRaises(ChaoxingError):
            self.save()
        self.assertFalse(self.uploads or self.posts)

    def test_preview_must_match_contents_and_question_before_upload(self):
        self.read()
        self.save(confirm_upload=False)
        with self.assertRaisesRegex(ChaoxingError, "预览不符"):
            self.save(attachments={"33": self.files["22"], "22": self.files["33"]})
        Image.new("RGB", (8, 9), "blue").save(self.img)
        with self.assertRaisesRegex(ChaoxingError, "预览不符"):
            self.save()
        self.assertEqual(len(self.calls), 1)

    def test_unchanged_image_location_on_text_edit_without_new_files(self):
        source = "https://p.cldisk.com/star3/origin/" + "b"*32 + ".jpg"
        self.values = {"answer33": f'<p><img src="{source}"></p>'}
        self.read()
        result = work.save_homework(self.client, "w", ANSWERS)
        self.assertTrue(result["status"], result)
        self.assertIn(source, self.posts[0]["answer33"])
        self.assertFalse(self.uploads)

    def test_another_record_after_save_cannot_verify_files(self):
        self.read()
        def switch():
            self.page_args["record"] = "another"
            return httpx.Response(200, json={"status": True})
        self.draft = switch
        result = self.save()
        self.assertFalse(result["status"])
        self.assertEqual(result["stage"], "verification")
        self.assertEqual(result["verification"]["items"][1]["attachments"]["status"], "unverifiable")
        self.assertEqual(len(self.posts), 1)

    def test_changed_existing_answer_no_silent_overwrite(self):
        self.read()
        self.values = {"answer22": AnswerMedia("b"*32, "png").html()}
        with self.assertRaisesRegex(ChaoxingError, "有变化"):
            self.save()
        self.read()
        with self.assertRaisesRegex(ChaoxingError, "已有附件"):
            self.save()
        self.values = {"answer22": '<img src="https://invalid.invalid/x.png">'}
        self.assertIn("attachment_warning", self.read()["questions"][1])
        with self.assertRaisesRegex(ChaoxingError, "无法安全保留"):
            work.save_homework(self.client, "w", {**ANSWERS, "33": "ok"})
        self.assertFalse(self.uploads or self.posts)

    def test_unknown_upload_receipt_blocks_retry_and_draft(self):
        self.read()
        self.receipt = lambda obj: httpx.Response(200, json=obj if len(self.uploads) == 1 else {**obj, "size": 0})
        result = self.save()
        self.assertEqual((result["stage"], result["uploaded_count"], result["question"], result["attachment"]),
                         ("upload", 1, 2, 2))
        self.assertFalse(result["draft_attempted"])
        with self.assertRaisesRegex(ChaoxingError, "重新读题"):
            self.save()
        self.assertEqual(len(self.uploads), 2)
        self.assertFalse(self.posts)

    def test_never_follow_upload_redirect_or_untrusted_object(self):
        for reply in (httpx.Response(307, headers={"location": "https://invalid.invalid/"}),
                      httpx.Response(200, text="private-output"), httpx.Response(200, json={"state": "failed"}),
                      httpx.Response(200, json={"state": "SUCCESS", "original": self.img.name, "fileType": ".png",
                                    "size": self.img.stat().st_size, "url": "https://invalid.invalid/ueditorupload/read?objectId=" + "a"*32})):
            self.read()
            self.receipt = lambda _: reply
            result = self.save()
            self.assertFalse(result["status"])
            self.assertEqual(result["uploaded_count"], 0)
            self.assertNotIn("private-output", str(result))
        self.assertEqual(len(self.uploads), 4)
        self.assertFalse(self.posts)

    def test_uid_change_mid_upload_prevents_further_writes(self):
        def switch(obj):
            self.client._uid = "456"
            return httpx.Response(200, json=obj)
        self.read()
        self.receipt = switch
        result = self.save()
        self.assertFalse(result["status"])
        self.assertEqual(result["uploaded_count"], 1)
        self.assertFalse(self.posts)
        self.assertEqual(len(self.uploads), 1)

    def test_rejected_draft_no_replay(self):
        self.read()
        self.draft = lambda: httpx.Response(200, json={"status": False})
        result = self.save()
        self.assertEqual(result["stage"], "draft")
        self.assertFalse(result["platform_accepted"])
        self.assertEqual(result["uploaded_count"], 3)
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(self.calls[-1][0], "POST")

    def test_platform_success_but_missing_files_or_text_is_mismatch(self):
        self.read()
        self.readback = lambda data: {**data, "answer22": data["answer22"].partition("<div")[0],
                                      "answer33": "<p>多余</p>" + data["answer33"]}
        result = self.save()
        self.assertTrue(result["platform_accepted"])
        self.assertFalse(result["status"])
        _, mixed, file_only, *_ = result["verification"]["items"]
        self.assertEqual(mixed["text_status"], "matched")
        self.assertEqual(mixed["attachments"], {"expected": 2, "observed": 1, "status": "different"})
        self.assertEqual(file_only["text_status"], "different")
        self.assertEqual(file_only["attachments"]["status"], "matched")
        self.assertEqual(len(self.posts), 1)

    def test_timeout_during_draft_do_not_repeat_or_disclose(self):
        def timeout():
            raise httpx.ReadTimeout("private-output")
        self.read()
        self.draft = timeout
        result = self.save()
        self.assertEqual(result["stage"], "draft")
        self.assertFalse(result["status"])
        self.assertNotIn("private-output", str(result))
        self.assertEqual(len(self.posts), 1)

    def test_chapter_quiz_uses_same_draft_protocol(self):
        with patch("superstar_checker.study.fetch_card_attachments", return_value=([{"jobid": "work-fixture"}], {})), \
                patch.object(self.client, "follow", return_value=httpx.Response(200, text=page(), request=httpx.Request("GET", URL))):
            work.fetch_quiz_questions(self.client, "1", "2", "3", "4", "work-fixture", with_content=True)
        saved = work.save_homework(self.client, "work-fixture", ANSWERS, self.files, True)
        self.assertTrue(saved["status"], saved)
        self.assertEqual(len(self.posts), 1)

    def test_local_size_bounds_and_supported_types(self):
        with self.assertRaises(ChaoxingError):
            _local_file(str(self.pdf), "test", ["file"], 1)
        for ext in ("jpg", "jpeg", "gif"):
            path = self.root / ("图." + ext)
            Image.new("RGB", (5, 5)).save(path)
            self.assertEqual(_local_file(str(path), "test", ["image"], 4096).kind, "image")
        text = self.root / "结果.txt"
        text.write_text("合成作答", encoding="utf8")
        self.assertEqual(_local_file(str(text), "test", ["file"], 4096).kind, "file")

    def test_verify_id_order_repetition_and_encoded_metadata(self):
        a, b = AnswerMedia("a" * 32, "png"), AnswerMedia("b" * 32, "pdf", "附件.pdf", "1.25K")
        expected = a.html() + b.html()
        self.assertEqual(split_media(expected)[1], (a, b))
        for html, outcome in (("", "empty"), (b.html()+a.html(), "different"), (expected+a.html(), "different"),
                              (expected.replace("a"*32, "c"*32), "different"),
                              (expected.replace("附件.pdf", "其他.pdf"), "unverifiable"),
                              (expected.replace("p.ananas.chaoxing.com", "example.org"), "unverifiable")):
            check = verify_draft(page({"answer22": html}), [{"id": "22", "type": "4"}], {},
                                 {"answer22": expected}, {"22": (a, b)})
            self.assertEqual(check["items"][0]["status"], outcome)
