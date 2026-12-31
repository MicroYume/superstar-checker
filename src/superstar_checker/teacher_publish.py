"""独立教学班与作业发放。当前仅支持指定的空班，避免给现有学生发通知。"""

import json
import re
from datetime import datetime

from .client import ChaoxingError
from .teacher import BASE, WRITE_LOCK, attr, check_name, html, json_result
from .teacher_homework import Homework, LIB, WORK

TCM = BASE + '/tcm'
SETTING = LIB + '/setting'


def create_class(client, course_name, class_name, course_id='', confirm=False):
    name = check_name(class_name, 99)
    with WRITE_LOCK:
        api = Homework(client, course_name, course_id)
        before = api.course['classes']
        if any(group['name'] == name for group in before):
            raise ChaoxingError('已有同名班级。请用 get_created_courses 核对，未新建。')
        page = html(api.request(TCM + '/clazz-manage', TCM + '/course-manage', params=api.ctx))
        if not page.select_one('#newcreateclazz') or attr(page, '#courseState') != '0':
            raise ChaoxingError('当前课程无法手动建班。')
        if not confirm:
            return dict(status='preview', class_name=name, message='未建班。确认后只建空班，不导入学生。')
        cid = api.ctx['courseid']
        result = {}
        try:
            result = json_result(api.request(TCM + '/create-clazz', TCM + '/course-manage', params={
                'courseid': cid, 'newClazzName': name, 'cpi': api.ctx['cpi']}))
        except ChaoxingError:
            pass
        try:
            rows = [g for course in api.courses() if course['course_id'] == cid
                    for g in course['classes'] if g['name'] == name
                    and g['class_id'] not in {old['class_id'] for old in before}]
        except ChaoxingError:
            rows = []
        if len(rows) == 1 and (not result.get('clazzId') or str(result['clazzId']) == rows[0]['class_id']):
            return dict(status='created' if result.get('status') is True else 'found_on_readback',
                        verified=True, group=rows[0], empty=rows[0]['student_count'] == 0)
        return dict(status='rejected' if result.get('status') is False else 'unverified', verified=False,
                    message='未确认新班，请先用 get_created_courses 回读，勿重复建班。')


def _empty(course, class_id, class_name):
    groups = [g for g in course['classes'] if g['class_id'] == class_id and g['name'] == class_name]
    if not re.fullmatch('[1-9][0-9]{0,14}', class_id) or len(groups) != 1:
        raise ChaoxingError('目标班级编号和名称必须同时匹配当前课程。')
    if groups[0]['student_count'] != 0 or groups[0]['listed_as_student'] is not False:
        raise ChaoxingError('仅支持已核实的 0 人测试班，停止发放。')


def _settings_page(api, row):
    page = html(api.request(SETTING, LIB, params={'courseid': api.ctx['courseid'], 'cpi': api.ctx['cpi'],
                                              'workLibraryId': row['work_id']}))
    if (attr(page, '#workLibraryid') != row['work_id'] or attr(page, '#courseid') != api.ctx['courseid']
            or attr(page, '#cpi') != api.ctx['cpi'] or attr(page, '#questionCount') != str(row['count'])
            or not page.select_one('[onclick^=checkQuestion]')):
        raise ChaoxingError('发放页的作业、课程或题量不一致。')
    return page


def publication_status(api, row):
    """查看各班标记，无须提交发布操作，也可以查看非空班。"""
    page = _settings_page(api, row)
    result = []
    for group in api.course['classes']:
        result.append(dict(class_id=group['class_id'], class_name=group['name'],
                           published=_published(page, group['class_id'], group['name'])))
    return result


def _published(page, class_id, class_name):
    groups = [a for a in page.select('a.classData') if a.get('data') == class_id and a.get('title') == class_name]
    if len(groups) != 1 or not re.fullmatch(r'-1|[0-9]+', groups[0].get('pubstatus', '')):
        return None
    return groups[0]['pubstatus'] != '-1'


def _settings(api, row, class_id, class_name):
    page = _settings_page(api, row)
    published = _published(page, class_id, class_name)
    if published is None:
        raise ChaoxingError('发放页未找到唯一目标班级或缺少发放状态。')
    return page, published


def _payload(api, row, class_id, start, end):
    data = dict.fromkeys(('answerAfterEnd passingStandard redoTimes redoHighestScore allowScore viewTypeScore '
                          'allowPaste knowTrueFalse randomSort randomOptions redoDifferQuestion endNoticeTime '
                          'intervalNotice finishStandard completionIngoreCase multiHalfScore answerEmptyIsObj '
                          'blankIgnoreComma evaluation anonymousMarking anonymousMarkingResult teachPlan sortAvgScore '
                          'randomNum randomType randomCustomScore setMarkScore notShowLastAnswer allowDownloadAttachment '
                          'redoDifferLibrary saveAsTemplate selfMark aiReview aiAutoMarkScore aiReviewAllowFeedback '
                          'prohibitViewWork notShowTeacherComment questionExplanation limitReviewer removeMaxMinScore').split(), 0)
    data.update(courseid=api.ctx['courseid'], cpi=api.ctx['cpi'], workLibraryId=row['work_id'],
                publishObj=json.dumps([{'classid': int(class_id), 'publishType': 0}], separators=(',', ':')),
                startTime=start, endTime=end, allowAnswer=1, blankobj=1, limitReviewerObj='[]')
    return data


def publish_homework(client, course_name, title, work_id, class_id, class_name, expected_count,
                     course_id='', end_time='', confirm=False):
    with WRITE_LOCK:
        api = Homework(client, course_name, course_id)
        _empty(api.course, class_id, class_name)
        row = api.library(check_name(title))
        if (not row or row['work_id'] != work_id or not row['can_publish'] or expected_count < 1
                or row['count'] != expected_count):
            raise ChaoxingError('未找到编号、标题和题量都匹配的可发放作业。')
        page, published = _settings(api, row, class_id, class_name)
        if published:
            return dict(status='already_published', published=True, wrote=False)
        start = attr(page, '#startTime')
        try:
            fmt = '%Y-%m-%d %H:%M:%S'
            when = datetime.strptime(start, fmt)
            if end_time and (datetime.strptime(end_time, fmt) <= when or len(end_time) != 19):
                raise ValueError
        except ValueError:
            raise ChaoxingError('请核实起止时间，截止时间应晚于开始时间，格式 YYYY-MM-DD HH:MM:SS。') from None
        summary = dict(title=title, class_name=class_name, student_count=0, count=expected_count,
                       requested_start=start, requested_end=end_time)
        if not confirm:
            return dict(summary, status='preview', published=False, wrote=False)
        check = json_result(api.request(WORK + '/check/question', SETTING, params=dict(api.ctx, clazzid=class_id, workid=work_id)))
        if str(check.get('status')) != '1':
            raise ChaoxingError('学习通未通过作业检查，停止发放。')
        updated = [x for x in api.courses() if x['course_id'] == api.ctx['courseid'] and x['name'] == course_name]
        if len(updated) != 1:
            raise ChaoxingError('目标课程已变动，未发放。')
        _empty(updated[0], class_id, class_name)
        reply = {}
        try:
            reply = json_result(api.request(LIB + '/publish', SETTING, data=_payload(api, row, class_id, start, end_time)))
        except ChaoxingError:
            pass
        try:
            _, published = _settings(api, row, class_id, class_name)
        except ChaoxingError:
            published = None
        if published:
            return dict(summary, status='published' if reply.get('status') is True else 'found_on_readback',
                        published=True, verified=True)
        return dict(summary, status='rejected' if reply.get('status') is False else 'unverified',
                    published=published, verified=False, message='未确认发放。请用 confirm=false 回读，勿重复发放。')
