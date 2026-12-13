"""Issue #1：用合成作业和批阅记录复查公开入口，不连接学习通。"""

import io
import json
import os
import shutil
import subprocess
import sys
import unittest
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from superstar_checker import cli, mistakes, notice, question_html, question_pdf, server, work

URL = 'https://mooc1.chaoxing.com/work/view?workId=demo&answerId=second&courseId=12'
ARGS = ('12', '34', '56', 'demo', 'second')
LIST = f'<li data="{URL}"><b class="overHidden2">课堂作业</b><p class="status">已完成</p></li>'
RECORDS = '''<li data-work-answer-id="first"><span class="viewScore">99分</span></li>
<tr><td><a href="/view?workAnswerId=second">查看</a></td>
<td><span class="viewScore extra"><b>74.5</b> 分</span></td></tr>'''


def question(number, mark='', badge='（综合应用题）', extra=''):
    return f'''<div class="questionLi" data="q{number}"><div class="mark_name">
        <span class="colorShallow">{badge}</span><p class="qtContent">题干{number}</p></div>
        <div class="mark_score">{mark}</div>{extra}</div>'''


class ReviewTests(unittest.TestCase):
    def setUp(self):
        work.clear_caches()
        self.addCleanup(work.clear_caches)
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(TemporaryDirectory()))
        for module in (mistakes, question_html, question_pdf):
            stack.enter_context(patch.object(module, 'EXPORT_DIR', root))
        self.records = RECORDS
        self.detail = question(1, '满分 10 分，实得 6 分')
        self.page = question(1)
        self.client = Mock()
        self.client.follow.side_effect = self.follow
        stack.enter_context(patch.object(server, 'get_client', return_value=self.client))
        stack.enter_context(patch('superstar_checker.client.ChaoxingClient', return_value=self.client))

    def follow(self, url, **kwargs):
        routes = {'stucoursemiddle': '<input id="workEnc" value="example">', 'list': LIST,
                  'record-list': self.records, 'record-detail': self.detail, 'view': self.page}
        key = url.split('?')[0].rsplit('/', 1)[1]
        self.assertIn(key, routes)
        if key.startswith('record-'):
            self.assertEqual(kwargs['params']['workAnswerId'], 'second')
        return SimpleNamespace(status_code=200, text=routes[key], url=url)

    def command(self, *args):
        with patch.object(sys, 'argv', ['superstar-checker', *args]), redirect_stdout(io.StringIO()) as out:
            cli.main()
        return json.loads(out.getvalue())

    def test_text_label_with_no_invented_code(self):
        self.page = ''.join(question(n) for n in range(1, 14))
        self.page += question(14, badge='（单选题）') + question(15, extra='<input id="answertype15" value="3">')
        items = server.get_homework('demo', URL)['questions']
        self.assertEqual([(q['type'], q['type_name']) for q in items[:13]], [('', '综合应用题')] * 13)
        self.assertEqual([q['type_name'] for q in items[13:]], ['单选', '判断'])
        self.assertIn('综合应用题', server.diagnose_homework('demo')['report'])
        self.page = question(1, badge='（综合应用题，10.0分）')
        self.assertEqual(server.get_homework('demo', URL)['questions'][0]['type_name'], '综合应用题')
        self.page = question(1, badge='个人内容不应转发')
        self.assertNotIn('个人内容', server.diagnose_homework('demo')['report'])

    def test_attempt_is_scoped_to_current_answer(self):
        row = server.get_homeworks(*ARGS[:3])[0]
        self.assertEqual((row['status'], row['is_reviewed']), ('已完成', False))
        result = server.get_homework_score(*ARGS[:4])
        self.assertEqual(result['attempt_scores'], ['99', '74.5'])
        self.assertEqual((result['total_score'], result['total_score_source']), ('74.5', 'record-list'))
        self.assertEqual(result['work_answer_id'], 'second')
        self.assertEqual(result['list_status'], '已完成')
        self.assertTrue(result['is_reviewed'])
        self.assertEqual(result['review_source'], 'record-detail')
        self.assertEqual(result['questions'][0]['verdict'], 'partial')
        self.detail = '<span class="resultNum">72分</span>' + self.detail
        result = server.get_homework_score(*ARGS)
        self.assertEqual((result['total_score'], result['total_score_source']), ('72分', 'record-detail'))

    def test_unknown_attempt_and_question_score_never_supply_total(self):
        self.detail = question(1, '<span class="score">6分</span>')
        for records in ['<span class="viewScore">88分</span>', RECORDS.replace('second', 'other'),
                        RECORDS.replace('first', 'second'),
                        '<li data-answer-id="first"><a href="?answerId=second"><span class="viewScore">99分</span></a></li>',
                        '<li data-answer-id="second"><a href="?answerId=first"><span class="viewScore">99分</span></a></li>']:
            with self.subTest(records=records):
                self.records = records
                result = server.get_homework_score(*ARGS)
                self.assertEqual(result['total_score'], '')
                self.assertIsNone(result['total_score_source'])
                self.assertTrue(result['score_note'])

    def test_another_class_cannot_supply_attempt_or_title(self):
        server.get_homeworks(*ARGS[:3])
        self.client.follow.reset_mock()
        other = server.get_homework_score('12', 'other', '56', 'demo')
        self.assertIn('error', other)
        self.client.follow.assert_not_called()
        self.records += '<h2 class="mark_title">本班作业</h2>'
        result = server.export_mistakes('12', 'other', '56', 'demo', 'second')
        self.assertEqual(result['title'], '本班作业')

    def test_mismatched_record_detail_is_rejected(self):
        self.detail = '<input type="hidden" id="workAnswerId" value="first">' + self.detail
        for tool in (server.get_homework_score, server.export_mistakes):
            result = tool(*ARGS)
            self.assertIn('作答编号', result.get('error', ''))
            self.assertNotIn('markdown_path', result)
            self.assertNotIn('total_score', result)

    def test_specific_inactive_course_cli_includes_separate_homework_list(self):
        self.client.uid = 'test'
        course = dict(course_id=12, class_id=34, cpi='56', name='合成课程', active=False)
        row = dict(work_id='demo', title='必交作业', status='未交', deadline='', detail_url=URL)
        with (patch.object(work, 'list_courses', return_value=[course]),
              patch.object(notice, 'list_folders', return_value=[]),
              patch.object(notice, 'notice_page', return_value=([], '', '')),
              patch.object(work, 'quiz_chapters', return_value=[]),
              patch.object(work, 'list_homeworks', side_effect=[[row], []])):
            self.assertEqual(self.command('todos')['total_courses'], 0)
            result = self.command('todos', '--course-id', '12', '--class-id', '34')
            self.assertEqual(result['items'][0]['title'], '必交作业')
            self.assertEqual(result['items'][0]['sources'], ['作业栏'])

    def test_score_only_answers_and_missing_evidence(self):
        server.get_homeworks(*ARGS[:3])
        self.detail = ''.join(question(i, mark) for i, mark in enumerate([
            '满分 10 分，实得 0 分', '得分：6.5分 / 满分：10分', '满分 10 分，实得 10 分', '实得 6 分',
            '实得 14 分，满分 10 分', '满分10分 实得-2分', '满分0分 实得0分',
            '<i class="marking_dui"></i> 满分 10 分，实得 0 分'], 1))
        result = server.export_mistakes(*ARGS)
        self.assertEqual(result['counts'], {'wrong': 1, 'partial': 1, 'correct': 2, 'unknown': 4})
        self.assertEqual(result['title'], '课堂作业')
        self.assertIn('满分', result['unknown_reasons'][0]['reason'])
        self.assertEqual([x['number'] for x in result['unknown_reasons']], [4, 5, 6, 7])
        note = Path(result['markdown_path']).read_text('utf-8')
        self.assertIn('课堂作业', note)
        self.assertIn('题干1', note)
        self.assertIn('题干2', note)
        self.assertIn('部分得分', note)
        self.assertIn('6.5', note)
        for n in range(3, 9):
            self.assertNotIn(f'题干{n}', note)

    def test_badges_and_score_cells_do_not_read_student_text(self):
        self.detail = (question(1, '3.5分', '（综合应用题，5分）')
                       + question(2, '0 / 5') + question(3, '5分', '（综合应用题）',
                         '<span class="stuAnswerContent">满分 10 分</span>')
                       + question(4, '<i class="marking_dui"></i><i class="marking_cuo"></i> 0/5'))
        result = server.export_mistakes(*ARGS)
        self.assertEqual(result['counts'], {'wrong': 1, 'partial': 1, 'correct': 0, 'unknown': 2})
        self.detail = question(1, '实得 3 分')
        result = server.export_mistakes(*ARGS)
        self.assertIsNone(result['markdown_path'])
        self.assertIn('满分', result['unknown_reasons'][0]['reason'])

    def test_cli_view_score_and_export_from_fresh_process(self):
        result = self.command('homework-score', *ARGS[:4])
        self.assertEqual(result['total_score'], '74.5')
        work.clear_caches()
        self.page = '<h2 class="workTitle">合成作业</h2>' + self.page
        result = self.command('export-questions', URL, '--output', 'html')
        path = Path(result['html_path'])
        self.assertEqual(path.name, '合成作业.html')
        self.assertIn('综合应用题', path.read_text('utf-8'))
        self.assertTrue(result['read_only'])
        self.client.follow.assert_called_with(URL, headers=unittest.mock.ANY, allow_url=unittest.mock.ANY,
                                              max_bytes=unittest.mock.ANY)

    def test_cli_pdf_uses_original_question_numbers_and_requested_name(self):
        self.page = question(1) + question(2)
        result = self.command('export-questions', URL, '-o', 'pdf', '--start', '2', '--filename', '复习')
        path = Path(result['pdf_path'])
        self.assertEqual(path.name, '复习.pdf')
        self.assertEqual((result['from'], result['to'], result['count']), (2, 2, 1))
        self.assertTrue(path.read_bytes().startswith(b'%PDF'))
        self.assertNotIn('questions', result)

    @unittest.skipUnless(os.name == 'nt' and shutil.which('powershell.exe'), 'Windows PowerShell 5.1')
    def test_powershell_launcher_preserves_url(self):
        # status 不接受额外参数，argparse 回显完整链接后立即退出，尚未初始化会话。
        root = Path(__file__).resolve().parents[1]
        probe = 'https://example.invalid/view?workId=demo&probeClass=two&probeAnswer=three'
        with TemporaryDirectory() as folder:
            path = Path(folder)
            shutil.copyfile(root / 'superstar-checker.ps1', path / 'superstar-checker.ps1')
            (path / 'runtime').mkdir()
            shutil.copyfile(sys.executable, path / 'runtime' / 'python.exe')
            (path / 'runtime' / 'pyvenv.cfg').write_text(f'home = {sys.base_prefix}\n', encoding='utf-8')
            command = "$link = '" + probe + "'\n.\\superstar-checker.ps1 status $link\nexit $LASTEXITCODE"
            result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', command],
                                    cwd=path, capture_output=True, timeout=20,
                                    env={**os.environ, 'PYTHONPATH': str(root / 'src')})
            self.assertIn(b'unrecognized arguments: ' + probe.encode(), result.stderr)
            self.assertEqual(result.returncode, 2)
