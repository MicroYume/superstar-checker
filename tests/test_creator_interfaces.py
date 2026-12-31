"""从公开 MCP 和 CLI 入口验证教师列表与本地导出，全部使用合成数据。"""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import httpx
from mcp.shared.memory import create_connected_server_and_client_session

from superstar_checker import cli, server, session_store
from superstar_checker.creator_import import read_import_text, render_import, write_import
from superstar_checker.practice import PracticeQuiz, read_quiz


BANK = Path(__file__).parent / "fixtures" / "practice_quiz.json"


def command(*args):
    output = io.StringIO()
    with patch.object(cli.sys, "argv", ["checker", *args]), redirect_stdout(output):
        cli.main()
    return json.loads(output.getvalue())


class CreatorInterfaces(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for mock in (patch.object(session_store, "STORE_DIR", self.root),
                     patch.object(session_store, "load", side_effect=AssertionError("禁止读取真实会话"))):
            mock.start()
            self.addCleanup(mock.stop)

    async def test_teaching_and_student_roles_stay_separate(self):
        client = Mock()
        client.follow.return_value = httpx.Response(200, json={
            "result": 1, "hasMore": False, "channelList": [
                {"content": {"id": 1, "cpi": 2, "roletype": 3,
                             "course": {"data": [{"id": 3, "name": "学生课程"}]}}},
                {"cataName": "课程", "cataid": "100000002", "content": {
                    "id": 4, "cpi": 5, "roletype": 1, "dtype": "Course", "name": "模拟课",
                    "person": {"data": [{"userid": "PRIVATE"}]},
                    "clazz": [{"clazzId": 6, "clazzName": "模拟班", "clazzStudentCount": 0}]}}
            ]})
        with patch.object(server, "get_client", return_value=client):
            async with create_connected_server_and_client_session(server.mcp) as mcp:
                res = await mcp.call_tool("get_created_courses", {})
                students = await mcp.call_tool("get_courses", {})
        self.assertNotIn("PRIVATE", res.content[0].text)
        self.assertEqual([r["name"] for r in students.structuredContent["result"]], ["学生课程"])
        data = res.structuredContent
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["courses"][0]["classes"][0]["student_count"], 0)
        self.assertEqual(data["courses"][0]["name"], "模拟课")
        with patch("superstar_checker.client.ChaoxingClient", return_value=client):
            self.assertEqual(command("created-courses"), data)
        self.assertEqual(client.ensure_login.call_count, 3)

    async def test_reuse_practice_by_id_or_direct_quiz_and_cli(self):
        quiz = read_quiz(BANK)
        with patch.object(server, "get_client", side_effect=AssertionError("离线导出不可联网")):
            async with create_connected_server_and_client_session(server.mcp) as mcp:
                practice = await mcp.call_tool("create_practice_quiz", {"quiz": quiz.model_dump()})
                pid = practice.structuredContent["practice_id"]
                by_id = await mcp.call_tool("export_question_import", {"practice_id": pid})
                direct = await mcp.call_tool("export_question_import", {"quiz": quiz.model_dump()})
                for bad in ({}, {"practice_id": "../x"}, {"practice_id": "a" * 32},
                            {"practice_id": pid, "quiz": quiz.model_dump()}):
                    result = await mcp.call_tool("export_question_import", bad)
                    self.assertIn("error", result.structuredContent)
        from_cli = command("export-question-import", practice.structuredContent["json_path"])
        paths = set()
        for data in (by_id.structuredContent, direct.structuredContent, from_cli):
            self.assertEqual(data["count"], 5)
            self.assertNotIn(quiz.questions[0].explanation, str(data))
            path = Path(data["text_path"])
            self.assertEqual(path.parent.parent, self.root / "exports" / "question-import")
            self.assertEqual(path.read_text("utf-8"), render_import(quiz))
            paths.add(path)
        self.assertEqual(len(paths), 3)

    async def test_review_bundle_and_browser_resource(self):
        quiz = read_quiz(BANK)
        async with create_connected_server_and_client_session(server.mcp) as mcp:
            for tool, args in (("create_practice_quiz", {"prepare_import": True}),
                               ("export_question_import", {})):
                reply = await mcp.call_tool(tool, {"quiz": quiz.model_dump(), **args})
                data = reply.structuredContent
                self.assertNotIn("error", data)
                self.assertEqual(data["import_status"], "local_only")
                self.assertEqual(data["blank_counts"], {"4": 2})
                self.assertEqual(data["type_counts"], {q.type: 1 for q in quiz.questions})
                self.assertNotIn(quiz.questions[0].explanation, str(reply.content))
                resource = await mcp.read_resource(data["import_uri"])
                self.assertEqual(resource.contents[0].mimeType, "text/plain")
                self.assertEqual(resource.contents[0].text, render_import(quiz))
                text = resource.contents[0].text
                self.assertEqual(Path(data["text_path"]).read_text("utf-8"), text)
                # 教师端智能导入已经过识别与保存回读的五题混合卷。
                blocks = text.strip().split("\n\n")
                self.assertEqual([block.splitlines()[0] for block in blocks], [
                    prefix + q.stem for prefix, q in zip(
                        ["1.【单选题】", "2.【多选题】", "3.【判断题】", "4.【填空题】", "5.【简答题】"], quiz.questions)])
                self.assertEqual([block.splitlines()[-2] for block in blocks],
                                 ["答案：B", "答案：AB", "答案：对", "答案：P；W", "答案：" + quiz.questions[4].answer])

    def test_cli_review_bundle_keeps_three_files_together(self):
        data = command("practice-quiz", str(BANK), "--prepare-import")
        html = Path(data["html_path"])
        self.assertEqual(html.with_suffix(".txt"), Path(data["text_path"]))
        self.assertEqual(html.with_suffix(".json"), Path(data["json_path"]))
        self.assertEqual(sorted(p.suffix for p in html.parent.iterdir()), [".html", ".json", ".txt"])

    def test_resources_allow_only_known_exports(self):
        for scope, key in (("..", "a" * 32), ("practice", "../x"), ("practice/..", "a" * 32)):
            with self.subTest(scope=scope, key=key), self.assertRaises(ValueError):
                read_import_text(scope, key)
        path = Path(write_import(read_quiz(BANK))["text_path"])
        path.write_bytes(b"a" * (2 * 1024 * 1024 + 1))
        with self.assertRaisesRegex(ValueError, "2 MiB"):
            read_import_text("question-import", path.parent.name)

    def test_review_bundle_validates_before_generating_files(self):
        from superstar_checker.practice import write_quiz
        quiz = read_quiz(BANK)
        quiz.questions[3].answer[0] = "one two"
        with self.assertRaisesRegex(ValueError, "第 4 题"):
            write_quiz(quiz, prepare_import=True)
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertNotIn("text_path", write_quiz(quiz))

    def test_reject_ambiguous_fields_before_writing(self):
        bank = read_quiz(BANK).model_dump()
        for index, changes in [(4, {"answer": "甲\n答案：乙"}), (0, {"stem": "解析：问题"}),
                               (1, {"stem": "问题\u2028下一行"}), (0, {"stem": "{{题目}}"}),
                               (3, {"stem": "两空______。"}),
                               *((3, {"answer": [s, "W"]}) for s in ("a b", "a\tb", "a；", "a；；b", "a;b", "甲；乙"))]:
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, f"第 {index + 1} 题"):
                questions = bank["questions"].copy()
                questions[index] = dict(questions[index], **changes)
                write_import(PracticeQuiz(title="模拟", questions=questions))
        self.assertEqual(list(self.root.iterdir()), [])

    def test_export_failure_does_not_leave_a_partial_text(self):
        quiz = read_quiz(BANK)
        real_open = Path.open

        def broken_writer(path, *args, **kwargs):
            out = real_open(path, *args, **kwargs)
            out.write(b"partial")
            out.write = Mock(side_effect=OSError("文件写入失败"))
            return out

        with patch.object(Path, "open", broken_writer), self.assertRaisesRegex(OSError, "写入失败"):
            write_import(quiz)
        self.assertEqual(list((self.root / "exports" / "question-import").iterdir()), [])

    def test_bad_bank_gives_question_number_without_echoing_answer(self):
        raw = read_quiz(BANK).model_dump()
        raw["questions"][2]["answer"] = "模拟私密答案"
        path = self.root / "invalid.json"
        path.write_text(json.dumps(raw), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "第 3 题：判断题答案") as error:
            read_quiz(path)
        self.assertNotIn("模拟私密答案", str(error.exception))
        self.assertNotIn("pydantic", str(error.exception))

    def test_cli_rejects_bad_input_offline(self):
        path = self.root / "bad.json"
        path.write_text("{}", encoding="utf-8")
        err = io.StringIO()
        with self.assertRaises(SystemExit) as error, redirect_stderr(err):
            command("export-question-import", str(path))
        self.assertEqual(error.exception.code, 1)
        self.assertIn("导入文本生成失败", err.getvalue())
        self.assertEqual(list(self.root.iterdir()), [path])
