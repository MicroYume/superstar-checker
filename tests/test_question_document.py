"""合成的 Word、文字 PDF、图文和重复题，测试不读取登录会话。"""

import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from docx import Document
from mcp.shared.memory import create_connected_server_and_client_session
from PIL import Image
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen.canvas import Canvas

from superstar_checker import server
from superstar_checker.client import ChaoxingError
from superstar_checker.practice import PracticeQuiz, resolve_duplicates
from superstar_checker.question_document import load_document, image_key
from superstar_checker.smart_content import Batch
from superstar_checker.smart_tools import _inputs


def png(color='blue'):
    buf = io.BytesIO()
    Image.new('RGB', (35, 24), color).save(buf, 'PNG')
    return buf.getvalue()


class DocumentTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / '复习.docx'
        doc = Document()
        doc.add_paragraph('一、单项选择题')
        doc.add_paragraph('1. 请选择。')
        doc.add_paragraph('A.甲 B.乙')
        doc.add_paragraph('【参考答案】A【解析】示例解析')
        doc.add_paragraph('2. 请选择。')
        doc.add_paragraph('A.乙 B.甲')
        doc.add_paragraph('【参考答案】B【解析】示例解析')
        doc.add_paragraph('二、填空题')
        doc.add_paragraph('1. 平方的指数为________，立方的指数为_______。')
        doc.add_paragraph('【参考答案】2；3')
        doc.add_paragraph('三、计算题')
        p = doc.add_paragraph('1. 看图')
        p.add_run().add_picture(io.BytesIO(png()))
        p.add_run('计算 x')
        p.add_run('2').font.superscript = True
        p.add_run('。')
        doc.add_paragraph('【参考答案与解析】')
        doc.add_paragraph('根据下图。').add_run().add_picture(io.BytesIO(png('red')))
        doc.save(self.path)

    def test_numbering_and_media(self):
        doc = load_document(self.path)
        self.assertFalse(doc.issues)
        self.assertEqual(doc.missing_analysis, [3])
        self.assertEqual(doc.preview(1, 1)['duplicate_groups'], [[1, 2]])
        self.assertEqual(doc.questions[2].answer, ['2', '3'])
        self.assertEqual(doc.questions[3].stem, '看图[[img:1]]计算 x[[sup:2]]。')
        self.assertIn('[[img:2]]', doc.questions[3].explanation)
        self.assertEqual(doc.questions[3].explanation, doc.questions[3].answer)
        self.assertNotEqual(image_key(doc.images[0]), image_key(doc.images[1]))
        batch, _ = _inputs(str(self.path), doc.digest, '分卷', None, 3, 2, True)
        self.assertEqual(len(batch.assets), 2)
        with ZipFile(io.BytesIO(batch.word_bytes())) as z:
            self.assertIn('superscript', z.read('word/document.xml').decode())
            self.assertEqual(len([n for n in z.namelist() if n.startswith('word/media/')]), 2)

    def test_duplicates_keep_variants_never_force_edit(self):
        q, other = load_document(self.path).questions[:2]
        quiz = PracticeQuiz(title='例题', questions=[q, other, q])
        self.assertEqual(resolve_duplicates(quiz, None)[1]['duplicate_groups'], [[1, 2, 3]])
        self.assertEqual(resolve_duplicates(quiz, False)[0].questions, [q, other])
        self.assertEqual(resolve_duplicates(quiz, True)[0].questions, [q, other, q])
        with self.assertRaises(ChaoxingError):
            _inputs(str(self.path), 'stale', '分卷', None, 1, 2, True)

    def test_review_preserves_source_positions_after_split_and_dedup(self):
        doc = load_document(self.path)
        batch, _ = _inputs(str(self.path), doc.digest, '后半', None, 3, 2, True)
        review = batch.review([2, 1])
        self.assertEqual([(x['source_number'], x['platform_position']) for x in review], [(3, 2), (4, 1)])
        self.assertEqual([d['field'] for d in review[1]['source_media']], ['题干', '答案1', '解析'])
        self.assertNotIn('根据下图', str(review))
        path = self.path.with_suffix('.txt')
        path.write_text(''.join(f'{i}.【判断题】{q}\n答案：对\n解析：说明\n' for i, q in enumerate('甲乙甲丙', 1)), 'utf8')
        batch, _ = _inputs(str(path), load_document(path).digest, '后半', None, 3, 2, False)
        self.assertEqual(batch.source_numbers, [4])
        self.assertEqual(batch.review([1])[0]['source_number'], 4)

    def test_vector_pdf_warns_before_saving(self):
        path = self.path.with_suffix('.pdf')
        pdf = Canvas(str(path))
        pdf.drawString(80, 720, 'Diagram:')
        pdf.line(60, 700, 200, 700)
        pdf.save()
        self.assertTrue(any('矢量' in issue for issue in load_document(path).issues))

    def test_text_pdf(self):
        path = self.path.with_suffix('.pdf')
        pdfmetrics.registerFont(UnicodeCIDFont('STSong-Light'))
        pdf = Canvas(str(path))
        pdf.setFont('STSong-Light', 14)
        for i, line in enumerate(['1.【判断题】太阳从东边升起。', '答案：对', '答案解析：地球自转。']):
            pdf.drawString(60, 770-30*i, line)
        pdf.save()
        doc = load_document(path)
        self.assertFalse(doc.issues)
        self.assertEqual(doc.questions[0].answer, 'true')
        self.assertEqual(doc.questions[0].explanation, '地球自转。')

    def test_invalid_and_incomplete_doc_stops(self):
        with self.assertRaises(ChaoxingError):
            load_document('relative.docx')
        doc = Document()
        doc.add_paragraph('1.【简答题】缺少答案')
        doc.save(self.path)
        self.assertTrue(load_document(self.path).issues)
        with self.assertRaises(ChaoxingError):
            _inputs(str(self.path), '', '分卷', None, 1, 0, True)
        doc.add_table(1, 1)
        doc.save(self.path)
        with self.assertRaises(ChaoxingError):
            load_document(self.path)
        self.path.write_bytes(b'not a docx')
        with self.assertRaises(ChaoxingError):
            load_document(self.path)

    def test_foreign_reference(self):
        with ZipFile(self.path) as z:
            parts = {n: z.read(n) for n in z.namelist()}
        rels = 'word/_rels/document.xml.rels'
        parts[rels] = parts[rels].replace(b'Target="media/image1.png"', b'TargetMode="External" Target="https://example.org/test.png"')
        with ZipFile(self.path, 'w') as z:
            for name, content in parts.items():
                z.writestr(name, content)
        with self.assertRaisesRegex(ChaoxingError, '外链'):
            load_document(self.path)

    def test_native_word_math(self):
        with ZipFile(self.path, 'w') as z:
            z.writestr('word/document.xml', '''<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
            xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"><w:body>
            <w:p><w:r><w:t>1.【简答题】求 </w:t></w:r><m:oMath><m:f>
            <m:num><m:r><m:t>U</m:t></m:r></m:num><m:den><m:r><m:t>I</m:t></m:r></m:den>
            </m:f></m:oMath></w:p><w:p><w:r><w:t>答案：电阻</w:t></w:r></w:p>
            <w:p><w:r><w:t>解析：欧姆定律</w:t></w:r></w:p></w:body></w:document>''')
        doc = load_document(self.path)
        self.assertIn(r'$$\frac{U}{I}$$', doc.questions[0].stem)
        b, _ = _inputs(str(self.path), doc.digest, '分式', None, 1, 0, None)
        self.assertEqual(b.formula_count, 1)
        self.assertTrue(b.word_bytes().startswith(b'PK'))

    def test_not_uploading_raw_html_or_broken_markers(self):
        q = dict(type='简答', answer='一', explanation='二')
        for bad in ('[[img:0]]', '[[img:5]]', '<img src="https://example.org/x">', '$$x', r'$$\input{file}$$'):
            with self.subTest(bad=bad), self.assertRaises(ChaoxingError):
                Batch(PracticeQuiz(title='x', questions=[dict(q, stem=bad)]), [])
        Batch(PracticeQuiz(title='x', questions=[dict(q, stem='r < R 与 r > R')]), [])

    async def test_read_image_and_ask_before_any_upload(self):
        src = dict(source_path=str(self.path))
        with patch.object(server, 'get_client', return_value=None) as client:
            async with create_connected_server_and_client_session(server.mcp) as cli:
                data = (await cli.call_tool('read_question_document', dict(src, limit=1))).structuredContent
                self.assertEqual(data['next_start'], 2)
                src.update(source_digest=data['source_digest'])
                pics = await cli.call_tool('read_document_images', src)
                self.assertEqual(len([x for x in pics.content if x.type == 'image']), 2)
                result = await cli.call_tool('smart_import_questions', dict(src, title='测试', destination='bank',
                                             course_name='模拟', start=1, limit=1, confirm=True))
                self.assertEqual(result.structuredContent['question'], '有重复的题，是否要保留？')
                self.assertEqual(result.structuredContent['default'], 'keep')
                client.assert_not_called()
                quiz = dict(title='示例', questions=data['questions'] * 2)
                for tool in ('create_exam_paper', 'create_homework'):
                    result = await cli.call_tool(tool, dict(course_name='模拟', quiz=quiz, confirm=True))
                    self.assertEqual(result.structuredContent['status'], 'needs_user_choice')
                    self.assertNotIn('示例解析', str(result.content))
