"""智能导入的受限富文本：原图和公式均按像素核对，绝不把用户 HTML 直接入库。"""

import io
import re
from html import escape

from bs4 import BeautifulSoup

from .client import ChaoxingError
from .question_document import MIB, MAX_SIZE, image_key, pixels

TOKEN = re.compile(r'\[\[(img|sup|sub):([^\[\]\n]{1,100})\]\]|\$\$([^$\n]{1,500})\$\$')
PIC = re.compile(r'\[\[pic:([a-f0-9]{64})\]\]')
ORIGIN = r'https://p\.ananas\.chaoxing\.com/star\d{1,2}/(?:origin/[a-f0-9]{32}|[a-f0-9]{32}/origin)\.(?:png|jpg|jpeg)'


def _formula(expr):
    # MathText 独立解析，禁止调用外部 TeX；先限定版面，再分配位图。
    from matplotlib import rc_context
    from matplotlib.mathtext import MathTextParser, math_to_image
    from matplotlib.font_manager import FontProperties
    import warnings
    try:
        if not expr.isascii() or expr.count('{') > 40 or re.search(r'\\(?:hspace|kern|rule|include|input)', expr):
            raise ValueError
        text = '$' + expr + '$'
        font = FontProperties(size=15)
        with rc_context({'text.usetex': False}), warnings.catch_warnings():
            warnings.simplefilter('error', UserWarning)
            box = MathTextParser('path').parse(text, dpi=150, prop=font)
            if not (0 < box.width <= 2400 and 0 < box.height <= 800):
                raise ValueError
            buf = io.BytesIO()
            math_to_image(text, buf, prop=font, dpi=150, format='png')
            return buf.getvalue()
    except Exception:
        raise ChaoxingError('公式无法完整渲染，请简化 $$...$$ 中的 LaTeX 或换成内嵌 PNG。') from None


def normal(value):
    return ' '.join(value.split())


def as_text(node, read_image):
    """将受支持的图和上下标还原成可与本机原题逐字比较的标记。"""
    for image in node.select('img'):
        image.replace_with('[[pic:' + read_image(image.get('src', '')) + ']]')
    for item in node.select('sup,sub'):
        item.replace_with('[[' + item.name + ':' + item.get_text() + ']]')
    for br in node.select('br'):
        br.replace_with(' ')
    for block in node.select('p,div'):
        block.insert_after(' ')
    return normal(node.get_text())


def read_images(api):
    seen = {}

    def read(url):
        if url.startswith('https://p.cldisk.com/'):
            url = url.replace('https://p.cldisk.com/', 'https://p.ananas.chaoxing.com/', 1)
        if not re.fullmatch(ORIGIN, url):
            raise ChaoxingError('题图来源不受支持，未读取。')
        if url not in seen:
            if len(seen) >= 100:
                raise ChaoxingError('图片核验数量超限。')
            try:
                r = api.client.follow(url, expected_uid=api.uid, max_bytes=5*MIB, timeout=18,
                                      allow_url=lambda u: bool(re.fullmatch(ORIGIN, u)))
                if r.status_code != 200:
                    raise ValueError
                seen[url] = image_key(r.content)
            except Exception:
                raise ChaoxingError('题图无法下载或解码，未通过原图核验。') from None
        return seen[url]
    return read


def map_question(q, fn):
    answer = q.answer
    if q.type == '简答':
        answer = fn(answer)
    elif q.type == '填空':
        answer = [fn(v) for v in answer]
    return q.model_copy(update=dict(stem=fn(q.stem), choices=[fn(v) for v in q.choices],
                                    answer=answer, explanation=fn(q.explanation)))


def _lines(quiz):
    for i, q in enumerate(quiz.questions, 1):
        yield f'{i}.【{q.type}题】{q.stem}'
        for letter, choice in zip('ABCDEFGH', q.choices):
            yield letter + '.' + choice
        answer = q.answer
        if q.type == '判断':
            answer = '对' if answer == 'true' else '错'
        elif q.type == '填空':
            if any(re.search('[;；]', v) for v in answer):
                raise ChaoxingError(f'第 {i} 题单空答案包含分号，不能确定分界。')
            answer = '；'.join(answer)
        yield '答案：' + answer
        yield '答案解析：' + q.explanation
        yield ''


class Batch:
    def __init__(self, quiz, images, word=False, *, source_numbers=None, source_kind='quiz'):
        self.source_numbers = source_numbers or list(range(1, len(quiz.questions)+1))
        self.source_kind = source_kind
        self.source_quiz = quiz
        self.assets = {}
        self.formulas = {}
        self.image_count = self.formula_count = 0
        self.urls = {}

        def pack(m):
            tag, value, formula = m.groups()
            if tag in ('sup', 'sub'):
                return m[0]
            if formula:
                if formula not in self.formulas:
                    self.formulas[formula] = _formula(formula)
                raw = self.formulas[formula]
                self.formula_count += 1
            else:
                if not re.fullmatch('[1-9][0-9]{0,2}', value) or int(value) > len(images):
                    raise ChaoxingError('题图编号无效，请核对 read_question_document 返回的图片清单。')
                raw = images[int(value)-1]
                self.image_count += 1
            key = image_key(raw)
            self.assets[key] = raw
            if self.image_count + self.formula_count > 100 or sum(map(len, self.assets.values())) > MAX_SIZE:
                raise ChaoxingError('题图和公式过多，请分批。')
            return '[[pic:' + key + ']]'

        def field(value):
            remain = TOKEN.sub('', value)
            if ('$$' in remain or re.search(r'\[\[(?:pic|img|sub|sup):|[\x00-\x08\x0b-\x1f]', remain)
                    or re.search(r'</?(?:img|a|iframe|script|svg|object|style|link|video|form)\b[^>]*>', value, re.I)):
                raise ChaoxingError('存在不完整的图文标记、控制字符或 HTML，请检查原题。')
            return TOKEN.sub(pack, normal(value))

        self.quiz = quiz.model_copy(update={'questions': [map_question(q, field) for q in quiz.questions]})
        self.word = word or bool(self.assets)
        self.lines = list(_lines(self.quiz))
        if sum(len(line.encode()) for line in self.lines) > MIB:
            raise ChaoxingError('导入正文超过 1 MiB，请分批。')

    def review(self, positions):
        """给对话 AI 的逐题对照表；不回显答案、题干或任何平台地址。"""
        items = []
        for i, q in enumerate(self.source_quiz.questions):
            entry = dict(source_number=self.source_numbers[i], platform_position=positions[i], type=q.type)
            fields = [('题干', q.stem)] + list(zip('ABCDEFGH', q.choices))
            answers = q.answer if isinstance(q.answer, list) else [q.answer]
            fields.extend((f'答案{n}', value) for n, value in enumerate(answers, 1))
            fields.append(('解析', q.explanation))
            media = [dict(field=field, kind='公式' if m[3] else '图', number=None if m[3] else int(m[2]))
                     for field, text in fields for m in TOKEN.finditer(text) if m[3] or m[1] == 'img']
            if media:
                entry['source_media'] = media
            items.append(entry)
        return items

    def rich(self, text):
        value = escape(text, quote=False)
        value = re.sub(r'\[\[(sup|sub):([^\[\]]+)\]\]', r'<\1>\2</\1>', value)
        return PIC.sub(lambda m: '<img src="' + self.urls[m[1]] + '" style="vertical-align:middle;"/>', value)

    def word_bytes(self):
        from docx import Document
        from docx.shared import Inches
        document = Document()
        for line in self.lines:
            p = document.add_paragraph()
            for item in re.split(r'(\[\[(?:pic|sup|sub):[^\[\]]+\]\])', line):
                match = PIC.fullmatch(item)
                script = TOKEN.fullmatch(item)
                if match:
                    raw = self.assets[match[1]]
                    w = pixels(raw).width
                    p.add_run().add_picture(io.BytesIO(raw), width=Inches(min(w/110, 5.8)))
                elif script:
                    setattr(p.add_run(script[2]).font, 'superscript' if script[1] == 'sup' else 'subscript', True)
                elif item:
                    p.add_run(item)
        buf = io.BytesIO()
        document.save(buf)
        if buf.tell() > MAX_SIZE:
            raise ChaoxingError('整理后的导入文件超过 12 MiB。')
        return buf.getvalue()

    def validate_recognition(self, rows, reader):
        def read(url):
            key = reader(url)
            self.urls[key] = url.replace('https://p.cldisk.com/', 'https://p.ananas.chaoxing.com/', 1)
            return key

        def text(value):
            node = BeautifulSoup(value, 'html.parser')
            return as_text(node, read)

        def norm(s):
            s = re.sub(r'\[\[(?:sub|sup):([^\[\]]+)\]\]', r'\1', s)
            return re.sub(r'_{3,}', '___', normal(s).translate(str.maketrans('？！（）', '?!()')))

        errors = []
        for i, (row, q) in enumerate(zip(rows, self.quiz.questions), 1):
            opts = row.get('options', [])
            answer = row.get('answer', [])
            if q.type == '判断':
                ok = row.get('answerValue') is (q.answer == 'true')
            elif q.choices:
                ok = sorted(answer) == list(q.answer)
            else:
                expected = q.answer if isinstance(q.answer, list) else [q.answer]
                ok = [norm(text(v)) for v in answer] == list(map(norm, expected))
            fields = []
            if not ok:
                fields.append('答案')
            if norm(text(row.get('content', ''))) != norm(q.stem):
                fields.append('题干')
            if norm(text(row.get('answerKey', ''))) != norm(q.explanation):
                fields.append('解析')
            if (len(opts) != len(q.choices) or any(o.get('name') != k or norm(text(o.get('value', ''))) != norm(v)
                                                 for k, o, v in zip('ABCDEFGH', opts, q.choices))):
                fields.append('选项')
            if fields:
                errors.append(f'第 {i} 题' + '、'.join(fields))
        if errors or len(rows) != len(self.quiz.questions) or set(self.urls) != set(self.assets):
            raise ChaoxingError('识别结果与原题不符，未入库：' + ('；'.join(errors) or '题量或图片异常'))


def restore_media(page, read):
    """保留 HTML 布局节点，避免核验时 get_text 忽略题图，或在上标前插入空格。"""
    for image in page.select('img'):
        image.replace_with('[[pic:' + read(image.get('src', '')) + ']]')
    for node in page.select('sub,sup'):
        node.replace_with('[[' + node.name + ':' + node.get_text() + ']]')
    page.smooth()
