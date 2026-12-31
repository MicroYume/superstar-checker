"""学习通原生智能导入的模拟表单、MCP 调度、逐字段回读和中断保护。"""

import io
import json
import unittest
from unittest.mock import Mock, patch

import httpx
from bs4 import BeautifulSoup
from mcp.shared.memory import create_connected_server_and_client_session
from PIL import Image

from superstar_checker import server
from superstar_checker.client import ChaoxingError
from superstar_checker.practice import PracticeQuiz
from superstar_checker.smart_bank import _bank_question
from superstar_checker.smart_content import Batch, read_images
from superstar_checker.smart_platform import BANK, IMPORT, SMART, SQP, _ready_rows, payload
from superstar_checker.smart_tools import _name_new


QUESTION = dict(type='单选', stem='哪项是质量单位？', choices=['千克', '秒'], answer='A', explanation='秒是时间单位。')
QUIZ = dict(title='物理', questions=[QUESTION])
ROW = dict(type='QuestionChoice', typeAlias='单选题', content='哪项是质量单位?', answer=['A'],
           options=[{'name': 'A', 'value': '千克'}, {'name': 'B', 'value': '秒'}], answerKey='秒是时间单位。')


def page(text):
    return httpx.Response(200, text=text)


def values(**kw):
    return ''.join(f'<input id="{k}" value="{v}">' for k, v in kw.items())


def reply(**kw):
    return httpx.Response(200, json=kw)


class Bank:
    def __init__(self):
        self.client = Mock(uid='11')
        course = dict(dtype='Course', roletype=1, name='模拟课程', id=12, cpi=44, clazz=[])
        self.client.follow.return_value = reply(result=1, hasMore=False, channelList=[dict(content=course)])
        self.client.request.side_effect = self.request
        self.log = []
        self.directory = False
        self.imported = []
        self.row = ROW.copy()
        self.fail = False
        self.mismatch = False
        self.host = IMPORT
        self.delayed = False
        self.count = 0

    def request(self, method, url, **kw):
        self.log.append(url)
        assert kw['expected_uid'] == '11' and 0 < kw['timeout'] < 60 and kw['max_bytes'] <= 6*1024**2
        data = kw.get('data') or kw.get('params')
        if url == BANK + 'directory-relation':
            dirs = [dict(courseId=12, dirName='物理', id=88, pid=0)] if self.directory else []
            return reply(directorysMap={'0': dirs})
        if url == SMART:
            return page(values(courseid=12, cpi=44, moocImportExportUrl=self.host, paperLibraryId=0, workLibraryId='',
                               groupId=0, importDirId='', initStatus='', pMessage='', microTopicId=0,
                               createWorkLibrary='false', createPaperLibrary='false', importQuestionEnc='PRIVATE') +
                        '<a onclick="app.reparse()"></a><a onclick="confirmImport()"></a>')
        if url == SQP+'parse':
            assert '答案解析：' in data['html'] and method == 'POST'
            return reply(status=True, paper=[self.row] * self.count)
        if url == BANK+'insertdir':
            assert not self.directory and data['dirName'] == '物理'
            self.directory = True
            return reply(status=True)
        if url == IMPORT+'/import/import-question':
            assert method == 'POST' and self.directory and data['pid'] == '88'
            assert data['createPaperLibrary'] == data['createWorkLibrary'] == 'false'
            assert not kw['follow_redirects'] and data['courseId'] == '12'
            self.imported = json.loads(data['qjson'])
            if self.fail:
                raise TimeoutError('PRIVATE')
            return reply(status=True, insertSuccessNum=self.count, totalNum=self.count, insertFailedNum=0)
        if url == BANK+'search':
            assert data['dirId'] == '88'
            count = 0 if self.delayed else len(self.imported)
            self.delayed = False
            return page(values(totalPage=1, currentPageNo=1, totalResult=count) +
                        '<ul id="dirPathList"><li class="active">物理</li></ul>' + ''.join(
                            f'<li class="questionBank" courseid="12" checkedcourseid="12" origintype="0" id="{i:032x}"></li>'
                            for i in range(count)))
        if url == BANK+'view-question':
            q = self.imported[int(data['questionId'], 16)]
            opts = ''.join(f'<div class="answer_p"><span class="fl">{x["name"]}.</span>'
                           f'<div class="fl">{x["content"]}</div></div>' for x in q['answer'])
            analysis = '错误' if self.mismatch else q['analysis']
            return page(f'''<div class="ans-cc"><div class="eidt_stem"><div class="stem_con">
                <span class="colorShallow">(单选题)</span>{q['content']}</div></div>
                <div class="stem_answer">{opts}</div><div class="answer_tit"><p>A</p></div>
                <div class="complete_bom"><span class="wid70_sp">答案解析：</span>
                <div class="p_764">{analysis}</div></div></div>''')
        raise AssertionError(url)


class SmartTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.site = Bank()
        self.site.count = 1
        for mock in (patch.object(server, 'get_client', return_value=self.site.client),
                     patch('superstar_checker.smart_bank.time.sleep')):
            mock.start()
            self.addCleanup(mock.stop)

    async def call(self, confirm=True, **kw):
        args = dict(course_name='模拟课程', destination='bank', quiz=QUIZ, confirm=confirm)
        args.update(kw)
        async with create_connected_server_and_client_session(server.mcp) as cli:
            result = await cli.call_tool('smart_import_questions', args)
        self.assertFalse(result.isError, result.content)
        self.assertNotIn('PRIVATE', str(result.content))
        self.assertNotIn(QUESTION['explanation'], str(result.content))
        return result.structuredContent

    async def test_no_upload_on_preview_then_bulk_and_verify(self):
        self.assertEqual((await self.call(False))['status'], 'preview')
        self.assertEqual(self.site.log, [BANK+'directory-relation'])
        self.site.delayed = True
        result = await self.call()
        self.assertEqual(result['status'], 'saved', result)
        self.assertTrue(result['verified'])
        self.assertEqual(self.site.imported[0]['content'], '<p>哪项是质量单位？</p>')
        self.assertTrue(self.site.imported[0]['answer'][0]['isanswer'])
        self.site.mismatch = True
        result = await self.call()
        self.assertEqual(result['status'], 'already_exists')
        self.assertFalse(result['verified'])
        self.assertEqual(result['unmatched_numbers'], [1])
        self.assertIsNone(result['review'][0]['platform_position'])
        self.assertEqual(self.site.log.count(IMPORT+'/import/import-question'), 1)

    async def test_repeated_items_counted_separately(self):
        self.site.count = 2
        r = await self.call(quiz=dict(QUIZ, questions=[QUESTION]*2), keep_duplicates=True)
        self.assertEqual(r['verified_count'], 2)
        self.assertEqual(r['expected_count'], 2)
        self.assertEqual([(x['source_number'], x['platform_position']) for x in r['review']], [(1, 1), (2, 2)])
        self.assertEqual([x['id'] for x in self.site.imported], [0, 1])

    async def test_interrupted_after_post_no_second_write(self):
        self.site.fail = True
        result = await self.call()
        self.assertEqual(result['status'], 'unverified')
        self.assertFalse(result['verified'])
        self.assertTrue((await self.call(False))['verified'])
        self.assertEqual(self.site.log.count(IMPORT+'/import/import-question'), 1)

    async def test_mismatched_form_cannot_receive_content(self):
        self.site.host = 'https://example.org/import'
        self.assertEqual((await self.call())['status'], 'stopped')
        self.assertNotIn(SQP+'parse', self.site.log)
        self.assertFalse(self.site.directory)

    async def test_wrong_answer_or_type_is_not_saved(self):
        for update in (dict(answer=['B']), dict(type='MultiChoice'), dict(answerKey=''), dict(lines=[dict(notMatch=True)])):
            self.site.row = dict(ROW, **update)
            self.assertEqual((await self.call())['status'], 'stopped')
        self.assertFalse(self.site.directory)
        self.assertFalse(self.site.imported)

    def test_disallow_untrusted_images(self):
        b = Batch(PracticeQuiz.model_validate(QUIZ), [])
        with self.assertRaises(ChaoxingError):
            _ready_rows([dict(ROW, content='<img src="https://example.org/x">')], b, '')
        api = Mock()
        with self.assertRaises(ChaoxingError):
            read_images(api)('https://p.ananas.chaoxing.com.example.org/star3/origin/a.png')
        api.client.follow.assert_not_called()

    def test_swapped_images_wrong_even_if_labels_match(self):
        def img(color):
            buf = io.BytesIO()
            Image.new('RGB', (12, 12), color).save(buf, 'PNG')
            return buf.getvalue()
        q = dict(QUESTION, choices=['甲[[img:1]]', '乙[[img:2]]'])
        b = Batch(PracticeQuiz(title='图题', questions=[q]), [img('blue'), img('red')])
        a, c = b.assets
        row = dict(ROW, options=[dict(name='A', value='甲<img src="a">'), dict(name='B', value='乙<img src="b">')])
        with self.assertRaisesRegex(ChaoxingError, '选项'):
            b.validate_recognition([row], {'a': c, 'b': a}.__getitem__)
        b.validate_recognition([row], {'a': a, 'b': c}.__getitem__)
        self.assertIn('src="a"', payload(b, 10)[0]['answer'][0]['content'])

    def test_bank_blank_order_and_analysis(self):
        doc = BeautifulSoup('''<div class="ans-cc"><div class="eidt_stem"><div class="stem_con">
            <span class="colorShallow">(填空题)</span>甲___乙___</div></div></div>
            <div class="tiankong_con"><div class="p_wid738">2</div><div class="p_wid738">1</div></div>
            <div class="complete_bom"><span class="wid70_sp">答案解析：</span>
            <div class="p_764">x<sup>2</sup><img src="x"></div></div>''', 'html.parser')
        row = _bank_question(doc, lambda _: 'test')
        self.assertEqual(row['answer'], ['2', '1'])
        self.assertEqual(row['explanation'], 'x[[sup:2]][[pic:test]]')

    def test_new_item_guards(self):
        target = Mock()
        for dest, key, value in (('paper', 'paperId', '9'), ('homework', 'workId', 'a'*32)):
            with self.assertRaises(ChaoxingError):
                _name_new(target, dest, {key: value}, {value}, Mock())
        target.request.assert_not_called()
        target.finish.assert_not_called()

    def test_all_question_payloads(self):
        quiz = PracticeQuiz(title='小测', questions=[QUESTION,
            dict(QUESTION, type='多选', answer='AB'),
            dict(type='判断', stem='有电流', answer='false', explanation='断路。'),
            dict(type='填空', stem='填___、___', answer=['甲', '乙'], explanation='按顺序。'),
            dict(type='简答', stem='解释', answer='答', explanation='说明')])
        rows = payload(Batch(quiz, []), 20)
        self.assertEqual([x['type'] for x in rows], [0, 1, 3, 2, 4])
        self.assertFalse(rows[2]['answer'][0]['answer'])
        self.assertEqual([v['name'] for v in rows[3]['answer']], ['1', '2'])
        self.assertEqual(sum(v['score'] for v in rows), 100)
