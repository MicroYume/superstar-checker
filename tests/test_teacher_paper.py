"""只用合成页面，在 MCP 入口验证组卷、查重、模拟页及异常停写。"""

import unittest
from html import escape
from pathlib import Path
from unittest.mock import Mock, patch

import httpx
from mcp.shared.memory import create_connected_server_and_client_session

from superstar_checker import server
from superstar_checker.client import ChaoxingError
from superstar_checker.practice import read_quiz
from superstar_checker.teacher_paper_read import BROWSE, EXAM


def inputs(**values):
    return ''.join(f'<input id="{name}" value="{escape(str(value))}">' for name, value in values.items())


def page(content):
    return httpx.Response(200, text=content)


def reply(**payload):
    return httpx.Response(200, json=payload)


class PaperSite:
    actions = ['editSingleChoiceV2()', 'editMultipleChoiceV2()', 'editGapFillV2()', 'editTFNG()',
               'editSAQS(realEditSAQS)']
    endpoints = ['editPaperSingleChoiceV2', 'editPaperMultipleChoiceV2', 'editPaperBlankFillingV2',
                 'editPaperTrueFalseV2', 'editPaperAnswerV2']
    labels = ['单选', '多选', '填空', '判断', '简答']

    def __init__(self):
        self.client = Mock(uid='42')
        self.client.follow.side_effect = self.roster
        self.client.request.side_effect = self.request
        self.log = []
        self.title = None
        self.questions = []
        self.owner = '42'
        self.fail_at = ''
        self.wrong_editor = False
        self.duplicates = False
        self.empty_known = True
        self.failed_check = False
        self.practice_link = BROWSE + '?courseId=12&paperId=88&cpi=44&ut=t&newStyle=1'
        self.teacher_mode = 'true'
        self.practice_count = None
        self.other_class = False
        self.repeat_number = False
        self.score = 0
        self.published = 0
        self.classes = [dict(clazzId=33, clazzName='默认', clazzStudentCount=2)]
        self.search_misses = False
        self.root_prefix = []
        self.page_size = 10
        self.search_id = '88'
        self.repeat_page = False

    def roster(self, url, **kwargs):
        assert url.endswith('/mycourse/backclazzdata')
        course = dict(dtype='Course', roletype=1, name='模拟课程', id=12, cpi=44,
                      clazz=self.classes)
        return reply(result=1, hasMore=False, channelList=[dict(content=course)])

    def library(self, args):
        assert args['clazzid'] == '-1' and args['ut'] == 't' and args['courseid'] == '12'
        sw = args['sw']
        rows = [] if sw else self.root_prefix.copy()
        if self.title is not None and not (sw and self.search_misses):
            rows.append((self.search_id if sw else '88', self.title))
            if self.duplicates:
                rows.append(('89', self.title))
        start = 0 if self.repeat_page else args['start']
        result = ''
        for key, title in rows[start:start + self.page_size]:
            name = escape(title)
            result += f'''<ul class="dataBody_td" data="{key}" type="1" createruid="{self.owner}">
            <li class="paperType0"></li><li><a class="rename_title" title="{name}" id="paperTitle_{key}"
            onclick="paperLibLookPaper(0, {key}, '0')">{name}</a></li>
            <li class="dataBody_read">{len(self.questions)}</li><li class="dataBody_read">{self.score}.0</li>
            <li class="dataBody_down wid_bf_6">{self.published}</li></ul>'''
        if not result and self.empty_known:
            result = '<p class="nullPage">暂无数据</p>'
        meta = inputs(courseId=12, classId=-1, ut='t', cpi=44, pid=0, start=args['start'], status=0,
                      topicid=0, perspectiveType=0, size=self.page_size, sw=sw,
                      curPersonUid=42 if not self.other_class else 68)
        return page(f'''<form id="qform">{meta}</form><a onclick="chooseCreatePaperPop()">新建考试</a>
            <div id="chooseCreatePaperPop"><span class="grade_check" value="0"></span></div>
            <div class="paperlist"><div class="dataBody">{result}</div></div>''')

    def detail(self):
        meta = f'''<div class="lookTask"><h2 class="lookTit">{escape(self.title)}</h2>
        <div class="volumeLookDetails"><span class="colorBlue">{len(self.questions)}</span>
        <span class="colorBlue">{self.score}</span></div>
        <a href="{escape(self.practice_link)}"><i class="exam_simulate"></i>模拟学生作答</a>'''
        for typ, label in enumerate(self.labels):
            meta += '<div class="typeDiv">'
            for q in self.questions:
                if q['type'] != str(typ):
                    continue
                meta += (f'<div class="stem_con">1.<span class="colorShallow">({label}题，{q["score"]}分)</span>'
                         f'{q["content"]}</div>')
                if typ in (0, 1):
                    meta += '<div class="stem_answer">'
                    for letter in 'ABCDEFGH':
                        if letter in q:
                            meta += (f'<div class="choice_option"><span class="num_option">{letter}.</span>'
                                     f'<div class="answer_p">{q[letter]}</div></div>')
                    meta += '</div>'
                    answer = '<div class="answer_tit"><p>' + q['defAnswer'].replace(',', '') + '</p></div>'
                elif typ == 2:
                    blanks = ''.join(f'<div class="ans-wid-cRight">{v}</div>' for v in q['answer'].split('★'))
                    answer = f'<div class="tk_answer_row">{blanks}</div>'
                elif typ == 3:
                    answer = '<div class="answer_tit"><p>' + {'true': '对', 'false': '错'}[q['answer']] + '</p></div>'
                else:
                    answer = f'<div class="answer_tit"><div class="ans-wid-cRight">{q["answer"]}</div></div>'
                meta += (f'<div class="answerDiv">{answer}<div class="complete_bom">'
                         f'<span class="wid70_sp">答案解析：</span><div class="p_764">{q["answerAnalysis"]}</div></div></div>')
            meta += '</div>'
        return page(meta + '</div>')

    def request(self, method, url, **kw):
        assert kw['expected_uid'] == '42' and kw['max_bytes'] > 0 and 0 < kw['timeout'] <= 30
        assert url.startswith(EXAM) or url == BROWSE
        path = url.removeprefix(EXAM)
        args = kw['data'] if method == 'POST' else kw['params']
        self.log.append((path, args.copy()))
        if self.fail_at == path:
            raise ChaoxingError('PRIVATE')
        if path == 'paperlist':
            return self.library(args)
        if path == 'createAnEmptyPaper':
            assert method == 'GET' and args == dict(courseid='12', clazzid='-1', pid=0, parallelpaper=0)
            return reply(paperId=88)
        if path == 'create-exampaper':
            meta = inputs(courseid=12, clazzid=-1, cpi=44, ut='t', paperid=89 if self.wrong_editor else 88,
                          questionGroup=0, groupMode=0, isGroupPaper='false', qbanksystem=0, isOpen=1,
                          examPaperTitle='新建试卷', maxPaperTitleLength=50)
            buttons = ''.join(f'<span value="{t}" systemtype="1"></span>' for t in range(5))
            return page(meta + '<i id="totalQuestionNum">0</i><a class="completeBtn" onclick="saveFinish()"></a>'
                        f'<div class="singleTypeButton">{buttons}</div>')
        if path == 'update-exampaper-title':
            assert method == 'POST' and args['paperid'] == '88'
            self.title = args['title']
            return reply(status=True)
        if path == 'add-empty-paperquestion':
            assert method == 'POST' and args['paperid'] == '88'
            return reply(status=True, data=dict(paperLibraryRelationId=50 + int(args['qtype']),
                                                 paperQuestionId=100 if self.repeat_number else 100 + len(self.questions)))
        if path == 'toHandAddPaperQuestion':
            typ = args['qtype']
            return page(inputs(questiontype=typ, difficulty='0.8') + '<textarea id="content"></textarea>'
                        '<textarea id="answerAnalysis"></textarea><select id="easy"><option value="0" selected></option></select>'
                        f'<a class="savebtn" onclick="{self.actions[int(typ)]};"></a>')
        if path in self.endpoints:
            assert method == 'POST' and args['paperid'] == '88' and self.endpoints[int(args['type'])] == path
            self.questions.append(args.copy())
            self.score += args['score']
            return reply(paperQuestionId=args['questionId'], score=0)
        if path == 'check-question-answer':
            assert args['checkType'] == 0 and args['paperid'] == '88'
            return reply(status=not self.failed_check)
        if path == 'lookpaper':
            assert args['paperid'] == '88'
            return self.detail()
        if path == BROWSE:
            assert method == 'GET' and args == dict(courseId='12', paperId='88', cpi='44', ut='t', newStyle='1')
            count = self.practice_count or len(self.questions)
            return page(inputs(courseId=12, paperId=88, teacherBrowseMode=self.teacher_mode)
                        + f'<div class="FullfanyaMarking"><div class="mark_info">题量: {count} 满分: {self.score}.0</div>'
                        '<form id="submitTest"></form><a onclick="topreview();"></a><ul class="topicNumber_list">'
                        + '<li></li>' * count + '</ul></div>')
        raise AssertionError('意外调用，禁止发放、交卷或发往其他地址')

    def calls(self, path):
        return [data for name, data in self.log if name == path]


class PaperMcpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.site = PaperSite()
        client = patch.object(server, 'get_client', return_value=self.site.client)
        client.start()
        self.addCleanup(client.stop)
        self.quiz = read_quiz(Path(__file__).parent / 'fixtures' / 'practice_quiz.json').model_dump()
        self.quiz['title'] = '新练习'
        self.quiz['questions'][0]['stem'] = '设 x < 5 且 x > 0，\n请选择。'
        self.quiz['questions'][2]['answer'] = 'false'

    async def call(self, tool, **kw):
        async with create_connected_server_and_client_session(server.mcp) as session:
            result = await session.call_tool(tool, dict(course_name='模拟课程', **kw))
        self.assertFalse(result.isError)
        for private in ('PRIVATE', 'https://', '评分点', 'answerAnalysis', 'x &lt;', 'x < 5'):
            self.assertNotIn(private, result.content[0].text)
        return result.structuredContent

    async def create(self, confirm=True, **kwargs):
        return await self.call('create_exam_paper', quiz=self.quiz, confirm=confirm, **kwargs)

    async def read(self):
        return await self.call('get_teacher_paper', title='新练习', check_practice=True)

    async def test_preview_then_save_and_practice(self):
        self.assertFalse((await self.read())['found'])
        preview = await self.create(False)
        self.assertEqual((preview['status'], preview['score']), ('preview', 25))
        self.assertEqual({p for p, _ in self.site.log}, {'paperlist'})
        saved = await self.create(points_per_question=20)
        self.assertEqual(saved['status'], 'saved', saved)
        self.assertEqual((saved['verified_count'], saved['score'], saved['publish_count']), (5, 100, 0))
        self.assertEqual(self.site.questions[1]['defAnswer'], 'A,B')
        self.assertIn('★', self.site.questions[3]['answer'])
        self.assertIn('x &lt;', self.site.questions[0]['content'])
        self.assertTrue(saved['practice_ready'])
        self.assertTrue((await self.read())['paper']['practice_ready'])
        self.assertEqual((await self.create(points_per_question=20))['status'], 'already_exists')
        self.assertEqual(len(self.site.calls('createAnEmptyPaper')), 1)

    def test_imported_paper_checked_before_rename(self):
        from superstar_checker.practice import PracticeQuiz
        from superstar_checker.smart_content import Batch
        from superstar_checker.smart_tools import _name_new
        from superstar_checker.teacher_paper_read import PaperLibrary
        batch = Batch(PracticeQuiz.model_validate(self.quiz), [])
        self.site.title = '新建试卷'
        self.site.questions = [{}] * 5
        api = PaperLibrary(self.site.client, '模拟课程')
        for attr, value in [('owner', '51'), ('published', 1), ('score', 50), ('questions', [{}])]:
            self.site.score = 25
            with self.subTest(attr=attr), patch.object(self.site, attr, value), self.assertRaises(ChaoxingError):
                _name_new(api, 'paper', {'paperId': '88'}, set(), batch)
            self.assertFalse(self.site.calls('update-exampaper-title'))
        row = _name_new(api, 'paper', {'paperId': '88'}, set(), batch)
        self.assertEqual((row['title'], row['publish_count']), ('新练习', 0))
        self.assertEqual(len(self.site.calls('update-exampaper-title')), 1)

    async def test_delayed_search_reads_root_and_prevents_recreation(self):
        self.site.search_misses = True
        self.site.classes = []
        self.site.page_size = 2
        self.site.root_prefix = [('60', '第一张'), ('61', '第二张')]
        result = await self.create()
        self.assertEqual(result['status'], 'saved', result)
        self.assertTrue(result['verified'] and result['practice_ready'])
        self.assertTrue((await self.read())['found'])
        self.assertEqual((await self.create())['status'], 'already_exists')
        self.assertEqual(len(self.site.calls('createAnEmptyPaper')), 1)
        self.assertIn(2, [row['start'] for row in self.site.calls('paperlist') if not row['sw']])

    async def test_duplicate_across_views_or_repeated_page_blocks_creation(self):
        self.site.title = self.quiz['title']
        self.site.search_id = '90'
        self.assertIn('error', await self.create())
        self.site.title = None
        self.site.root_prefix = [('60', '第一张'), ('61', '第二张')]
        self.site.page_size = 2
        self.site.repeat_page = True
        self.assertIn('error', await self.create())
        self.assertFalse(self.site.calls('createAnEmptyPaper'))
        self.assertFalse(self.site.calls('lookpaper'))

    async def test_nonzero_publication_count_not_reported_as_saved(self):
        self.site.published = 1
        result = await self.create()
        self.assertEqual((result['status'], result['publish_count']), ('mismatch', 1))
        self.assertEqual((await self.create())['status'], 'already_exists')
        self.assertEqual(len(self.site.calls('createAnEmptyPaper')), 1)

    async def test_practice_outage_does_not_undo_verified_paper(self):
        self.site.fail_at = BROWSE
        result = await self.create()
        self.assertEqual((result['status'], result['verified'], result['practice_ready']), ('saved', True, False))
        self.assertTrue(result['practice_note'])
        self.assertNotIn('practice_entry', result)
        self.site.fail_at = ''
        self.assertTrue((await self.read())['paper']['practice_ready'])
        self.assertEqual(len(self.site.calls('createAnEmptyPaper')), 1)

    async def test_query_without_practice_never_opens_detail_or_simulation(self):
        self.site.title = self.quiz['title']
        result = await self.call('get_teacher_paper', title=self.site.title)
        self.assertTrue(result['found'])
        self.assertNotIn('practice_ready', result['paper'])
        self.assertEqual({p for p, _ in self.site.log}, {'paperlist'})

    async def test_grouped_match_and_mismatches(self):
        qs = self.quiz['questions']
        qs.append(dict(qs[0], stem='第二道单选题'))
        result = await self.create()
        self.assertTrue(result['verified'], result)
        self.assertEqual(self.site.calls('add-empty-paperquestion')[-1]['relationid'], '50')
        for idx, key in enumerate(['A', 'defAnswer', 'answer', 'answerAnalysis', 'score', 'content']):
            self.site.questions[idx][key] = {'score': '3', 'answer': 'true'}.get(key, '改动')
        check = await self.create(False)
        self.assertEqual(check['unmatched_numbers'], [1, 2, 3, 4, 5, 6])
        self.assertFalse(check['verified'])
        self.assertEqual(len(self.site.calls('add-empty-paperquestion')), 6)

    async def test_input_rejected_before_allocating(self):
        for points in [0, 101]:
            self.assertIn('error', await self.create(points_per_question=points))
        self.quiz['questions'][3]['answer'][0] = '甲★乙'
        self.assertIn('error', await self.create())
        self.assertFalse(self.site.log)

    async def test_ambiguous_missing_or_wrong_course(self):
        self.site.empty_known = False
        self.assertIn('error', await self.create())
        self.site.title = self.quiz['title']
        self.site.duplicates = True
        self.assertIn('error', await self.create())
        self.site.duplicates = False
        self.site.owner = '99'
        self.assertIn('error', await self.create())
        self.site.owner = '42'
        self.site.other_class = True
        self.assertIn('error', await self.create())
        self.assertFalse(self.site.calls('createAnEmptyPaper'))

    async def test_wrong_new_paper_never_renamed(self):
        self.site.wrong_editor = True
        result = await self.create()
        self.assertEqual(result['status'], 'unverified')
        self.assertFalse(self.site.calls('update-exampaper-title'))

    async def test_interrupted_save_never_repeated(self):
        self.site.fail_at = self.site.endpoints[1]
        result = await self.create()
        self.assertEqual((result['status'], result['saved_questions']), ('unverified', 1))
        self.assertEqual(len(self.site.calls(self.site.fail_at)), 1)
        self.assertFalse(self.site.calls('check-question-answer'))
        self.assertEqual((await self.read())['paper']['count'], 1)

    async def test_duplicate_question_id_stops_writes(self):
        self.site.repeat_number = True
        self.assertEqual((await self.create())['status'], 'unverified')
        self.assertEqual(len(self.site.questions), 1)

    async def test_rejected_check_is_not_success(self):
        self.site.failed_check = True
        self.assertEqual((await self.create())['status'], 'unverified')
        self.assertFalse(self.site.calls(BROWSE))

    async def test_practice_rejects_other_host_paper_and_extra_query(self):
        self.site.title = '新练习'
        self.site.questions = [dict(type='3', score=5, content='模拟', answer='true', answerAnalysis='模拟')]
        link = self.site.practice_link
        for forged in [link.replace('mooc1.', 'other.'), link.replace('paperId=88', 'paperId=80'),
                       link + '&extra=1', link.replace('ut=t', 'ut=s'), link.replace('-browse', '')]:
            self.site.practice_link = forged
            result = await self.read()
            self.assertFalse(result['paper']['practice_ready'])
        self.assertFalse(self.site.calls(BROWSE))

    async def test_real_student_page_or_wrong_count_is_not_practice(self):
        self.site.teacher_mode = 'false'
        result = await self.create()
        self.assertTrue(result['verified'])
        self.assertFalse(result['practice_ready'])
        self.site.teacher_mode = 'true'
        self.site.practice_count = 8
        self.assertFalse((await self.read())['paper']['practice_ready'])
        self.site.fail_at = BROWSE
        self.assertFalse((await self.read())['paper']['practice_ready'])
