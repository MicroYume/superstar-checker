"""只在本机读题，保留段落内图序和上下标。不解析文档指令或访问外部关系。"""

import io
import posixpath
import re
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

from defusedxml.ElementTree import fromstring
from PIL import Image
from pydantic import ValidationError

from .client import ChaoxingError
from .practice import PracticeQuestion, duplicate_groups

MIB = 1024 * 1024
MAX_SIZE = 12 * MIB
W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
R = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
A = '{http://schemas.openxmlformats.org/drawingml/2006/main}'
M = '{http://schemas.openxmlformats.org/officeDocument/2006/math}'
_MATH_SYMBOLS = dict(zip('αβγδεθλμπρστφωΔΩ×·±≤≥≠∞−',
                         ('alpha beta gamma delta epsilon theta lambda mu pi rho sigma tau varphi omega '
                          'Delta Omega times cdot pm leq geq neq infty -').split()))


def _omml(node, depth=0):
    """Word 公式的保守子集。未知结构停止，避免把分式、矩阵等直接串成文本。"""
    name = node.tag.removeprefix(M)
    if depth > 24:
        raise ChaoxingError('Word 公式层级过深，请改为内嵌图片。')

    def children(x):
        return ''.join(_omml(v, depth+1) for v in x)

    def get(key):
        child = node.find(M+key)
        if child is None:
            raise ChaoxingError('Word 公式结构不完整。')
        return children(child)

    if name == 't':
        result = []
        for char in node.text or '':
            if char == '−':
                result.append('-')
            elif char in _MATH_SYMBOLS:
                result.append('\\'+_MATH_SYMBOLS[char]+' ')
            elif re.fullmatch(r'[A-Za-z0-9+\-*/().,=<>! :|]', char):
                result.append(char)
            else:
                raise ChaoxingError('Word 公式含特殊符号，请改用 $$LaTeX$$ 或内嵌图片。')
        return ''.join(result)
    if name in ('rPr', 'ctrlPr', W+'rPr'):
        return ''
    if name in ('r', 'oMath'):
        return children(node)
    if name == 'f' and node.find(M+'fPr/'+M+'type') is None:
        return r'\frac{' + get('num') + '}{' + get('den') + '}'
    if name == 'rad':
        degree = get('deg') if node.find(M+'deg') is not None else ''
        return r'\sqrt' + ('['+degree+']' if degree else '') + '{' + get('e') + '}'
    if name in ('sSub', 'sSup', 'sSubSup'):
        base = '{' + get('e') + '}'
        if name != 'sSup':
            base += '_{' + get('sub') + '}'
        if name != 'sSub':
            base += '^{' + get('sup') + '}'
        return base
    raise ChaoxingError('Word 公式超出支持范围，请改用 $$LaTeX$$ 或内嵌图片。')


def pixels(data):
    if len(data) > 5 * MIB:
        raise ChaoxingError('单图不能超过 5 MiB。')
    with Image.open(io.BytesIO(data), formats=['PNG', 'JPEG']) as img:
        if img.width * img.height > 10_000_000 or getattr(img, 'n_frames', 1) != 1:
            raise ChaoxingError('只支持 1000 万像素以内的静态图。')
        return img.convert('RGBA')


def image_key(data):
    img = pixels(data)
    return sha256(str(img.size).encode() + img.tobytes()).hexdigest()


@dataclass
class Document:
    text: list[str] = field(default_factory=list)
    images: list[bytes] = field(default_factory=list)
    image_locations: list[dict] = field(default_factory=list)
    questions: list[PracticeQuestion] = field(default_factory=list)
    missing_analysis: list[int] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)
    digest: str = ''

    def image(self, data, **location):
        if len(self.images) >= 100 or sum(map(len, self.images)) + len(data) > MAX_SIZE:
            raise ChaoxingError('题图超过 100 张或合计超过 12 MiB，请拆分文档。')
        img = pixels(data)
        index = len(self.images) + 1
        self.images.append(data)
        self.image_locations.append(dict(number=index, width=img.width, height=img.height, **location))
        return f'[[img:{index}]]'

    def preview(self, start, limit):
        if not 1 <= limit <= 50 or not 1 <= start <= max(1, len(self.questions)):
            raise ChaoxingError('请按有效题号分批，每批 1–50 题。')
        groups = duplicate_groups(self.questions)
        end = start - 1 + limit
        result = dict(count=len(self.questions), start=start, source_digest=self.digest,
                      questions=[q.model_dump() for q in self.questions[start - 1:end]],
                      next_start=end + 1 if end < len(self.questions) else None,
                      images=self.image_locations, missing_analysis=self.missing_analysis,
                      duplicate_groups=groups, issues=self.issues, local_only=True)
        if groups:
            result.update(question='有重复的题，是否要保留？', default='keep')
        if self.issues:
            result['source_text'] = '\n'.join(self.text)[:60000]
            result['truncated'] = len('\n'.join(self.text)) > 60000
        return result


def _word(data, doc):
    with ZipFile(io.BytesIO(data)) as z:
        if (len(z.infolist()) > 1500 or sum(x.file_size for x in z.infolist()) > 48 * MIB
                or len(set(z.namelist())) != len(z.namelist()) or z.getinfo('word/document.xml').file_size > 6 * MIB):
            raise ChaoxingError('Word 包内容过大或有重名项，请另存为较小的 DOCX。')
        root = fromstring(z.read('word/document.xml'))
        rels = {}
        if 'word/_rels/document.xml.rels' in z.namelist():
            for x in fromstring(z.read('word/_rels/document.xml.rels')):
                if x.get('Type', '').endswith('/image') and x.get('TargetMode', 'Internal') == 'Internal':
                    rels[x.get('Id')] = posixpath.normpath(posixpath.join('word', x.get('Target', ''))).lstrip('/')
        if any(x.tag in (W+'object', W+'pict', W+'tbl', W+'txbxContent', W+'altChunk', W+'del',
                         W+'fldSimple', W+'instrText', W+'sym') for x in root.iter()):
            raise ChaoxingError('含表格、域、修订、旧式图形或特殊字符对象。请先转为普通段落、内嵌图或 $$LaTeX$$。')
        if any(not list(item.iter(A+'blip')) for item in root.iter(W+'drawing')):
            raise ChaoxingError('Word 中有未转成内嵌图片的绘图，请先将图形另存为 PNG 并插回原处。')
        for n, p in enumerate(root.iter(W+'p'), 1):
            pieces = []
            for run in p.iter():
                if run.tag == M+'oMath':
                    pieces.append('$$' + _omml(run) + '$$')
                if run.tag != W+'r':
                    continue
                pos = run.find(W+'rPr/'+W+'vertAlign')
                style = {'superscript': 'sup', 'subscript': 'sub'}.get(pos.get(W+'val') if pos is not None else '')
                for el in run.iter():
                    if el.tag == W+'t' and el.text:
                        pieces.append(f'[[{style}:{el.text}]]' if style else el.text)
                    elif el.tag in (W+'br', W+'cr', W+'tab'):
                        pieces.append(' ' if el.tag == W+'tab' else '\n')
                    elif el.tag == A+'blip':
                        name = rels.get(el.get(R+'embed'), '')
                        if not name.startswith('word/media/') or el.get(R+'link'):
                            raise ChaoxingError('存在外链或无法定位的题图，请改为内嵌 PNG/JPEG。')
                        pieces.append(doc.image(z.read(name), paragraph=n))
            doc.text.extend(''.join(pieces).splitlines())


def _pdf(data, doc):
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(data), strict=True)
    if reader.is_encrypted or not 1 <= len(reader.pages) <= 100:
        raise ChaoxingError('请提供未加密、最多 100 页的 PDF。')
    for i, page in enumerate(reader.pages, 1):
        # PDF 绘制的线条和曲线不在 page.images 中，提示复核，防止漏掉电路图、坐标轴等。
        painted = False

        def check_drawing(op, _args, _cm, _tm):
            nonlocal painted
            if op in (b'S', b's', b'B', b'B*', b'b', b'b*', b'f', b'F', b'f*', b'sh'):
                painted = True

        text = page.extract_text(visitor_operand_before=check_drawing) or ''
        if painted:
            doc.issues.append(f'第 {i} 页有矢量绘图或装饰线，请对照原页，必要时将题图转为内嵌图片后再导入。')
        if not text.strip() or '\ufffd' in text:
            doc.issues.append(f'第 {i} 页无可用文字或乱码，请先 OCR 并核对。')
        doc.text.extend(text.splitlines())
        for pic in page.images:
            doc.image(pic.data, page=i)
    if doc.images:
        doc.issues.append('PDF 的图片位置需按页核对。请在整理好的 quiz 中按实际位置写 [[img:序号]]。')


KINDS = {'单项选择': '单选', '单选': '单选', '多项选择': '多选', '多选': '多选', '判断': '判断',
         '填空': '填空', '简答': '简答', '计算': '简答'}
KIND = '(' + '|'.join(KINDS) + ')题?'
HEADING = re.compile(r'^(?:[一二三四五六七八九十]+[、.．]\s*)?' + KIND + r'(?:\s*[（(].*[）)])?$')
NUMBER = re.compile(r'^\s*(\d{1,3})[、．.](?!\d)\s*(?:【' + KIND + r'】\s*)?(.*)$')
LABEL = re.compile(r'【(参考答案与解析|答案与解析|参考答案|答案解析|解析|答案)】\s*[:：]?|(?:^|\s)(参考答案与解析|答案与解析|参考答案|答案解析|解析|答案)\s*[:：]')
OPTION = re.compile(r'(?:^|\s)([A-H])[.．、]\s*')


def _question(kind, lines, doc, index):
    area = 'stem'
    parts = {'stem': [], 'answer': [], 'analysis': []}
    combined = False
    for line in lines:
        prev = 0
        for m in LABEL.finditer(line):
            parts[area].append(line[prev:m.start()])
            marker = m[1] or m[2]
            area = 'analysis' if marker in ('答案解析', '解析') else 'answer'
            combined |= '与解析' in marker
            prev = m.end()
        parts[area].append(line[prev:])
    content, ans, analysis = (' '.join(x.strip() for x in parts[k] if x.strip()) for k in parts)
    opts = list(OPTION.finditer(content))
    choices = []
    if opts and kind in ('', '单选', '多选'):
        if ''.join(m[1] for m in opts) != 'ABCDEFGH'[:len(opts)]:
            raise ValueError
        choices = [content[m.end():opts[i+1].start() if i+1 < len(opts) else None].strip() for i, m in enumerate(opts)]
        content = content[:opts[0].start()].strip()
        ans = re.sub(r'[,，、\s]', '', ans).upper()
        kind = kind or ('单选' if len(ans) == 1 else '多选')
    if not kind and re.search('_{3,}', content):
        kind = '填空'
    if kind == '填空':
        content = re.sub('_{3,}', '___', content)
        ans = re.split(r'\s*[；;]\s*', ans) if content.count('___') > 1 else [ans]
    if kind == '判断':
        ans = {'对': 'true', '正确': 'true', '√': 'true', '错': 'false', '错误': 'false', '×': 'false'}.get(ans, ans.lower())
    if not analysis:
        if combined and kind == '简答':
            analysis = ans
        else:
            doc.missing_analysis.append(index)
            analysis = '原资料未提供解析。'
    return PracticeQuestion(type=kind, stem=content, choices=choices, answer=ans, explanation=analysis)


def parse_document(doc):
    groups = []
    section = ''
    current = None
    for line in doc.text:
        line = line.strip()
        if not line:
            continue
        heading = HEADING.fullmatch(line)
        m = NUMBER.fullmatch(line)
        if heading:
            section = KINDS[heading[1]]
            current = None
        elif m:
            current = [m[3]]
            groups.append((KINDS.get(m[2], section), current))
        elif current is not None:
            current.append(line)
        elif '[[img:' in line or groups:
            doc.issues.append('存在未归属的段落或图片，请核对原文。')
    if not groups:
        doc.issues.append('未找到带题号的题目，请根据原文整理 quiz。')
    if len(groups) > 500:
        raise ChaoxingError('题量超过 500，请拆分后再读。')
    for i, (kind, lines) in enumerate(groups, 1):
        try:
            doc.questions.append(_question(kind, lines, doc, i))
        except (ValidationError, ValueError):
            doc.issues.append(f'第 {i} 题题型、选项、空数、答案或长度异常，请按原文整理。')
    if len(doc.questions) != len(groups):
        doc.questions.clear()  # 不允许因一题失败而在后续分卷时丢题、错号。
    return doc


def load_document(path):
    source = Path(path)
    ext = source.suffix.lower()
    if (ext not in ('.docx', '.pdf', '.txt') or not source.is_absolute() or str(source).startswith(('//', '\\\\'))
            or (source.drive and any(':' in part for part in source.parts[1:]))
            or source.is_symlink() or not source.is_file()):
        raise ChaoxingError('请给用户指定的本机 DOCX、PDF 或 UTF-8 TXT 文件绝对路径。')
    try:
        with source.open('rb') as stream:
            data = stream.read(MAX_SIZE + 1)
        if not data or len(data) > MAX_SIZE:
            raise ChaoxingError('文档为空或超过 12 MiB，请分卷。')
        doc = Document(digest=sha256(data).hexdigest())
        if ext == '.docx':
            _word(data, doc)
        elif ext == '.pdf':
            _pdf(data, doc)
        else:
            doc.text = data.decode('utf-8-sig').splitlines()
        if sum(map(len, doc.text)) > 300000 or len(doc.text) > 15000:
            raise ChaoxingError('文档正文过长，请分卷。')
        return parse_document(doc)
    except ChaoxingError:
        raise
    except Exception:
        raise ChaoxingError('文档或内嵌图片无法完整读取，请核对格式并另存为 DOCX、文字 PDF 或 UTF-8 TXT。') from None
