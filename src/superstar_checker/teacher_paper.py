"""仅在本人试卷库新建普通试卷。没有发布、作答、交卷或修改已有试卷的入口。"""

import re
from uuid import uuid4

from .client import ChaoxingError
from .teacher import TYPES, WRITE_LOCK, attr, check_name, html, json_result, rich_text
from .teacher_paper_read import EXAM, LIBRARY, PaperLibrary, verify_questions

EDITOR = EXAM + 'create-exampaper'
# 只接受普通题型；表单按钮和请求目标分别校验，绝不执行页面脚本。
_FORMS = {
    '单选': ('editSingleChoiceV2()', 'editPaperSingleChoiceV2'),
    '多选': ('editMultipleChoiceV2()', 'editPaperMultipleChoiceV2'),
    '填空': ('editGapFillV2()', 'editPaperBlankFillingV2'),
    '判断': ('editTFNG()', 'editPaperTrueFalseV2'),
    '简答': ('editSAQS(realEditSAQS)', 'editPaperAnswerV2'),
}


def _id(value):
    if type(value) not in (str, int) or not re.fullmatch('[1-9][0-9]{0,18}', str(value)):
        raise ChaoxingError('学习通未返回有效的试卷、题组或题目编号。')
    return str(value)


def _validate(quiz, points):
    title = check_name(quiz.title, 50)
    if re.search(r'[\U00010000-\U0010ffff\u2300-\u23ff]', title):
        raise ChaoxingError('试卷标题不支持表情或特殊符号。')
    if type(points) is not int or not 1 <= points <= 100:
        raise ChaoxingError('每题分值须为 1–100 的整数。')
    for q in quiz.questions:
        if q.type == '填空' and any('★' in v for v in q.answer):
            raise ChaoxingError('填空答案不能含平台分隔符 ★。')
    return title


def _values(question):
    if question.choices:
        values = {letter: rich_text(value) for letter, value in zip('ABCDEFGH', question.choices)}
        values['defAnswer'] = ','.join(question.answer)
        return values
    if question.type == '判断':
        return {'answer': question.answer}
    if question.type == '填空':
        return dict(answer='★'.join(rich_text(v) for v in question.answer), isMutex='',
                    blankSubject=0, standardId=0, blankScores='')
    return dict(answer=rich_text(question.answer), standardId=0, wordMinNum=0, wordnum=0,
                scorePoints='', useAi=0, autoScore=0, promptId=-1)


class PaperWriter(PaperLibrary):
    def allocate(self):
        # 平台用 GET 创建空卷，这一步有副作用，不能重试或用于预览。
        params = dict(courseid=self.ctx['courseid'], clazzid='-1', pid=0, parallelpaper=0)
        result = json_result(self.request(EXAM + 'createAnEmptyPaper', LIBRARY, params=params))
        if result.get('status') is False:
            raise ChaoxingError('平台拒绝创建试卷。')
        return _id(result.get('paperId'))

    def prepare(self, paper_id, quiz):
        ctx = dict(self.ctx, paperid=paper_id)
        page = html(self.request(EDITOR, LIBRARY, params=dict(ctx, isCustomPaper='false')))
        expected = dict(ctx, questionGroup='0', groupMode='0', isGroupPaper='false', qbanksystem='0')
        count = page.select_one('#totalQuestionNum')
        if (any(attr(page, '#' + k) != v for k, v in expected.items())
                or not count or count.get_text(strip=True) != '0' or page.select_one('.quesTypeBlock li[id]')
                or not page.select_one('.completeBtn[onclick^="saveFinish("]')
                or not page.select_one('input#examPaperTitle')):
            raise ChaoxingError('未识别出本次新建的普通空卷，停止写入。')
        if len(quiz.title) > int(_id(attr(page, '#maxPaperTitleLength'))):
            raise ChaoxingError('标题超过该课程的试卷名称上限。')
        for q in quiz.questions:
            selector = f'.singleTypeButton span[systemtype="1"][value="{TYPES[q.type]}"]'
            if not page.select_one(selector):
                raise ChaoxingError(f'该课程未提供标准{q.type}题入口。')
        is_open = attr(page, '#isOpen')
        if is_open not in ('0', '1'):
            raise ChaoxingError('试卷编辑状态异常。')
        result = json_result(self.request(EXAM + 'update-exampaper-title', EDITOR, data=dict(ctx, title=quiz.title)))
        if result.get('status') is not True:
            raise ChaoxingError('学习通未确认试卷标题。')
        return is_open

    def append(self, paper_id, question, points, is_open, groups, seen):
        typ = TYPES[question.type]
        # 新题型用临时分组标识，同一题型的后续题使用平台返回的正式题组编号。
        init = dict(self.ctx, paperid=paper_id, relationid=groups.get(typ) or str(uuid4()),
                    qtype=typ, courseQuestionTypeId=0, groupId=0)
        result = json_result(self.request(EXAM + 'add-empty-paperquestion', EDITOR, data=init))
        data = result.get('data')
        if result.get('status') is not True or not isinstance(data, dict):
            raise ChaoxingError('学习通未确认新建试题。')
        relation = _id(data.get('paperLibraryRelationId'))
        qid = _id(data.get('paperQuestionId'))
        if (qid in seen or groups.get(typ, relation) != relation
                or typ not in groups and relation in groups.values()):
            raise ChaoxingError('题目编号重复或题组发生变化。')
        groups[typ] = relation
        seen.add(qid)
        args = dict(self.ctx, paperid=paper_id, qtype=typ, questionid=qid, edit='true')
        page = html(self.request(EXAM + 'toHandAddPaperQuestion', EDITOR, params=args))
        action, endpoint = _FORMS[question.type]
        if (attr(page, '#questiontype') != typ or not page.select_one('textarea#content')
                or not page.select_one('textarea#answerAnalysis')
                or attr(page, '.savebtn', 'onclick').rstrip(';') != action):
            raise ChaoxingError('试题编辑表单或题型不匹配。')
        easy = attr(page, '#easy option[selected]')
        difficulty = attr(page, '#difficulty')
        if easy not in ('0', '1', '2') or not re.fullmatch(r'0(?:\.\d+)?|1(?:\.0+)?', difficulty):
            raise ChaoxingError('试题默认难度不明确。')
        values = dict(paperid=paper_id, courseid=self.ctx['courseid'], isOpen=is_open, score=points,
                      content=rich_text(question.stem), answerAnalysis=rich_text(question.explanation),
                      easy=easy, difficulty=difficulty, topicId='', labelIdArr='', schoolTopicIds='',
                      targetData='', typeId=relation, questionId=qid, type=typ, **_values(question))
        saved = json_result(self.request(EXAM + endpoint, EDITOR, data=values))
        if saved.get('status') in (False, 'error') or _id(saved.get('paperQuestionId')) != qid:
            raise ChaoxingError('学习通未确认该题已保存。')

    def check(self, paper_id):
        args = {'courseid': self.ctx['courseid'], 'cpi': self.ctx['cpi'], 'paperid': paper_id,
                'from-edit': 'true', 'checkType': 0}
        result = json_result(self.request(EXAM + 'check-question-answer', EDITOR, params=args))
        if result.get('status') is not True:
            raise ChaoxingError('学习通试卷答案检查未通过。')


def _verify(api, row, quiz, points, status):
    page = api.detail(row)
    check = verify_questions(page, row, quiz, points)
    if status == 'saved' and (not check['verified'] or row['publish_count'] != 0):
        status = 'mismatch'
    return dict(row, status=status, **check, **api.practice(row, page))


def create_exam_paper(client, course_name, quiz, course_id='', points_per_question=5, confirm=False, keep_duplicates=None):
    from .practice import resolve_duplicates
    quiz, prompt = resolve_duplicates(quiz, keep_duplicates)
    if prompt:
        return prompt
    title = _validate(quiz, points_per_question)
    with WRITE_LOCK:
        api = PaperWriter(client, course_name, course_id)
        row = api.lookup(title, creating=True)
        if row:
            return _verify(api, row, quiz, points_per_question, 'already_exists')
        if not confirm:
            return dict(status='preview', title=title, count=len(quiz.questions),
                        score=points_per_question * len(quiz.questions), points_per_question=points_per_question,
                        message='未写入。确认后只建普通试卷，不发放考试。学习通默认将新题保存到课程题库。')
        paper_id = None
        saved = 0
        stage = '创建空卷'
        try:
            paper_id = api.allocate()
            stage = '核对空卷并命名'
            is_open = api.prepare(paper_id, quiz)
            groups, seen = {}, set()
            for number, question in enumerate(quiz.questions, 1):
                stage = f'保存第 {number} 题'
                api.append(paper_id, question, points_per_question, is_open, groups, seen)
                saved += 1
            stage = '检查试卷答案'
            api.check(paper_id)
            stage = '回读试卷库与详情'
            row = api.lookup(title)
            if not row or row['paper_id'] != paper_id:
                raise ChaoxingError('试卷库未找到本次新建的唯一试卷。')
            return _verify(api, row, quiz, points_per_question, 'saved')
        except (ChaoxingError, ValueError, KeyError, TypeError) as exc:
            return dict(status='unverified', verified=False, title=title, paper_id=paper_id,
                        stage=stage, saved_questions=saved,
                        reason=str(exc) if isinstance(exc, ChaoxingError) else '试卷表单异常。',
                        message='可能已生成空卷或部分题目。先用 get_teacher_paper 回读，并核对试卷库中的新建试卷，勿自动重建。')
