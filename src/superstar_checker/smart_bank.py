"""从教师题库目录和详情独立回读，按题目多重集比较（保留重复题的份数）。"""

import re
import time

from .client import ChaoxingError
from .smart_content import as_text, read_images
from .smart_platform import BANK, SmartImport
from .teacher import TYPES, attr, html, json_result


def _bank_question(page, read):
    stem = page.select_one('.ans-cc .eidt_stem .stem_con')
    badge = stem.select_one(':scope > .colorShallow') if stem else None
    hint = badge.get_text(strip=True).strip('()（）') if badge else ''
    if not hint.endswith('题') or hint[:-1] not in TYPES:
        return None
    kind = hint[:-1]
    badge.decompose()
    analysis = [el.select_one('.p_764') for el in page.select('.complete_bom')
                if el.select_one('.wid70_sp') and el.select_one('.wid70_sp').get_text(strip=True).rstrip(':：') == '答案解析']
    if len(analysis) != 1 or not analysis[0]:
        return None
    choices = []
    if kind in ('单选', '多选'):
        for letter, opt in zip('ABCDEFGH', page.select('.stem_answer .answer_p')):
            label = opt.select_one('span.fl')
            if not label or label.get_text(strip=True).rstrip('.．') != letter or not opt.select_one('div.fl'):
                return None
            choices.append(as_text(opt.select_one('div.fl'), read))
        key = page.select_one('.answer_tit p')
        if not key or len(page.select('.stem_answer .answer_p')) != len(choices):
            return None
        answer = re.sub(r'[,，、\s]', '', key.get_text(strip=True))
    elif kind == '判断':
        keys = page.select('.stem_answer .greenColor')
        if len(keys) != 1:
            return None
        answer = {'对': 'true', '正确': 'true', '错': 'false', '错误': 'false'}.get(keys[0].get_text(strip=True))
    elif kind == '填空':
        answer = [as_text(el, read) for el in page.select('.tiankong_con .p_wid738')]
    else:
        key = page.select_one('.stem_answer .p_wid770')
        answer = as_text(key, read) if key else None
    return dict(type=kind, stem=as_text(stem, read), choices=choices, answer=answer, explanation=as_text(analysis[0], read))


class QuestionBank(SmartImport):
    def folder(self, title):
        data = json_result(self.request(BANK+'directory-relation', BANK+'questionlist', data=self.ctx))
        folders = data.get('directorysMap')
        if not isinstance(folders, dict) or not isinstance(folders.get('0', []), list):
            raise ChaoxingError('题库目录不完整，未创建文件夹。')
        found = []
        for row in folders.get('0', []):
            if (not isinstance(row, dict) or not row.get('dirName') or str(row.get('pid')) != '0'
                    or str(row.get('courseId')) != self.ctx['courseid']):
                raise ChaoxingError('题库目录与课程不匹配。')
            if row['dirName'].strip() == title:
                found.append(str(row.get('id')))
        if not found:
            return None
        if len(found) != 1 or not re.fullmatch('[1-9][0-9]{0,18}', found[0]):
            raise ChaoxingError('题库中有重名或无效目录，已停止。')
        return found[0]

    def create_folder(self, title):
        if self.folder(title):
            raise ChaoxingError('已存在同名目录，停止写入。')
        data = json_result(self.request(BANK+'insertdir', BANK+'questionlist',
                                        data=dict(self.ctx, dirName=title, pid=0)))
        pid = self.folder(title)
        if data.get('status') is not True or not pid:
            raise ChaoxingError('新建目录未确认。')
        return pid

    def verify_folder(self, title, pid, quiz):
        cid = self.ctx['courseid']
        params = dict(self.ctx, courseIds=cid, dirCourseId=cid, qTypes='0,1,2,3,4', pageSize=30,
                      qbanksystem=0, dirId=pid, microTopicId=0, sw='', needHtml='true')
        keys = {}
        count = None
        for page_no in (1, 2):
            # 新目录索引有短暂延迟。只重读列表，不重发建目录或导入请求。
            for attempt in range(3):
                page = html(self.request(BANK+'search', BANK+'questionlist', data=dict(params, pageNum=page_no)))
                if page_no > 1 or int(attr(page, '#totalResult')) >= len(quiz.questions) or attempt == 2:
                    break
                time.sleep(1 + attempt)
            name = page.select_one('#dirPathList li.active')
            total = int(attr(page, '#totalResult'))
            if (not name or name.get_text(strip=True) != title or count not in (None, total)
                    or int(attr(page, '#currentPageNo')) != page_no or total > 50
                    or int(attr(page, '#totalPage')) > 2):
                raise ChaoxingError('目标目录名称、题量或分页异常，停止核验。')
            count = total
            for item in page.select('li.questionBank'):
                qid = item.get('id', '')
                if (qid in keys or not re.fullmatch('[a-fA-F0-9]{32}', qid) or item.get('courseid') != cid
                        or item.get('checkedcourseid') != cid or item.get('origintype') not in TYPES.values()):
                    raise ChaoxingError('题库记录重复或与目标课程不符。')
                keys[qid] = item['origintype']
            if page_no >= int(attr(page, '#totalPage')):
                break
        remaining = dict(enumerate(quiz.questions, 1))
        reader = read_images(self)
        positions = [None] * len(remaining)
        for pos, (qid, typ) in enumerate(keys.items(), 1):
            args = dict(self.ctx, dirId=pid, questionId=qid, curCourseId=cid, qbanksystem=0, isMap='false', microTopicId=0)
            got = _bank_question(html(self.request(BANK+'view-question', BANK+'questionlist', params=args)), reader)
            match = next((i for i, q in remaining.items() if TYPES[q.type] == typ and q.model_dump() == got), None)
            if match:
                positions[match-1] = pos
                remaining.pop(match)
        return dict(count=count, verified=not remaining and len(keys) == len(quiz.questions) == count,
                    verified_count=len(quiz.questions)-len(remaining), unmatched_numbers=list(remaining),
                    platform_positions=positions)
