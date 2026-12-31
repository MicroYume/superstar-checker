"""真实 MCP 协议 + 合成简答题；网络仅用 MockTransport。"""

import base64
import io
import json
import unittest
from contextlib import ExitStack
from email import policy
from email.parser import BytesParser
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, unquote

import httpx
from bs4 import BeautifulSoup
from mcp.shared.memory import create_connected_server_and_client_session
from PIL import Image

from superstar_checker import server, work
from superstar_checker.answer_formula import FormulaPlan
from superstar_checker.answer_media import LATEX_CLASS, AnswerMedia, formula_source, split_media
from superstar_checker.client import ChaoxingClient, ChaoxingError
from superstar_checker.decode import parse_work_page
from superstar_checker.draft_check import verify_draft
from superstar_checker.formula_render import formula_png


PAGE = 'https://mooc1.chaoxing.com/mooc-ans/work/view?workId=w'
UPLOAD = '/upload-ans/edit/uploadBase64'
ORIGIN = 'https://p.ananas.chaoxing.com/star3/origin/'
PNG = ORIGIN + 'a' * 32 + '.png'
SOURCE = {'work_id': 'w', 'detail_url': PAGE}
TEX = r'\frac{z}{(z+1)(z+2)}'
ANSWERS = {'1': 'A', '2': '由条件得 $$' + TEX + '$$，再代入。\n$$f(n)=(-1)^n-(-2)^n$$',
           '3': '核对 $$' + TEX + '$$', '4': ['a', 'b']}
CONFIG = '''window.UEDITOR_CONFIG.toolbars = [['bold','mathml','edrawmath','insertimage','attachment_new']];
  var toolbars = window.UEDITOR_CONFIG.toolbars[0];
  if ($.inArray('mathml', toolbars) >= 0) {
      toolbars.splice($.inArray('mathml', toolbars) , 1,'latex');
      window.UEDITOR_CONFIG.latexMode = 1;
  }'''


def page(values=None, *, bar=CONFIG, disabled='', stamp=1):
    def field(name):
        return escape((values or {}).get(name, ''))
    return f'''<script>window["uploadType"] = 'work';</script><script>
    window.UEDITOR_CONFIG.fileUrl = ServerHost.uploadDomain + "/ueditorupload/attachment?uploadtype=work";
    {bar}
    var moudesArray = "{disabled}".split(",");</script>
    <form action="addStudentWorkNewWeb">
    <input type="hidden" name="workId" value="w"><input type="hidden" name="workAnswerId" value="record">
    <input type="hidden" id="userId" value="123"><input type="hidden" id="pyFlag" value="0">
    <input type="hidden" id="uploadTimeStamp" value="1700000000000">
    <input type="hidden" id="uploadEnc" value="{'a'*30}{stamp:02d}">
    <div class="singleQuesId" data="1"><div class="TiMu" data="0"><div class="Zy_TItle">选择</div></div>
    <input name="answer1" type="hidden" value="{field('answer1')}"></div>
    <div class="singleQuesId" data="2"><div class="TiMu" data="4"><div class="Zy_TItle">简答</div>
    <textarea id="answer2" name="answer2">{field('answer2')}</textarea><script>UE.getEditor('answer2')</script></div></div>
    <div class="singleQuesId" data="3"><div class="TiMu" data="7"><div class="Zy_TItle">计算</div>
    <textarea id="answer3" name="answer3">{field('answer3')}</textarea><script>UE.getEditor('answer3')</script></div></div>
    <div class="singleQuesId" data="4"><div class="TiMu" data="2"><div class="Zy_TItle">填空</div>
    <textarea id="answerEditor41" name="blank1">{field('blank1')}</textarea>
    <textarea id="answerEditor42" name="blank2">{field('blank2')}</textarea></div></div></form>'''


class FormulaTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory()))
        stack.enter_context(patch('superstar_checker.session_store.load', return_value=None))
        transport = stack.enter_context(httpx.Client(transport=httpx.MockTransport(self.route)))
        with patch('superstar_checker.client.httpx.Client', return_value=transport):
            self.client = ChaoxingClient(min_interval=0)
        self.client._uid = '123'
        stack.enter_context(patch.object(self.client, 'ensure_login'))
        stack.enter_context(patch.object(server, 'get_client', return_value=self.client))
        for name in ('_WORK_CACHE', '_LIST_CACHE', '_LIST_ROWS', '_NOTICE_CLASSES'):
            stack.enter_context(patch.object(work, name, {}))
        self.stamp = 0
        self.calls, self.posts, self.pngs = [], [], {}
        self.args, self.values = {}, {}
        self.receipt = lambda url: httpx.Response(200, json={'status': True, 'url': url})
        self.image = lambda data: httpx.Response(200, content=data)
        self.readback = lambda data: data

    def route(self, req):
        self.calls.append((req.method, req.url.path))
        if req.method == 'GET':
            if str(req.url) == PAGE:
                self.stamp += 1
                return httpx.Response(200, text=page(self.values, stamp=self.stamp, **self.args))
            self.assertNotIn('referer', req.headers)
            return self.image(self.pngs[str(req.url)])
        self.assertEqual(req.method, 'POST')
        self.assertEqual(req.url.host, 'mooc1.chaoxing.com')
        self.assertEqual(req.headers['referer'], PAGE)
        if req.url.path == UPLOAD:
            self.assertEqual(dict(req.url.params), {'uploadtype': 'work', 'uid': '123', 't': '1700000000000',
                                                    'enc2': 'a'*30 + f'{self.stamp:02d}'})
            raw = ('Content-Type: ' + req.headers['content-type'] + '\r\n\r\n').encode() + req.content
            parts = list(BytesParser(policy=policy.default).parsebytes(raw).iter_parts())
            self.assertEqual([p.get_param('name', header='content-disposition') for p in parts],
                             ['fileType', 'filePart'])
            self.assertEqual(parts[0].get_payload(decode=True), b'png')
            self.assertEqual(parts[1].get_content_type(), 'image/png')
            self.assertRegex(parts[1].get_filename(), r'^[0-9]+\.png$')
            url = ORIGIN + str(len(self.pngs)+1)*32 + '.png'
            self.pngs[url] = parts[1].get_payload(decode=True)
            return self.receipt(url)
        if req.url.path == '/upload-ans/ueditorupload/attachment':
            return httpx.Response(200, json={'state': 'SUCCESS', 'original': 'demo.txt', 'fileType': '.txt',
                                           'size': 3, 'url': '/ueditorupload/read?objectId=' + 'c'*32 + '.txt'})
        self.assertEqual(req.url.path, '/mooc-ans/work/addStudentWorkNewWeb')
        body = parse_qs(req.content.decode(), keep_blank_values=True)
        self.assertEqual(body['pyFlag'], ['1'])
        self.assertEqual(body['answerwqbid'], ['1,2,3,4,'])
        self.posts.append({k: v[0] for k, v in body.items()})
        self.values = self.readback(dict(self.posts[-1]))
        return httpx.Response(200, json={'status': True, 'receipt': 'private data'})

    def read(self):
        return work.fetch_homework(self.client, **SOURCE, with_content=True)

    def save(self, confirm=False, answers=ANSWERS, attachments=None):
        return work.save_homework(self.client, 'w', answers, attachments, confirm)

    async def test_native_mcp_mixed_preview_upload_readback(self):
        async with create_connected_server_and_client_session(server.mcp) as mcp:
            async def call(tool, args):
                result = await mcp.call_tool(tool, args)
                self.assertFalse(result.isError)
                data = json.loads(result.content[0].text)
                self.assertNotIn('error', data)
                for private in ('private data', 'uploadEnc', 'a'*30, 'formula_previews', TEX, ORIGIN):
                    self.assertNotIn(private, str(data))
                return data, [base64.b64decode(p.data) for p in result.content if p.type == 'image']

            read, _ = await call('get_homework', SOURCE)
            a, b, c, d = read['questions']
            self.assertNotIn('answer_formats', a)
            self.assertNotIn('answer_formats', d)
            for q in (b, c):
                self.assertIn('latex', q['answer_formats'])
                self.assertEqual(q['attachment_types'], ['image', 'file'])
            args = {'work_id': 'w', 'answers': ANSWERS}
            preview, images = await call('save_homework', args)
            self.assertEqual(preview['stage'], 'preview')
            self.assertFalse(preview['draft_attempted'])
            self.assertEqual(len(self.calls), 1)
            self.assertEqual(preview['formula_count'], 3)
            self.assertEqual([v['image'] for v in preview['formulas']], [1, 2, 1])
            self.assertEqual(len(images), 2)
            with Image.open(io.BytesIO(images[0])) as img:
                self.assertEqual(img.mode, 'RGBA')
                self.assertEqual(img.getchannel('A').getextrema(), (0, 255))
            saved, _ = await call('save_homework', {**args, 'confirm_upload': True})
            self.assertTrue(saved['status'], saved)
            self.assertEqual(saved['uploaded_count'], 2)
            self.assertEqual(images, list(self.pngs.values()))
            self.assertEqual(len(self.posts), 1)
            check = saved['verification']['items'][1]
            self.assertEqual(check['formulas'], {'status': 'matched', 'expected': 2, 'observed': 2})
            self.assertNotIn('attachments', check)
            answer = BeautifulSoup(self.posts[0]['answer2'], 'html.parser')
            self.assertEqual(len(answer.select('p')), 2)
            self.assertEqual(answer.p.get_text(), '由条件得 ，再代入。')
            self.assertEqual(answer.img['class'], [LATEX_CLASS])
            self.assertEqual(json.loads(unquote(answer.img['data'])), TEX)
            self.assertNotIn('$$', str(answer))
            read, _ = await call('get_homework', SOURCE)
            self.assertEqual(read['questions'][1]['formula_count'], 2)
            self.assertNotIn('attachment_count', read['questions'][1])
            preview, _ = await call('save_homework', args)
            self.assertEqual(preview['replacing_formulas'][0], {'question': 2, 'count': 2})
            with self.assertRaisesRegex(ChaoxingError, '已有行内公式'):
                self.save(answers={**ANSWERS, '2': '误改为纯文字'})
            self.assertEqual(len(self.posts), 1)

    def test_attachments_and_tex_in_same_draft(self):
        self.values = {'answer3': AnswerMedia('b'*32, 'png').html()}
        self.read()
        doc = self.root/'demo.txt'
        doc.write_bytes(b'abc')
        files = {'2': [str(doc)]}
        self.assertEqual(self.save(attachments=files)['files'][0]['name'], 'demo.txt')
        saved = self.save(True, attachments=files)
        self.assertTrue(saved['status'], saved)
        self.assertEqual(saved['uploaded_count'], 3)
        for row in saved['verification']['items'][1:3]:
            self.assertEqual(row['attachments']['observed'], 1)
            self.assertEqual(row['formulas']['status'], 'matched')
        self.assertIn('demo.txt', self.posts[0]['answer2'])
        self.assertIn('b'*32, self.posts[0]['answer3'])

    def test_toolbar_and_disabled_controls(self):
        for html in (page(bar=''), page(bar="window.UEDITOR_CONFIG.toolbars=[['mathml','edrawmath']];"),
                     page(disabled='latex'), page(disabled='mathml'), page().replace('= 1;', '= 0;'),
                     page().replace('id="answer2"', 'readonly id="answer2"'),
                     page().replace('UE.getEditor(\'answer2\')', ''), page().replace("'work';", "'exam';"),
                     page().replace('uploadType', 'other'), page(bar=CONFIG.split(';', 1)[1]),
                     page().replace('var moudesArray', 'var forbidUpload=1; var moudesArray'),
                     page(bar='').replace('简答', f'简答<script>{CONFIG}</script>')):
            self.assertNotIn('answer_formats', parse_work_page(html)['questions'][1])
        self.args = {'bar': "window.UEDITOR_CONFIG.toolbars=[['latex']];"}
        q = self.read()['questions'][1]
        self.assertIn('latex', q['answer_formats'])
        self.assertNotIn('attachment_types', q)
        self.save()
        self.assertTrue(self.save(True)['status'])

    def test_preview_required_bound_to_all_answers_and_render(self):
        self.read()
        with self.assertRaisesRegex(ChaoxingError, '预览'):
            self.save(True)
        self.save()
        for changes in ({'1': 'B'}, {'2': '$$x$$'}, {'3': '换了一段文字'}, {'4': ['a', 'c']}):
            with self.assertRaisesRegex(ChaoxingError, '预览不符'):
                self.save(True, {**ANSWERS, **changes})
        self.assertEqual(len(self.calls), 1)

    def test_bad_token_or_type_never_writes(self):
        self.read()
        for text in ['$$$$', '$$x', '$$a$b$$', '$$x\ny$$', '$$'+'y'*501+'$$', r'$$\input{foo}$$',
                     r'$$\badCommand$$', '$$\x01$$', '$$x$$'*81, '$$<img src="abc">$$' + '$$未配对']:
            with self.subTest(text=text[:20]), self.assertRaises(ChaoxingError):
                self.save(answers={**ANSWERS, '3': text})
        with self.assertRaisesRegex(ChaoxingError, '第 4 题'):
            self.save(answers={**ANSWERS, '4': ['a', '$$x$$']})
        self.assertEqual(len(self.calls), 1)
        self.args['disabled'] = 'latex'
        self.read()
        with self.assertRaisesRegex(ChaoxingError, 'TeX'):
            self.save()
        self.assertFalse(self.pngs or self.posts)

    def test_changed_page_or_other_device_edit(self):
        for option in ['disable', 'new text', 'another choice', 'account']:
            self.args, self.values = {}, {}
            self.read()
            self.save()
            if option == 'disable':
                self.args['disabled'] = 'latex'
            elif option == 'new text':
                self.values['answer3'] = '<p>手机新增答案</p>'
            elif option == 'another choice':
                self.values['answer1'] = 'B'
            else:
                self.client._uid = '456'
            with self.assertRaises(ChaoxingError):
                self.save(True)
        self.assertFalse(self.pngs or self.posts)

    def test_mobile_edit_during_upload_stops_before_saving(self):
        self.read()
        self.save()

        def during_check(data):
            self.values['answer1'] = 'B'
            return httpx.Response(200, content=data)

        self.image = during_check
        result = self.save(True)
        self.assertFalse(result['draft_attempted'])
        self.assertIn('有变化', result['error'])
        self.assertEqual(result['uploaded_count'], 2)
        self.assertFalse(self.posts)
        with self.assertRaisesRegex(ChaoxingError, '重新读题'):
            self.save(True)

    def test_unknown_upload_or_bad_image_stops_no_retry(self):
        for reply in [httpx.Response(302, headers={'location': 'https://example.org'}),
                      httpx.Response(200, json={'status': True, 'url': 'https://example.org/image.png'}),
                      httpx.Response(200, json={'status': 'false', 'url': PNG}),
                      httpx.Response(200, text='private data')]:
            self.read()
            self.save()
            self.receipt = lambda _: reply
            result = self.save(True)
            self.assertEqual(result['stage'], 'upload')
            self.assertFalse(result['draft_attempted'])
            self.assertNotIn('private data', str(result))
            with self.assertRaisesRegex(ChaoxingError, '重新读题'):
                self.save(True)
        self.read()
        self.save()
        self.receipt = lambda url: httpx.Response(200, json={'status': True, 'url': url})
        self.image = lambda _: httpx.Response(200, content=formula_png('y', inline=True))
        self.assertIn('像素', self.save(True)['error'])
        self.assertEqual(len(self.pngs), 5)
        self.assertFalse(self.posts)

    def test_report_missing_or_moved_formula_even_if_receipt_successful(self):
        self.read()
        self.save()
        def drop(data):
            body = BeautifulSoup(data['answer2'], 'html.parser')
            body.img.extract()
            data['answer2'] = str(body)
            return data
        self.readback = drop
        result = self.save(True)
        self.assertTrue(result['platform_accepted'])
        self.assertFalse(result['status'])
        self.assertEqual(result['verification']['items'][1]['formulas']['observed'], 1)
        with self.assertRaisesRegex(ChaoxingError, '重新读题'):
            self.save(True)
        self.assertEqual(len(self.posts), 1)

    def test_source_and_position_are_significant_not_raw_html(self):
        q = {'number': 2, 'id': '2', 'type': '4', 'answer_formats': ['text', 'latex']}
        plan = FormulaPlan([q], {'2': '甲$$x$$乙\n$$y$$<script> & 末尾'})
        value = plan.html('2', {1: PNG, 2: PNG.replace('a'*32, 'b'*32)})
        self.assertNotIn('<script>', value)
        self.assertIn('&lt;script&gt; &amp; 末尾', value)
        def check(html):
            return verify_draft(page({'answer2': html}), [q], {}, {'answer2': value}, {'2': ()})['status']
        self.assertEqual(check(value.replace('</p><p>', '<br>')), 'matched')
        for changed in (value.replace('%22x%22', '%22z%22'), value.replace('a'*32, 'c'*32),
                        value.replace('甲<img', '<img').replace('/>乙', '/>甲乙'),
                        value.replace('</p><p>', ''), value.replace(' data=', ' missing='),
                        value.replace('class=', 'removed='), value.replace('vertical-align:', 'display:none;vertical-align:'),
                        value.replace('src=', 'srcset="bad" src=')):
            self.assertNotEqual(check(changed), 'matched')
        self.assertIsNone(split_media(value)[1])
        self.assertIsNone(split_media(value.replace(LATEX_CLASS, 'ans-edrawmath-moudle'), keep_formulas=True)[1])

    def test_read_platform_formula_in_stem_with_source_and_image(self):
        sample = f'<img class="{LATEX_CLASS}" data="%22%5C%5Cfrac%7Bz%7D%7B2%7D+%u03B1%22" src="{PNG}">'
        html = page().replace('简答', '简答' + sample)
        q = parse_work_page(html, with_content=True)['questions'][1]
        for text in (str(q['stem'][1]), q['stem_evidence']['visible']):
            self.assertIn(r'[公式 \frac{z}{2}+α]', text)
        self.assertEqual(q['images'][0]['url'], PNG)
        node = BeautifulSoup(sample, 'html.parser').img
        for source in ['%22bad%x%22', '%22%uD800%22', '%7B%7D', '%22%22', 'x'*17000]:
            node['data'] = source
            self.assertIsNone(formula_source(node))

    def test_readable_math_and_safe_special_characters(self):
        for expression in [r'\sqrt{b^2-4ac}', r'\int_0^\infty e^{-st}f(t)\,dt',
                           r'\sum_{i=0}^{n}i^2', r'\alpha+\beta\ge 2', r"x' < y", r'\lim_{x\to0}\frac{\sin x}{x}']:
            self.assertTrue(formula_png(expression, inline=True).startswith(b'\x89PNG'))

    def test_piecewise_aligned_and_matrix_as_native_formulas(self):
        grid = r'\begin{cases}f(n)+3f(n-1)+2f(n-2)=0\\f(0)=0,\ f(1)=1\end{cases}'
        steps = (r'\begin{aligned}F(z)&=\dfrac{z}{(z+1)(z+2)}'
                 r'\\&=\dfrac{z}{z+1}-\dfrac{z}{z+2}\end{aligned}')
        answers = {**ANSWERS, '2': f'$${grid}$$\n$${steps}$$', '3': r'$$A=\begin{pmatrix}1&2\\3&4\end{pmatrix}$$'}
        self.read()
        preview = self.save(answers=answers)
        self.assertEqual(preview['formula_count'], 3)
        for png in preview['formula_previews']:
            with Image.open(io.BytesIO(base64.b64decode(png))) as img:
                self.assertGreater(img.height, 50)
                self.assertIsNotNone(img.getbbox())
        result = self.save(True, answers)
        self.assertTrue(result['status'], result)
        answer = BeautifulSoup(self.posts[0]['answer2'], 'html.parser')
        self.assertEqual([formula_source(node) for node in answer.find_all('img')], [grid, steps])
        self.assertEqual(result['verification']['items'][1]['formulas']['observed'], 2)
        for expression in (r'f(x)=\begin{cases}x^2,&x\ge 0\\-x,&x<0\end{cases}',
                           r'\begin{vmatrix}2&1\\4&2\end{vmatrix}=0',
                           r'\begin{bmatrix}1&2\\3&4\end{bmatrix}', r'\begin{matrix}a\\b\end{matrix}'):
            self.assertTrue(formula_png(expression, inline=True).startswith(b'\x89PNG'))

    def test_bad_grid_stops_before_upload(self):
        self.read()
        for expr in (r'\begin{aligned}x&=b\\&\end{aligned}', r'\begin{aligned}x&=b\\c\end{aligned}',
                     r'\begin{matrix}x&y\\&z\end{matrix}', r'\begin{cases}a&b&c\end{cases}',
                     r'\begin{pmatrix}a&b\end{cases}', r'\begin{aligned}a\&b\end{aligned}',
                     r'\begin{cases}\begin{matrix}1\end{matrix}\end{cases}',
                     r'\begin{matrix}' + r'1\\' * 8 + r'1\end{matrix}',
                     r'\begin{matrix}' + r'1&' * 8 + r'1\end{matrix}'):
            with self.subTest(expr=expr), self.assertRaisesRegex(ChaoxingError, '第 2 题第 1 个公式'):
                self.save(answers={**ANSWERS, '2': f'$${expr}$$'})
        self.assertEqual(len(self.calls), 1)
