"""教师试卷库回读、逐题核对和学习通原生「模拟学生作答」入口核验。"""

import re
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

from .client import ChaoxingError
from .teacher import BASE, TeacherCourse, attr, check_name, html
from .work import MOOC1

EXAM = BASE + '/exam/'
LIBRARY = EXAM + 'paperlist'
LOOK = EXAM + 'lookpaper'
BROWSE = MOOC1 + '/mooc-ans/exam/test/reVersionTestStartNew-browse'


def _number(text, *, integer=False):
    text = text.strip()
    if not re.fullmatch(r'[0-9]{1,8}' if integer else r'[0-9]{1,8}(?:\.[0-9]{1,6})?', text):
        raise ChaoxingError('试卷题量、分值或发放次数无法核实。')
    return int(text) if integer else Decimal(text)


def _norm(text):
    return ' '.join(text.split())


def _text(node):
    return _norm(node.get_text(' ', strip=True)) if node else ''


def _row(item, label, title, uid):
    key = item.get('data', '')
    if (not re.fullmatch(r'[1-9][0-9]{0,18}', key) or label.get('id') != 'paperTitle_' + key
            or item.get('createruid') != uid or not item.select_one('.paperType0')
            or not re.fullmatch(r"paperLibLookPaper\(\s*0\s*,\s*" + key + r"\s*,\s*'0'\s*\)\s*;?",
                                label.get('onclick', '').strip())):
        raise ChaoxingError('同名记录不属于本人或并非普通试卷，请在试卷库核实。')
    cols = item.select(':scope > li.dataBody_read')
    if len(cols) != 2:
        raise ChaoxingError('试卷库未提供完整的题量和总分。')
    return dict(paper_id=key, title=title, count=_number(_text(cols[0]), integer=True),
                score=float(_number(_text(cols[1]))),
                publish_count=_number(_text(item.select_one('li.dataBody_down.wid_bf_6')), integer=True))


def _simulation_args(page, row, ctx):
    links = page.select('a[href]:has(.exam_simulate)')
    expected = dict(courseId=ctx['courseid'], paperId=row['paper_id'], cpi=ctx['cpi'], ut='t', newStyle='1')
    if len(links) != 1:
        return None
    try:
        link = urlsplit(links[0]['href'])
        params = parse_qs(link.query, keep_blank_values=True, strict_parsing=True, max_num_fields=5)
    except ValueError:
        return None
    if (link._replace(query='').geturl() != BROWSE
            or params != {k: [v] for k, v in expected.items()}):
        return None
    # 只按固定地址和已核实的参数读取教师浏览模式。不跟随页面提供的跳转。
    return expected


def _answers(block, kind):
    if kind == '填空':
        return [_text(v) for v in block.select('.tk_answer_row .ans-wid-cRight')]
    if kind == '简答':
        return _text(block.select_one('.answer_tit .ans-wid-cRight'))
    value = _text(block.select_one('.answer_tit p'))
    if kind == '判断':
        return {'对': 'true', '错': 'false', '正确': 'true', '错误': 'false'}.get(value)
    return re.sub(r'[,，\s]', '', value)


def _matches(stem, q, points):
    badge = stem.select_one(':scope > .colorShallow')
    info = re.fullmatch(r'[（(](单选|多选|填空|判断|简答)题[，,]\s*([0-9.]+)分[）)]', _text(badge))
    if not info or info[1] != q.type or _number(info[2]) != points:
        return False
    # 题号和分值由平台单独渲染，题干本身也可能以数字开头。
    content = _norm(' '.join(_text(p) for p in stem.select(':scope > p')))
    if content != _norm(q.stem):
        return False
    part = stem.find_next_sibling()
    if q.choices:
        if not part or 'stem_answer' not in part.get('class', []):
            return False
        choices = part.select('.choice_option')
        if len(choices) != len(q.choices):
            return False
        for letter, item, choice in zip('ABCDEFGH', choices, q.choices):
            if (_text(item.select_one('.num_option')).rstrip('.') != letter
                    or _text(item.select_one('.answer_p')) != _norm(choice)):
                return False
        part = part.find_next_sibling()
    if not part or 'answerDiv' not in part.get('class', []):
        return False
    expected = [_norm(v) for v in q.answer] if isinstance(q.answer, list) else _norm(q.answer)
    explanations = [el.select_one('.p_764') for el in part.select('.complete_bom')
                    if _text(el.select_one('.wid70_sp')).rstrip(':：') == '答案解析']
    return (len(explanations) == 1 and _text(explanations[0]) == _norm(q.explanation)
            and _answers(part, q.type) == expected)


def verify_questions(page, row, quiz, points):
    stems = page.select('.lookTask .typeDiv .stem_con')
    remaining = dict(enumerate(quiz.questions, 1))
    positions = [None] * len(remaining)
    for pos, stem in enumerate(stems, 1):
        match = next((i for i, q in remaining.items() if _matches(stem, q, points)), None)
        if match is not None:
            positions[match-1] = pos
            remaining.pop(match)
    count = len(quiz.questions)
    return dict(verified=not remaining and len(stems) == row['count'] == count and row['score'] == count * points,
                verified_count=count - len(remaining), unmatched_numbers=list(remaining), platform_positions=positions)


class PaperLibrary(TeacherCourse):
    def __init__(self, client, course_name, course_id=''):
        super().__init__(client, course_name, course_id)
        # 教师试卷库使用全课程视角；没有班级发放参数。
        self.ctx.update(clazzid='-1', ut='t')

    def _scan(self, title, sw, inventory=None, new_paper=None):
        start = 0
        seen = set()
        found = None
        for _ in range(20):
            params = dict(self.ctx, sw=sw, start=start, size=50, pid=0, topicid=0, perspectiveType=0)
            page = html(self.request(LIBRARY, EXAM + 'test', params=params))
            fields = dict(courseId=self.ctx['courseid'], cpi=self.ctx['cpi'], curPersonUid=self.uid,
                          classId='-1', ut='t', pid='0', start=str(start), status='0', topicid='0', perspectiveType='0')
            search = page.select_one('#qform #sw')
            if (not search or search.get('value') != sw or not page.select_one('.paperlist .dataBody')
                    or any(attr(page, '#' + k) != v for k, v in fields.items())):
                raise ChaoxingError('试卷库账号、课程、目录或搜索条件不符。')
            if not start:
                can_create = bool(page.select_one('[onclick*="chooseCreatePaperPop"]')
                                  and page.select_one('#chooseCreatePaperPop .grade_check[value="0"]'))
            rows = page.select('.paperlist .dataBody ul.dataBody_td')
            size = _number(attr(page, '#size'), integer=True)
            if not size or len(rows) > size or (not rows and not page.select_one('.paperlist .dataBody .nullPage')):
                raise ChaoxingError('试卷库没有返回明确的分页结果。')
            for item in rows:
                label = item.select_one('a.rename_title[title]')
                key = (item.get('type'), item.get('data'))
                if not label or not key[1] or key in seen:
                    raise ChaoxingError('试卷库记录缺失或分页重复，无法安全查重。')
                seen.add(key)
                if inventory is not None:
                    inventory.add(key[1])
                if new_paper and key[1] == new_paper['paper_id']:
                    candidate = _row(item, label, label['title'], self.uid)
                    if candidate['publish_count'] or any(candidate[k] != v for k, v in new_paper.items()):
                        raise ChaoxingError('新增试卷已发放或题量、总分不符，未命名。')
                if label['title'].strip() == title:
                    if found:
                        raise ChaoxingError('同名试卷不止一份，请在试卷库核对。')
                    found = _row(item, label, title, self.uid)
            if len(rows) < size:
                return found, can_create
            start += size
        raise ChaoxingError('试卷库分页过多，未完成查重，停止操作。')

    def lookup(self, title, *, creating=False, inventory=None, new_paper=None):
        # 标题索引可能晚于新卷写入。搜索覆盖其他目录，同时独立检查新卷所在的根目录。
        search, _ = self._scan(title, title)
        root, can_create = self._scan(title, '', inventory, new_paper)
        if search and root and search['paper_id'] != root['paper_id']:
            raise ChaoxingError('搜索结果与根目录出现不同的同名试卷，请在试卷库核对。')
        if creating and not (root or search or can_create):
            raise ChaoxingError('当前课程不支持手动创建普通试卷。')
        return root or search

    def detail(self, row):
        page = html(self.request(LOOK, LIBRARY, params=dict(self.ctx, paperid=row['paper_id'])))
        stats = page.select('.lookTask .volumeLookDetails .colorBlue')
        if (len(stats) != 2 or _text(page.select_one('.lookTask .lookTit')) != _norm(row['title'])
                or _number(_text(stats[0]), integer=True) != row['count']
                or _number(_text(stats[1])) != Decimal(str(row['score']))):
            raise ChaoxingError('试卷详情与试卷库的标题、题量或总分不一致。')
        return page

    def practice(self, row, page):
        args = _simulation_args(page, row, self.ctx)
        if not args or not row['count']:
            return {'practice_ready': False, 'practice_note': '没有找到与该卷匹配的模拟学生作答入口。'}
        try:
            result = self.client.request('GET', BROWSE, params=args, headers={'Referer': LOOK},
                                         expected_uid=self.uid, max_bytes=6 * 1024 * 1024, timeout=25)
            preview = html(result)
            info = _text(preview.select_one('.FullfanyaMarking .mark_info'))
            count = re.search(r'题量\s*[:：]\s*([0-9]+)', info)
            score = re.search(r'满分\s*[:：]\s*([0-9.]+)', info)
            if (attr(preview, '#teacherBrowseMode') == 'true' and attr(preview, '#paperId') == row['paper_id']
                    and attr(preview, '#courseId') == self.ctx['courseid'] and count and score
                    and _number(count[1], integer=True) == row['count'] == len(preview.select('.topicNumber_list li'))
                    and _number(score[1]) == Decimal(str(row['score']))
                    and preview.select_one('.FullfanyaMarking form#submitTest')
                    and preview.select_one('a[onclick^="topreview("]')):
                return dict(practice_ready=True, practice_entry='考试 → 试卷库 → ' + row['title'] + ' → 模拟学生作答')
        except ChaoxingError:
            pass
        return dict(practice_ready=False, practice_note='未核实教师模拟页的身份、题量和分值，请稍后重新查询。')


def get_teacher_paper(client, course_name, title, course_id='', check_practice=False):
    api = PaperLibrary(client, course_name, course_id)
    row = api.lookup(check_name(title))
    if row and check_practice:
        row.update(api.practice(row, api.detail(row)))
    return {'found': bool(row), 'paper': row}
