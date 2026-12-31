"""教师端 MCP 合成表单集成测试，禁用真实会话。"""

import json
import unittest
from html import escape
from pathlib import Path
from unittest.mock import Mock, patch

import httpx
from mcp.shared.memory import create_connected_server_and_client_session

from superstar_checker import server
from superstar_checker.client import ChaoxingError
from superstar_checker.practice import read_quiz
from superstar_checker.teacher import BASE
from superstar_checker.teacher_homework import TYPES

WID = 'a' * 32
FIXTURE = Path(__file__).parent / 'fixtures' / 'practice_quiz.json'


def page(text):
    return httpx.Response(200, text=text)


def reply(**values):
    return httpx.Response(200, json=values)


def inputs(**values):
    return ''.join(f'<input id="{key}" name="{key}" value="{escape(str(value))}">' for key, value in values.items())


class FakeTeacher:
    def __init__(self):
        self.client = Mock(uid='42')
        self.client.follow.side_effect = self.roster
        self.client.request.side_effect = self.request
        self.history = []
        self.answers = {}
        self.new_class = self.saved = self.published = False
        self.join = self.discard_publish = False
        self.count = 0
        self.fail_at = ''
        self.ctx = dict(courseid=12, clazzid=33, cpi=44)

    def roster(self, url, **kw):
        assert url.endswith('/mycourse/backclazzdata')
        classes = [dict(clazzId=33, clazzName='原班', clazzStudentCount=2)]
        if self.new_class:
            classes.append(dict(clazzId=55, clazzName='空班', clazzStudentCount=self.count))
        channel = dict(content=dict(dtype='Course', roletype=1, name='自测', id=12, cpi=44, clazz=classes))
        return reply(result=1, hasMore=False, channelList=[channel])

    def request(self, method, url, **kw):
        assert url.startswith(BASE + '/') and kw['expected_uid'] == '42'
        assert kw['max_bytes'] > 0 and 0 < kw['timeout'] <= 30
        path = url[len(BASE):]
        data = kw['data'] if method == 'POST' else kw['params'] or {}
        self.history.append((path, data.copy()))
        if path == self.fail_at:
            raise ChaoxingError('mock network failure with PRIVATE')
        if path == '/tcm/clazz-manage':
            return page(inputs(courseState=0) + '<li id="newcreateclazz">手动新建</li>')
        if path == '/tcm/create-clazz':
            assert data['newClazzName'] == '空班' and data['courseid'] == '12'
            self.new_class = True
            return reply(status=True, clazzId=55)
        if path == '/work/library':
            text = inputs(**self.ctx, directoryid=0, totalPage=1) + '<li onclick="creatWork();"></li>'
            if self.saved:
                text += (f'<ul class="lib-td" data="{WID}" data-can-edit="true">'
                         '<a class="rename_title" title="练习"></a><a onclick="checkQuestion();"></a>'
                         f'<li class="dataHead_questionNum">{len(self.answers) or 5}</li>'
                         '<li class="dataHead_score">100</li></ul>')
            return page(text)
        if path == '/work/goToWorkEditor':
            text = inputs(**self.ctx, directoryid=0, fromChapter=0, grading=0, questionGroup=0,
                          title='练习', workid=data['workid'], enc='PRIVATE')
            buttons = ''.join(f'<span class="addQuestionBtn" value="{t}" systemtype="1"></span>'
                              for t in TYPES.values())
            grouped = {}
            for key, q in self.answers.items():
                grouped.setdefault(q['type'], []).append(f'<li id="{key}"></li>')
            groups = ''.join(f'<div class="catalogDiv"><input name="qTypeValue" value="{typ}">'
                             f'{"".join(items)}</div>' for typ, items in grouped.items())
            return page(f'<form id="workForm">{text}</form><a onclick="saveWork(0);"></a>{buttons}'
                        f'<div id="questionList">{groups}</div>')
        if path == '/work/questionInit':
            assert data['workid'] == (WID if self.answers else '')
            return reply(status=True, workid=WID, relationid=7 + int(data['originType']),
                         questionid=100 + len(self.answers))
        if path == '/work/viewLibraryRelationQuestionDetail':
            if data.get('newCreate'):
                return page('<textarea id="content"></textarea><textarea id="answerAnalysis"></textarea>')
            q = self.answers[data['questionid']]
            text = ''.join(f'<textarea name="{k}" id="xuan{k}">{escape(q[k])}</textarea>'
                           for k in ('content', 'answerAnalysis', 'answer', 'A', 'B', 'C', 'D', '1', '2') if k in q)
            for letter in 'ABCD':
                if letter in q:
                    flag = 'checked' if letter in q['defAnswer'] else ''
                    text += f'<input name="defAnswer" value="{letter}" {flag}>'
            if q['type'] == '3':
                text += f'<a class="check_answer" onclick="checkTrueFalse({q["answerForTF"]});"></a>'
            return page(text.replace('id="xuancontent"', '').replace('id="xuananswerAnalysis"', ''))
        if path == '/work/toEditWorkQuestion':
            assert data['enc'] == 'PRIVATE' and data['workid'] == WID
            self.answers[data['questionid']] = data.copy()
            return reply(success=True, questionid=data['questionid'], workLibraryid=WID)
        if path == '/work/check/question':
            if self.join:
                self.count = 1
            return reply(status=1)
        if path == '/work/save-work':
            assert data['workStatus'] == 0
            self.saved = True
            return reply(status=True)
        if path == '/work/library/setting':
            state = '1' if self.published else '-1'
            return page(inputs(courseid=12, cpi=44, workLibraryid=WID, questionCount=5,
                               startTime='2026-12-30 18:00:00') + '<a onclick="checkQuestion();"></a>'
                        '<a class="classData" data="33" title="原班" pubstatus="-1"></a>'
                        f'<a class="classData" data="55" title="空班" pubstatus="{state}"></a>')
        if path == '/work/library/publish':
            assert json.loads(data['publishObj']) == [{'classid': 55, 'publishType': 0}]
            assert method == 'POST' and not self.count and data['endNoticeTime'] == 0
            self.published = not self.discard_publish
            return reply(status=True)
        raise AssertionError(path)

    def calls(self, path):
        return [data for url, data in self.history if url == path]


class TeacherMcp(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.site = FakeTeacher()
        client = patch.object(server, 'get_client', return_value=self.site.client)
        client.start()
        self.addCleanup(client.stop)
        self.quiz = read_quiz(FIXTURE).model_dump()
        self.quiz['title'] = '练习'
        self.args = dict(course_name='自测', title='练习', work_id=WID, class_id='55',
                         class_name='空班', expected_count=5)

    async def call(self, tool, **kw):
        async with create_connected_server_and_client_session(server.mcp) as session:
            result = await session.call_tool(tool, kw)
        self.assertFalse(result.isError, result.content)
        self.assertNotIn('PRIVATE', result.content[0].text)
        return result.structuredContent

    async def test_new_courses_are_mobile_only(self):
        async with create_connected_server_and_client_session(server.mcp) as session:
            tools = {tool.name for tool in (await session.list_tools()).tools}
        self.assertNotIn('create_course', tools)
        self.assertIn('create_course_class', tools)
        result = await self.call('prepare_course_authoring', action='course', course_name='新课')
        self.assertEqual(result['status'], 'mobile_required')
        self.assertIn('手机学习通', result['message'])
        self.assertEqual(result['browser_steps'], [])
        self.site.client.request.assert_not_called()

    async def test_create_class(self):
        args = dict(course_name='自测', class_name='空班')
        self.assertEqual((await self.call('create_course_class', **args))['status'], 'preview')
        result = await self.call('create_course_class', **args, confirm=True)
        self.assertTrue(result['empty'] and result['verified'])
        self.assertIn('error', await self.call('create_course_class', **args, confirm=True))
        self.assertEqual(len(self.site.calls('/tcm/create-clazz')), 1)

    async def test_write_read_duplicate_and_mismatch(self):
        args = dict(course_name='自测', quiz=self.quiz)
        self.assertEqual((await self.call('create_homework', **args))['status'], 'preview')
        self.assertFalse(self.site.answers)
        result = await self.call('create_homework', **args, confirm=True)
        self.assertEqual(result['status'], 'saved', result)
        self.assertEqual(result['verified_count'], 5)
        self.assertIn('★', self.site.answers['103']['wrapAnswer'])
        self.assertEqual(self.site.answers['101']['defAnswer'], ['A', 'B'])
        self.site.answers['100']['defAnswer'] = ['C']
        self.site.answers['101']['answerAnalysis'] = '错'
        duplicate = await self.call('create_homework', **args, confirm=True)
        self.assertEqual(duplicate['status'], 'already_exists')
        self.assertEqual(duplicate['unmatched_numbers'], [1, 2])
        self.assertFalse(duplicate['verified'])
        self.assertEqual(len(self.site.calls('/work/questionInit')), 5)
        self.assertFalse(self.site.calls('/work/library/publish'))

    async def test_grouped_questions_reuse_relation_and_match_input_order(self):
        single, _, judgment, *_ = self.quiz['questions']
        other = dict(single, stem='串联电阻的总电流是多少？', answer='A')
        self.quiz['questions'] = [single, judgment, other]
        args = dict(course_name='自测', quiz=self.quiz)
        result = await self.call('create_homework', **args, confirm=True)
        self.assertTrue(result['verified'], result)
        self.assertEqual(result['verified_count'], 3)
        self.assertEqual(result['platform_positions'], [1, 3, 2])
        self.assertEqual([r['relationid'] for r in self.site.calls('/work/questionInit')], [0, 0, '7'])
        self.site.answers['102']['defAnswer'] = ['D']
        check = await self.call('create_homework', **args, confirm=False)
        self.assertEqual(check['unmatched_numbers'], [3])
        self.assertEqual(len(self.site.calls('/work/save-work')), 1)

    async def test_interrupted_write_stops(self):
        self.site.fail_at = '/work/toEditWorkQuestion'
        result = await self.call('create_homework', course_name='自测', quiz=self.quiz, confirm=True)
        self.assertEqual(result['status'], 'unverified')
        self.assertEqual(len(self.site.calls(self.site.fail_at)), 1)
        self.assertFalse(self.site.calls('/work/save-work'))

    async def test_publish_guard(self):
        self.site.saved = self.site.new_class = True
        for override in (dict(class_id='33', class_name='原班'), dict(class_id='9'), dict(expected_count=4),
                         dict(work_id='b'*32), dict(class_name='原班'), dict(end_time='2026-12-29 00:00:00')):
            result = await self.call('publish_homework', **dict(self.args, **override), confirm=True)
            self.assertIn('error', result)
        self.site.count = None
        self.assertIn('error', await self.call('publish_homework', **self.args, confirm=True))
        self.site.count = 0
        self.site.join = True
        self.assertIn('error', await self.call('publish_homework', **self.args, confirm=True))
        self.assertFalse(self.site.calls('/work/library/publish'))

    async def test_publication_verified_once(self):
        self.site.saved = self.site.new_class = True
        self.assertEqual((await self.call('publish_homework', **self.args))['status'], 'preview')
        self.assertFalse(self.site.published)
        result = await self.call('publish_homework', **self.args, confirm=True)
        self.assertTrue(result['verified'] and result['published'])
        self.assertEqual((await self.call('publish_homework', **self.args, confirm=True))['status'], 'already_published')
        self.assertEqual(len(self.site.calls('/work/library/publish')), 1)
        row = await self.call('get_teacher_homework', course_name='自测', title='练习', include_publication=True)
        self.assertEqual([g['published'] for g in row['homework']['classes']], [False, True])

    async def test_success_reply_without_readback_is_not_success(self):
        self.site.saved = self.site.new_class = self.site.discard_publish = True
        result = await self.call('publish_homework', **self.args, confirm=True)
        self.assertEqual(result['status'], 'unverified')
        self.assertFalse(result['verified'])
        self.assertEqual(len(self.site.calls('/work/library/publish')), 1)
