"""学习通教师端原生智能导入：识别、图床转存、批量写入。只接受当前课程的新建表单。"""

import json
import re
from uuid import uuid4

from bs4 import BeautifulSoup

from .client import ChaoxingError
from .smart_content import read_images
from .teacher import BASE, TYPES, TeacherCourse, attr, html, json_result

BANK = BASE + '/qbank/'
SMART = BANK + 'smartimport'
SQP = 'https://mooc2-ans.chaoxing.com/sqp/api/'
IMPORT = 'https://mooc1.chaoxing.com/import-export-ans'
NAMES = {'单选': 'QuestionChoice', '多选': 'MultiChoice', '填空': 'QuestionGapFilling',
         '判断': 'QuestionYesNo', '简答': 'QuestionCommon'}


def _encode(payload):
    return json.dumps(payload, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def _confirmed(data, message):
    if data.get('status') is not True:
        raise ChaoxingError(message)
    return data


def _ready_rows(rows, batch, file_id):
    if not isinstance(rows, list) or len(rows) != len(batch.quiz.questions):
        raise ChaoxingError('智能识别题数与原题不符，未加入题库。')
    clean = []
    for i, (row, q) in enumerate(zip(rows, batch.quiz.questions), 1):
        if (not isinstance(row, dict) or row.get('type') != NAMES[q.type]
                or row.get('typeAlias') not in (None, '', q.type+'题') or row.get('imageFileExists') is False
                or any(x.get('notMatch') for x in row.get('lines', []))):
            raise ChaoxingError(f'第 {i} 题题型、图片或段落识别异常，未入库。')
        item = {k: row[k] for k in ('content', 'type', 'typeAlias', 'answerKey', 'answerValue', 'answer') if k in row}
        if q.choices:
            item['options'] = [dict(name=x['name'], value=x['value']) for x in row['options']]
        fields = [item['content'], item.get('answerKey', ''), *item.get('answer', []),
                  *(x['value'] for x in item.get('options', []))]
        for value in fields:
            for tag in BeautifulSoup(value, 'html.parser').find_all():
                if tag.name in ('sup', 'sub', 'p', 'br', 'span') and not tag.attrs:
                    continue
                if (tag.name != 'img' or not file_id or set(tag.attrs) - {'src', 'style', 'height', 'width'}
                        or not re.fullmatch('/sqp/imgV2[?]f=' + re.escape(file_id) +
                                            r'\.file%2[Ff][\w-]+\.(?:png|jpe?g)', tag.get('src', ''), re.I)):
                    raise ChaoxingError(f'第 {i} 题含无法确认的图片或格式，未入库。')
                if 'style' in tag.attrs and tag['style'].replace(' ', '') != 'vertical-align:middle;':
                    raise ChaoxingError(f'第 {i} 题含不支持的题图样式。')
        clean.append(item)
    return clean


def payload(batch, points):
    # 右侧校正区按已核对的原始标点、空数、上下标还原，用白名单重新构造 HTML。
    result = []
    for i, q in enumerate(batch.quiz.questions):
        def rich(value):
            return '<p>' + batch.rich(value) + '</p>'
        item = dict(id=i, type=int(TYPES[q.type]), name=q.type+'题', typeAlias=q.type+'题',
                    content=rich(q.stem), analysis=rich(q.explanation))
        if points:
            item['score'] = points
        if q.choices:
            item['answer'] = [dict(name=k, content=rich(v), isanswer=k in q.answer)
                              for k, v in zip('ABCDEFGH', q.choices)]
        elif q.type == '填空':
            item['answer'] = [dict(name=str(k), content=rich(v)) for k, v in enumerate(q.answer, 1)]
        else:
            item['answer'] = [dict(answer=(q.answer == 'true') if q.type == '判断' else rich(q.answer))]
        result.append(item)
    return result


class SmartImport(TeacherCourse):
    def _send(self, url, *, params=None, data=None, files=None):
        if url not in (SQP+'upload', SQP+'parse', SQP+'fiximage', IMPORT+'/import/import-question'):
            raise ChaoxingError('不支持该导入目标。')
        try:
            response = self.client.request('POST' if data is not None else 'GET', url,
                                           headers={'Referer': SMART, 'X-Requested-With': 'XMLHttpRequest'},
                                           params=params, data=data, files=files, expected_uid=self.uid,
                                           max_bytes=6*1024*1024, timeout=45, follow_redirects=False)
            return json_result(response)
        except Exception:
            raise ChaoxingError('智能导入请求中断或返回异常，请回读当前课程，不要重复提交。') from None

    def form(self, destination):
        flags = dict(createWorkLibrary=destination == 'homework', createPaperLibrary=destination == 'paper')
        params = dict(self.ctx, **{k: 'true' for k, v in flags.items() if v})
        if destination == 'bank':
            params.update(qbanksystem=0, microTopicId=0)
        page = html(self.request(SMART, BANK+'questionlist', params=params))
        expected = dict(self.ctx, moocImportExportUrl=IMPORT, paperLibraryId='0', workLibraryId='',
                        groupId='0', importDirId='', initStatus='', pMessage='', microTopicId='0',
                        **{k: str(v).lower() for k, v in flags.items()})
        for key, val in expected.items():
            fields = page.select('#' + key)
            if len(fields) != 1 or fields[0].get('value') != val:
                raise ChaoxingError('智能导入新建表单与目标不符：' + key)
        if not page.select_one('[onclick="app.reparse()"]') or not page.select_one('[onclick*="confirmImport"]'):
            raise ChaoxingError('当前课程没有可用的智能导入入口。')
        return attr(page, '#importQuestionEnc')

    def recognize(self, batch):
        args = dict(isParseLatexFormula='true', isParseLatexCode='false')
        file_id = ''
        if batch.word:
            mime = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
            result = self._send(SQP+'upload', params=self.ctx,
                                data=dict(isParseLatexFormula='true', isFormulaImageOcr='false'),
                                files={'file': ('questions.docx', batch.word_bytes(), mime)})
            file_id = _confirmed(result, '学习通未确认 Word 上传。').get('crc', '')
            if not re.fullmatch('[a-fA-F0-9]{32}', file_id):
                raise ChaoxingError('未得到本次 Word 的识别编号。')
            result = self._send(SQP+'parse', params=dict(self.ctx, file=file_id, **args))
        else:
            source = ''.join('<p>' + batch.rich(line) + '</p>' for line in batch.lines)
            result = self._send(SQP+'parse', params=self.ctx, data=dict(args, html=source))
        rows = _confirmed(result, '学习通智能识别未成功。').get('paper')
        clean = _ready_rows(rows, batch, file_id)
        if batch.assets:
            result = self._send(SQP+'fiximage', params=self.ctx, data=dict(paper=_encode(clean)))
            rows = _confirmed(result, '学习通未确认图片转存。').get('paper')
            if not isinstance(rows, list) or len(rows) != len(clean) or any(
                    r.get('type') != q['type'] for r, q in zip(rows, clean)):
                raise ChaoxingError('转存图片后题目数量或题型改变。')
        batch.validate_recognition(rows, read_images(self))

    def insert(self, batch, destination, pid, form, points):
        data = dict(courseId=self.ctx['courseid'], cpi=self.ctx['cpi'], pid=pid, isMutex=0,
                    enc=form, insertQuestion='true', paperLibraryId=0, workLibraryId='',
                    createWorkLibrary=str(destination == 'homework').lower(),
                    createPaperLibrary=str(destination == 'paper').lower(), needQid='false',
                    uuid=str(uuid4()), microTopicId=0, groupId=0, initStatus='',
                    qjson=_encode(payload(batch, points if destination == 'paper' else (5 if destination == 'homework' else 0))))
        return self._send(IMPORT+'/import/import-question', data=data)
