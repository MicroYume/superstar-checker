"""在教师端作业库新建百分制作业。每题按新建表单写入，回读时逐题校对。"""

import re

from bs4 import BeautifulSoup

from .client import ChaoxingError
from .teacher import BASE, TYPES, WRITE_LOCK, TeacherCourse, attr, check_name, html, json_result, rich_text

WORK = BASE + '/work'
LIB = WORK + '/library'
EDIT = WORK + '/goToWorkEditor'


def _fields(page):
    return {i['name']: i.get('value', '') for i in page.select('input[name]:not([disabled])')
            if i.get('type') not in ('checkbox', 'radio', 'file', 'button', 'submit')}


def question_data(q):
    data = dict(content=rich_text(q.stem), answerAnalysis=rich_text(q.explanation), updateSignal='true')
    if q.choices:
        data.update({letter: rich_text(v) for letter, v in zip('ABCDEFGH', q.choices)})
        data['defAnswer'] = list(q.answer)
    elif q.type == '判断':
        data['answerForTF'] = q.answer
    elif q.type == '填空':
        data.update({str(i): rich_text(a) for i, a in enumerate(q.answer, 1)})
        data['wrapAnswer'] = '★'.join(rich_text(a) for a in q.answer)
    else:
        data['answer'] = rich_text(q.answer)
    return data


def _normal(text):
    return ' '.join(text.split())


def _value(page, key, read=None):
    field = page.find('textarea', attrs={'name': key})
    if field is None:
        return ''
    text = field.get_text().strip()
    if read is not None:
        from .smart_content import as_text
        return as_text(BeautifulSoup(text, 'html.parser'), read)
    if re.search(r'<(?:p|br|span|div)\b', text, re.I):
        text = BeautifulSoup(text, 'html.parser').get_text(' ')
    return _normal(text)


def verify_question(page, q, read=None):
    if _value(page, 'content', read) != _normal(q.stem) or _value(page, 'answerAnalysis', read) != _normal(q.explanation):
        return False
    if q.choices:
        checked = ''.join(i.get('value', '') for i in page.select('input[name=defAnswer][checked]'))
        return (checked == q.answer and len(page.select('input[name=defAnswer]')) == len(q.choices)
                and all(_value(page, k, read) == _normal(v) for k, v in zip('ABCDEFGH', q.choices)))
    if q.type == '判断':
        return bool(page.select_one(f'.check_answer[onclick*="checkTrueFalse({q.answer})"]'))
    if q.type == '填空':
        return (len(page.select('textarea[id^=xuan]')) == len(q.answer)
                and all(_value(page, str(i), read) == _normal(v) for i, v in enumerate(q.answer, 1)))
    return _value(page, 'answer', read) == _normal(q.answer)


class Homework(TeacherCourse):
    grading = '0'  # 手工新建默认百分制；智能导入采用按题计分。

    def __init__(self, client, course_name, course_id=''):
        super().__init__(client, course_name, course_id)
        classes = self.course['classes']
        if not classes or not re.fullmatch('[0-9]+', classes[0]['class_id']):
            raise ChaoxingError('未找到有效的教学班，停止操作。')
        self.ctx['clazzid'] = classes[0]['class_id']

    def library(self, title, inventory=None, *, root=False):
        page = html(self.request(LIB, BASE + '/mycourse/tch', params=dict(self.ctx, v=0, selectClassid=0,
                                                                         perspectiveType=0, search='' if root else title)))
        if any(attr(page, '#' + k) != v for k, v in self.ctx.items()) or attr(page, '#directoryid') != '0':
            raise ChaoxingError('作业库课程或目录不匹配。')
        if not page.select_one('[onclick^=creatWork]'):
            raise ChaoxingError('该课程没有新建作业权限。')
        pages = page.select_one('#totalPage')
        if not pages or pages.get('value') not in ('0', '1'):
            raise ChaoxingError('作业库查重结果不完整，请使用更具体的标题。')
        found = []
        for row in page.select('ul.lib-td'):
            if inventory is not None:
                inventory.add(row.get('data', ''))
            label = row.select_one('.rename_title')
            if not label or label.get('title', '').strip() != title:
                continue
            wid = row.get('data', '')
            if not re.fullmatch('[a-fA-F0-9]{32}', wid) or row.get('data-can-edit') != 'true':
                raise ChaoxingError('该标题已占用，或作业不可编辑。')
            num = row.select_one('.dataHead_questionNum')
            score = row.select_one('.dataHead_score')
            found.append(dict(work_id=wid, title=title,
                              count=int(num.text.strip()) if num and num.text.strip().isdigit() else None,
                              score=score.get_text(strip=True) if score else None,
                              can_publish=bool(row.select_one('a[onclick^=checkQuestion]'))))
        if len(found) > 1:
            raise ChaoxingError('同名作业不止一份，请先核实作业库。')
        return found[0] if found else None

    def editor(self, wid=''):
        args = dict(self.ctx, mooc=1, workid=wid)
        if not wid:
            args.pop('cpi')
            args.update(directoryid=0, built=1)
        page = html(self.request(EDIT, LIB, params=args))
        form = page.select_one('#workForm')
        if form is None or not page.select_one('[onclick="saveWork(0);"]'):
            raise ChaoxingError('缺少教师作业编辑表单。')
        data = _fields(form)
        if (not all(data.get(k) == v for k, v in self.ctx.items()) or data.get('workid') != wid
                or data.get('grading') != self.grading
                or any(data.get(k) != '0' for k in ('directoryid', 'fromChapter', 'questionGroup'))):
            raise ChaoxingError('作业表单与目标课程、作业或计分设置不匹配。')
        return page, data

    def detail(self, typ, qid, new=False):
        args = dict(self.ctx, type=typ, grading=int(self.grading), questionid=qid, courseQuestionTypeId=typ)
        if new:
            args['newCreate'] = 1
        return html(self.request(WORK + '/viewLibraryRelationQuestionDetail', EDIT, params=args))

    def verify(self, row, quiz, read=None):
        total = 100 if self.grading == '0' else 5 * len(quiz.questions)
        if row['count'] != len(quiz.questions) or row['score'] not in (str(total), str(total) + '.0'):
            return dict(verified=False, message='题量或总分与预期不符。', verified_count=0,
                        unmatched_numbers=list(range(1, len(quiz.questions)+1)),
                        platform_positions=[None] * len(quiz.questions))
        page, data = self.editor(row['work_id'])
        if data.get('title') != quiz.title:
            raise ChaoxingError('回读标题不符。')
        remaining = list(enumerate(quiz.questions, 1))
        positions = [None] * len(remaining)
        seen = set()
        for group in page.select('#questionList .catalogDiv'):
            typ = attr(group, 'input[name=qTypeValue]')
            for item in group.select('li[id]'):
                if len(seen) >= len(quiz.questions) or item['id'] in seen or not item['id'].isdecimal():
                    raise ChaoxingError('回读题目编号或数量异常。')
                seen.add(item['id'])
                detail = self.detail(typ, item['id'])
                for index, q in remaining:
                    if TYPES[q.type] == typ and verify_question(detail, q, read):
                        remaining.remove((index, q))
                        positions[index-1] = len(seen)
                        break
        return {'verified': not remaining, 'verified_count': len(quiz.questions)-len(remaining),
                'platform_positions': positions,
                'unmatched_numbers': [i for i, _ in remaining]}

    def append(self, data, q, relation):
        typ = TYPES[q.type]
        args = {k: data[k] for k in ('workid', 'directoryid', 'grading', 'questionGroup', 'title')}
        args.update(self.ctx, originType=typ, courseQuestionTypeId=typ, relationid=relation)
        result = json_result(self.request(WORK + '/questionInit', EDIT, data=args))
        wid, rel, qid = (str(result.get(key, '')) for key in ('workid', 'relationid', 'questionid'))
        if (result.get('status') not in (True, '1') or not re.fullmatch('[a-fA-F0-9]{32}', wid)
                or (data['workid'] and data['workid'] != wid) or not rel.isdecimal() or not qid.isdecimal()):
            raise ChaoxingError('学习通未确认新建题目。')
        data['workid'] = wid
        page = self.detail(typ, qid, True)
        if not page.select_one('textarea#content') or not page.select_one('textarea#answerAnalysis'):
            raise ChaoxingError('题目编辑表单不完整。')
        values = dict(_fields(page), **data)
        values.update(type=typ, typeName=q.type + '题', courseQuestionTypeId=typ,
                      workLibraryRelationid=rel, questionid=qid)
        values.update(question_data(q))
        saved = json_result(self.request(WORK + '/toEditWorkQuestion', EDIT, data=values))
        if saved.get('success') is not True or str(saved.get('questionid')) != qid or saved.get('workLibraryid') != wid:
            raise ChaoxingError('学习通未确认题目保存，已停止。')
        return rel

    def finish(self, data):
        result = json_result(self.request(WORK + '/check/question', EDIT, params=dict(self.ctx, workid=data['workid'])))
        if str(result.get('status')) != '1':
            raise ChaoxingError('学习通题目检查未通过，未完成作业入库。')
        args = {k: data[k] for k in ('workid', 'title', 'grading', 'directoryid', 'questionGroup')}
        args.update(self.ctx, workStatus=0)
        return json_result(self.request(WORK + '/save-work', EDIT, params=args)).get('status') is True


def create_homework(client, course_name, quiz, course_id='', confirm=False, keep_duplicates=None):
    from .practice import resolve_duplicates
    quiz, prompt = resolve_duplicates(quiz, keep_duplicates)
    if prompt:
        return prompt
    title = check_name(quiz.title)
    for q in quiz.questions:
        if q.type == '填空' and any('★' in v for v in q.answer):
            raise ChaoxingError('填空答案不能含平台分隔符 ★。')
    with WRITE_LOCK:
        api = Homework(client, course_name, course_id)
        row = api.library(title)
        if row:
            return dict(row, status='already_exists', **api.verify(row, quiz))
        page, data = api.editor()
        for q in quiz.questions:
            if not page.select_one(f'.addQuestionBtn[value="{TYPES[q.type]}"][systemtype="1"]'):
                raise ChaoxingError('该作业不支持所选题型。')
        if not confirm:
            return dict(status='preview', title=title, count=len(quiz.questions), message='仅预览，尚未写入作业库。')
        data['title'] = title
        relations = {}
        done = 0
        try:
            for q in quiz.questions:
                relations[q.type] = api.append(data, q, relations.get(q.type, 0))
                done += 1
            accepted = api.finish(data)
            row = api.library(title)
            if row and row['work_id'] == data['workid']:
                check = api.verify(row, quiz)
                status = 'saved' if accepted else 'found_on_readback'
                return dict(row, status=status if check['verified'] else 'mismatch', **check)
            raise ChaoxingError('作业库未找到唯一匹配的新增作业。')
        except (ChaoxingError, ValueError, KeyError) as exc:
            return {'status': 'unverified', 'verified': False, 'title': title, 'saved_questions': done,
                    'work_id': data.get('workid'), 'reason': str(exc) if isinstance(exc, ChaoxingError) else '表单异常',
                    'message': '可能已有部分内容。先用 get_teacher_homework 回读，勿自动重建。'}
