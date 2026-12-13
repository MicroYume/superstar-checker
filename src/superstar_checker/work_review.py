"""批阅页与历史记录的分数证据。单题、整份作业和历次作答分别解析。"""

import re
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup

_NUMBER = r"[0-9]{1,8}(?:\.[0-9]{1,8})?"
_POINTS = re.compile(rf"({_NUMBER})\s*分?")
_PAIR = re.compile(rf"(?:实得分?|得分)?\s*[:：]?\s*({_NUMBER})\s*分?\s*[/／]\s*({_NUMBER})\s*分?")
_LABEL = re.compile(rf"(满分|分值|实得分?|得分)\s*[:：]?\s*({_NUMBER})(?![.\d])\s*分?")
_ANSWER_ATTRS = {'workanswerid', 'answerid', 'dataworkanswerid', 'dataanswerid'}
_MARKERS = {"marking_bandui": "partial", "marking_cuo": "wrong", "marking_dui": "correct"}


def question_blocks(soup):
    blocks = soup.select("div.singleQuesId") or soup.select("div.questionLi")
    if blocks:
        return blocks
    # 旧版题干和批阅信息同属一个父容器。共享父容器时不跨题取分。
    return [stem.parent if len(stem.parent.select('div.TiMu', limit=2)) == 1 else stem
            for stem in soup.select('div.TiMu')]


def _point_values(block):
    earned, maximum = set(), set()
    selectors = '.mark_score, .marking_score, .mark_judge_name, .markingResult, .mark_name .colorShallow'
    for node in [block, *block.select(selectors)]:
        if node.find_parent(class_=['qtContent', 'stuAnswerContent', 'rightAnswerContent', 'mark_letter']):
            continue
        for attr, target in [('data-max-score', maximum), ('data-full-score', maximum), ('data-score', earned)]:
            value = node.get(attr, '').strip()
            if re.fullmatch(_NUMBER, value):
                target.add(Decimal(value))
        if node is block:
            continue
        if node.select_one('.qtContent, .stuAnswerContent, .rightAnswerContent, .mark_letter'):
            continue
        text = node.get_text(' ', strip=True).strip('()（）【】 ')
        for label, value in _LABEL.findall(text):
            (maximum if label in ('满分', '分值') else earned).add(Decimal(value))
        if 'colorShallow' in node.get('class', []):
            # 题型旁的分值是满分。题干和本人作答中的数字不参与判分。
            badge = re.fullmatch(rf'(?:[\u3400-\u9fff]+题\s*[,，、]?\s*)?({_NUMBER})\s*分', text)
            if badge:
                maximum.add(Decimal(badge[1]))
        elif pair := _PAIR.fullmatch(text):
            earned.add(Decimal(pair[1]))
            maximum.add(Decimal(pair[2]))
        elif value := _POINTS.fullmatch(text):
            earned.add(Decimal(value[1]))
    return earned, maximum


def grade_question(block):
    scopes = block.select('.mark_score, .mark_judge_name, .mark_answer, .marking, .markingResult')
    marks = set()
    for scope in scopes:
        for tag in [scope, *scope.select('.marking_bandui, .marking_cuo, .marking_dui')]:
            if not tag.find_parent(class_=['qtContent', 'stuAnswerContent', 'rightAnswerContent', 'mark_letter']):
                marks.update(code for code in tag.get('class', []) if code in _MARKERS)
    earned, maximum = _point_values(block)
    result = {'verdict': 'unknown', 'verdict_source': None}
    if len(earned) == 1:
        result['score'] = str(next(iter(earned)))
    if len(maximum) == 1:
        result['max_score'] = str(next(iter(maximum)))
    if len(marks) == 1:
        result.update(verdict=_MARKERS[marks.pop()], verdict_source='marker')
    elif marks:
        result['reason'] = '批阅标记互相冲突'
    elif len(earned) > 1 or len(maximum) > 1:
        result['reason'] = '同一题出现多个不同的分数'
    elif not earned:
        result['reason'] = '缺少有效实得分' if maximum else '缺少批阅标记及有效分数'
    elif not maximum:
        result['reason'] = '缺少有效满分'
    else:
        score, full = earned.pop(), maximum.pop()
        if full <= 0 or score > full:
            result['reason'] = '实得分或满分超出有效范围'
        else:
            result.update(verdict='wrong' if not score else 'correct' if score == full else 'partial',
                          verdict_source='score')
    return result


def detail_total(soup):
    # 部分模板在单题批阅区也会使用 .score。
    for selector in ('.resultNum, .finalScore', '.score'):
        totals = set()
        for el in soup.select(selector):
            if el.find_parent(class_=['questionLi', 'singleQuesId', 'TiMu', 'mark_score', 'mark_answer']):
                continue
            if selector == '.score' and el.parent.find('div', class_='TiMu', recursive=False):
                continue
            text = el.get_text('', strip=True)
            if re.fullmatch(rf'(?:总分|得分|成绩)?[:：]?{_NUMBER}分?', text):
                totals.add(text)
        if totals:
            return totals.pop() if len(totals) == 1 else ''
    return ''


def _row_ids(row):
    ids = set()
    for node in [row, *row.find_all(True)]:
        for name, value in node.attrs.items():
            if name.replace('-', '').replace('_', '') in _ANSWER_ATTRS:
                ids.add(str(value).strip())
        if node.name == 'input' and (node.get('name') or node.get('id', '')).lower() in ('answerid', 'workanswerid'):
            ids.add(node.get('value', '').strip())
        for attr in ('href', 'data-url', 'data'):
            if '?' not in node.get(attr, ''):
                continue
            try:
                params = parse_qs(urlsplit(node[attr]).query)
            except ValueError:
                continue
            for key, values in params.items():
                if key.lower() in ('answerid', 'workanswerid'):
                    ids.update(values)
    return {value for value in ids if value}


def _attempt_id(score):
    # 只在当前记录内查找编号。表外的隐藏字段可能是另一轮作答的编号。
    candidate = None
    for row in [score, *score.parents]:
        if row.name in ('body', 'html', 'form', '[document]'):
            break
        if row is not score and len(row.select('.viewScore', limit=2)) > 1:
            break
        if row.name in ('tr', 'li') or 'record-item' in row.get('class', []):
            candidate = row
            break
        if row.name == 'a' or any(key.replace('-', '').replace('_', '') in _ANSWER_ATTRS for key in row.attrs):
            candidate = row
    found = _row_ids(candidate) if candidate is not None else set()
    return found.pop() if len(found) == 1 else ''


def matches_detail(html, url, answer_id):
    # 重定向到另一轮作答时不混用两份记录。只检查页面本身的编号，忽略题目内的输入框。
    ids = {v for k, values in parse_qs(urlsplit(url).query).items()
           if k.lower() in ('workanswerid', 'answerid') for v in values}
    if 'answerid' in html.lower():
        soup = BeautifulSoup(html, 'html.parser')
        for field in soup.select('input[value]'):
            names = {field.get(k, '').lower() for k in ('id', 'name')}
            if not names.intersection({'workanswerid', 'answerid'}):
                continue
            if not field.find_parent(class_=['questionLi', 'singleQuesId', 'TiMu']):
                ids.add(field['value'].strip())
    return not (ids - {'', answer_id})


def record_history(html):
    soup = BeautifulSoup(html, 'html.parser')
    attempts = []
    for node in soup.select('.viewScore'):
        value = _POINTS.fullmatch(node.get_text('', strip=True))
        attempts.append({'work_answer_id': _attempt_id(node), 'score': value[1] if value else None})
    heading = soup.select_one('.workTitle, .work-title, .ceyan_name h3, h2.mark_title')
    return attempts, heading.get_text(' ', strip=True) if heading else ''


def attach_history(result, attempts, answer_id, list_status):
    result.update(work_answer_id=answer_id, list_status=list_status, attempts=attempts,
                  attempt_scores=[a['score'] for a in attempts if a['score'] is not None])
    matches = [a['score'] for a in attempts if a['work_answer_id'] == answer_id]
    source = None
    if result['total_score']:
        source = 'record-detail'
    elif len(matches) == 1 and matches[0] is not None:
        result['total_score'] = matches[0]
        source = 'record-list'
    else:
        result['score_note'] = '详情页未显示总分，历史成绩无法唯一对应本次作答。'
    result['total_score_source'] = source
    detail_graded = any(q.get('verdict_source') or 'score' in q for q in result['questions'])
    result['review_source'] = 'record-detail' if detail_graded else source
    result['is_reviewed'] = True if result['review_source'] else None
    return result
