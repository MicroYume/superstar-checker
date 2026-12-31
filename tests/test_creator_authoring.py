"""教师端任务的课程核验、导题交接和组卷复用，只读模拟账号。"""

import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from mcp.shared.memory import create_connected_server_and_client_session

from superstar_checker import cli, server
from superstar_checker.client import ChaoxingError
from superstar_checker.creator_authoring import prepare_authoring
from superstar_checker.practice import read_quiz


class AuthoringTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = Mock()
        self.course = {"name": "模拟教学课程", "course_id": "900", "classes": [{"name": "不应返回"}]}
        self.data = {"courses": [self.course], "complete": True}
        self.quiz = read_quiz(Path(__file__).parent / 'fixtures' / 'practice_quiz.json')
        for mock in (patch('superstar_checker.creator_authoring.list_created_courses', return_value=self.data),
                     patch.object(server, 'get_client', return_value=self.client),
                     patch('superstar_checker.client.ChaoxingClient', return_value=self.client)):
            mock.start()
            self.addCleanup(mock.stop)

    def prepare(self, action, **kwargs):
        return prepare_authoring(self.client, action, '模拟教学课程', **kwargs)

    def test_duplicate_missing_and_incomplete(self):
        with self.assertRaises(ChaoxingError):
            self.prepare('course')
        with self.assertRaises(ChaoxingError):
            self.prepare('chapter', title='复习', course_id='800')
        self.data['courses'].append(dict(self.course, course_id='901'))
        with self.assertRaises(ChaoxingError):
            self.prepare('chapter', title='复习')
        self.assertEqual(self.prepare('chapter', title='复习', course_id='901')['course']['course_id'], '901')
        self.data['courses'].pop()
        self.data['complete'] = False
        with self.assertRaises(ChaoxingError):
            self.prepare('chapter', title='复习')
        with self.assertRaises(ChaoxingError):
            prepare_authoring(self.client, 'course', '新课')
        self.data['complete'] = True
        new = prepare_authoring(self.client, 'course', '新课')
        self.assertEqual(new['course'], {'name': '新课'})
        self.assertEqual(new['status'], 'mobile_required')
        self.client.request.assert_not_called()

    def test_wrong_target_or_payload_never_starts_session(self):
        for action, args in [('chapter', {}), ('chapter', {'title': '一章', 'quiz': self.quiz}),
                             ('course', {'course_id': '900'}), ('import', {'folder': '无题'}),
                             ('homework', {'title': '作业', 'folder': '复习'}),
                             ('exam', {'title': '卷一', 'quiz': self.quiz}),
                             ('exam', {'title': '卷一', 'folder': '复习', 'quiz': self.quiz, 'expected_count': 4}),
                             ('exam', {'title': '卷一\n卷二', 'folder': '旧题', 'expected_count': 5}),
                             ('publish', {})]:
            with self.subTest(action=action), self.assertRaises(ChaoxingError):
                self.prepare(action, **args)
        self.client.ensure_login.assert_not_called()

    async def test_native_mcp_handoff_then_reuse_only(self):
        async with create_connected_server_and_client_session(server.mcp) as mcp:
            for action in ('import', 'homework', 'exam'):
                args = {'action': action, 'course_name': '模拟教学课程', 'folder': '复习', 'quiz': self.quiz.model_dump()}
                if action != 'import':
                    args['title'] = '卷一'
                reply = await mcp.call_tool('prepare_course_authoring', args)
                self.assertFalse(reply.isError)
                data = reply.structuredContent
                self.assertEqual(data['status'], 'browser_required')
                self.assertEqual(data['course'], {'name': '模拟教学课程', 'course_id': '900'})
                self.assertNotIn('html_path', data)
                self.assertIsNone(data['verified_count'])
                self.assertEqual(data['blank_counts'], {'4': 2})
                self.assertIn('1.【单选题】', data['import_text'])
                self.assertIn('答案：P；W', data['import_text'])
                self.assertEqual(data['expected_count'], 5)
            del args['quiz']
            args['expected_count'] = 5
            result = (await mcp.call_tool('prepare_course_authoring', args)).structuredContent
            self.assertNotIn('import_text', result)
            self.assertEqual(result['folder'], '复习')
            self.assertNotIn('智能导入', ''.join(result['browser_steps']))
            self.assertIn('试卷库', ''.join(result['browser_steps']))
            self.assertEqual(self.client.ensure_login.call_count, 4)

    def test_self_test_opens_existing_paper_without_import_or_creation(self):
        data = self.prepare('self_test', title='复习卷')
        self.assertNotIn('import_text', data)
        route = ''.join(data['browser_steps'])
        self.assertIn('模拟学生作答', route)
        self.assertNotIn('新建考试', route)
        self.assertNotIn('智能导入', route)
        for args in ({'quiz': self.quiz}, {'folder': '目录'}, {'expected_count': 5}):
            with self.assertRaises(ChaoxingError):
                self.prepare('self_test', title='复习卷', **args)

    def test_self_test_new_and_reused_questions(self):
        for args in ({'quiz': self.quiz}, {'expected_count': 5}):
            data = self.prepare('self_test', title='复习卷', folder='独立目录', **args)
            self.assertEqual(data['expected_count'], 5)
            route = ''.join(data['browser_steps'])
            self.assertEqual(route.count('智能导入'), int('quiz' in args))
            self.assertLess(route.index('新建考试'), route.index('模拟学生作答'))
            self.assertIn('发放次数', route)
            self.assertNotIn('新建作业', route)

    def test_cli_reuse_folder(self):
        argv = ['checker', 'prepare-authoring', 'homework', '模拟教学课程', '--title', '卷一',
                '--folder', '复习', '--expected-count', '5']
        output = io.StringIO()
        with patch.object(cli.sys, 'argv', argv), redirect_stdout(output):
            cli.main()
        result = json.loads(output.getvalue())
        self.assertEqual(result['expected_count'], 5)
        self.assertNotIn('import_text', result)
        self.assertIn('作业库', ''.join(result['browser_steps']))
