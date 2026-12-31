"""离线题库的校验、HTML 安全、CLI 重建及 MCP 调用。"""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from bs4 import BeautifulSoup
from mcp.shared.memory import create_connected_server_and_client_session

from superstar_checker import cli, server, session_store
from superstar_checker.practice import PracticeQuiz, read_quiz, write_quiz


QUESTIONS = [
    {"type": "单选", "stem": "1 + 1 = ?", "choices": ["2", "3"], "answer": "A", "explanation": "相加得 2。"},
    {"type": "多选", "stem": "选偶数", "choices": ["2", "3", "4"], "answer": "ca", "explanation": "2 和 4。"},
    {"type": "判断", "stem": "零是奇数。", "answer": "false", "explanation": "零能被 2 整除。"},
    {"type": "填空", "stem": "2 + 2 = ___，3 + 3 = ___", "answer": ["4", "6"], "explanation": "分别相加。"},
    {"type": "简答", "stem": "什么是偶数？", "answer": "能被 2 整除的整数。", "explanation": "例如 0、2、4。"},
]


class PracticeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for target in (patch.object(session_store, 'STORE_DIR', self.root),
                       patch.object(session_store, 'load', side_effect=AssertionError("不应读取会话")),
                       patch.object(server, 'get_client', side_effect=AssertionError("不应联网"))):
            target.start()
            self.addCleanup(target.stop)

    async def test_create_quiz_via_mcp_then_rebuild_from_cli(self):
        async with create_connected_server_and_client_session(server.mcp) as mcp:
            res = await mcp.call_tool("create_practice_quiz", {"quiz": {"title": "小测", "questions": QUESTIONS}})
        self.assertFalse(res.isError, res.content)
        result = res.structuredContent
        self.assertEqual(result["count"], 5)
        self.assertNotIn("能被 2 整除", res.content[0].text)
        source = result["json_path"]
        quiz = read_quiz(source)
        self.assertEqual(quiz.questions[1].answer, "AC")
        page = BeautifulSoup(Path(result["html_path"]).read_text("utf-8"), "html.parser")
        self.assertEqual([x["data-key"] for x in page.select("article")], ["A", "AC", "B", "", ""])
        self.assertEqual(len(page.select('input[type=text]')), 2)
        self.assertEqual(len(page.select('aside[hidden]')), 5)
        self.assertEqual(len(page.select('textarea')), 1)
        out = io.StringIO()
        with patch.object(cli.sys, 'argv', ['checker', 'practice-quiz', source]), redirect_stdout(out):
            cli.main()
        second = json.loads(out.getvalue())
        self.assertNotEqual(second['json_path'], source)
        self.assertEqual(read_quiz(second['json_path']), quiz)

    async def test_offline_mcp_asks_before_dropping_or_keeping_duplicates(self):
        quiz = {'title': '重复题', 'questions': [QUESTIONS[0], QUESTIONS[0]]}
        async with create_connected_server_and_client_session(server.mcp) as mcp:
            for tool in ('create_practice_quiz', 'export_question_import'):
                res = await mcp.call_tool(tool, {'quiz': quiz})
                self.assertEqual(res.structuredContent['question'], '有重复的题，是否要保留？')
                self.assertFalse(list(self.root.iterdir()))
            for keep, count in ((True, 2), (False, 1)):
                res = await mcp.call_tool('create_practice_quiz', {'quiz': quiz, 'keep_duplicates': keep})
                self.assertEqual(res.structuredContent['count'], count)

    def test_unsafe_text_never_becomes_markup_or_a_path(self):
        bad = '</title><script>alert(1)</script><img src="x">'
        question = dict(QUESTIONS[0], stem=bad, choices=[bad, "B"], explanation=bad)
        result = write_quiz(PracticeQuiz(title="../../" + bad, questions=[question]))
        html = Path(result['html_path'])
        self.assertEqual(html.parent.parent, self.root / 'exports' / 'practice')
        page = BeautifulSoup(html.read_text('utf-8'), 'html.parser')
        self.assertEqual(page.h2.text, bad)
        self.assertFalse(page.select('img,iframe,form,script[src]'))
        self.assertEqual(len(page.select('script')), 1)
        csp = page.select_one('meta[http-equiv]')['content']
        self.assertIn('nonce-' + page.script['nonce'], csp)
        self.assertIn("default-src 'none'", csp)

    def test_demo_question_bank_covers_the_five_supported_types(self):
        quiz = read_quiz(Path(__file__).parent / 'fixtures' / 'practice_quiz.json')
        self.assertEqual([q.type for q in quiz.questions], ["单选", "多选", "判断", "填空", "简答"])
        result = write_quiz(quiz)
        self.assertEqual(quiz, read_quiz(result['json_path']))

    def test_malformed_questions_rejected(self):
        examples = [(0, dict(answer="C")), (0, dict(answer="AB")), (0, dict(choices=["2", "2"])),
                    (1, dict(answer="AA")), (1, dict(answer="B")), (2, dict(answer="对")),
                    (2, dict(choices=["是", "否"])), (3, dict(answer=["4"])), (3, dict(answer="4|6")),
                    (4, dict(answer=["一般"])), (4, dict(stem=" ")), (4, dict(explanation="")),
                    (4, dict(work_id="123"))]
        for index, changes in examples:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                PracticeQuiz(title="一", questions=[dict(QUESTIONS[index], **changes)])
        self.assertEqual(len(PracticeQuiz(title='保留原题', questions=QUESTIONS * 2).questions), 10)
        for questions in ([], QUESTIONS * 11):
            with self.assertRaises(ValueError):
                PracticeQuiz(title="一", questions=questions)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_cli_fails_cleanly_on_bad_json_or_oversize(self):
        path = self.root / '卷.json'
        for data in (b'{', b' ' * (2 * 1024 * 1024 + 1)):
            path.write_bytes(data)
            err = io.StringIO()
            with patch.object(cli.sys, 'argv', ['checker', 'practice-quiz', str(path)]), \
                    redirect_stderr(err), self.assertRaises(SystemExit) as status:
                cli.main()
            self.assertEqual(status.exception.code, 1)
            self.assertIn('练习卷生成失败', err.getvalue())
            self.assertEqual(list(self.root.iterdir()), [path])

    def test_partial_output_removed_on_failure(self):
        original_open = Path.open

        def fail_html(path, *args, **kwargs):
            if path.suffix == '.html':
                raise OSError('写入失败')
            return original_open(path, *args, **kwargs)

        with patch.object(Path, 'open', fail_html), self.assertRaises(OSError):
            write_quiz(PracticeQuiz(title='练习', questions=QUESTIONS))
        self.assertEqual(list((self.root / 'exports' / 'practice').iterdir()), [])
