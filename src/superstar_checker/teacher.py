"""学习通教师端 HTTP 操作。只向固定平台地址提交，写入后从另一入口核验。"""

import re
from html import escape
from threading import RLock

from bs4 import BeautifulSoup

from .client import ChaoxingError
from .creator_courses import list_created_courses, parse_created_courses
from .work import read_course_response

BASE = 'https://mooc2-ans.chaoxing.com/mooc2-ans'
PORTAL = BASE + '/visit/interaction'
WRITE_LOCK = RLock()
TYPES = {'单选': '0', '多选': '1', '填空': '2', '判断': '3', '简答': '4'}


def json_result(response):
    try:
        data = response.json()
        if response.status_code == 200 and isinstance(data, dict):
            return data
    except ValueError:
        pass
    raise ChaoxingError('学习通没有返回有效的操作结果。')


def rich_text(value):
    return '<p>' + escape(value, quote=False).replace('\n', '<br/>') + '</p>'


def check_name(value, limit=100):
    value = value.strip()
    if not value or len(value) > limit or re.search(r'[\x00-\x1f<>\u2028\u2029]', value):
        raise ChaoxingError(f'请使用不超过 {limit} 字的单行纯文本名称。')
    return value


def html(response):
    if response.status_code != 200:
        raise ChaoxingError(f'教师端页面读取失败（HTTP {response.status_code}）。')
    return BeautifulSoup(response.content, 'html.parser', from_encoding='utf-8')


def attr(page, selector, key='value'):
    field = page.select_one(selector)
    value = field.get(key, '').strip() if field else ''
    if not value:
        raise ChaoxingError('教师端表单不完整，请检查当前账号权限或页面版本。')
    return value


class Teacher:
    def __init__(self, client):
        client.ensure_login()
        self.client = client
        self.uid = client.uid
        if not self.uid:
            raise ChaoxingError('请先登录学习通。')

    def request(self, url, ref=PORTAL, *, data=None, params=None):
        if not url.startswith(BASE + '/'):
            raise ChaoxingError('教师端请求目标不受支持。')
        headers = {'Referer': ref}
        if data is not None:
            headers['X-Requested-With'] = 'XMLHttpRequest'
        try:
            return self.client.request('GET' if data is None else 'POST', url, headers=headers,
                                       params=params, data=data, expected_uid=self.uid,
                                       max_bytes=6 * 1024 * 1024, timeout=25)
        except ChaoxingError:
            raise ChaoxingError('教师端请求中断，请先回读，勿重复写入。') from None

    def courses(self):
        result = list_created_courses(self.client)
        if self.client.uid != self.uid or not result['complete']:
            raise ChaoxingError('账号切换或教师课程列表不完整，请重新核对。')
        return result['courses']


class TeacherCourse(Teacher):
    def __init__(self, client, course_name, course_id=''):
        super().__init__(client)
        body = read_course_response(client)
        courses = parse_created_courses(body)
        rows = [x for x in courses['courses'] if x['name'] == check_name(course_name)
                and (not course_id or course_id == x['course_id'])]
        if self.uid != client.uid or not courses['complete'] or len(rows) != 1:
            raise ChaoxingError('请用 get_created_courses 核实唯一的教师课程名称和编号。')
        self.course = rows[0]
        cid = self.course['course_id']
        cpis = {str(x['content'].get('cpi', '')) for x in body['channelList']
                if str(x['content'].get('roletype')) == '1' and x['content'].get('dtype') == 'Course'
                and str(x['content'].get('id')) == cid}
        if len(cpis) != 1:
            raise ChaoxingError('无法核实唯一的教师身份，停止操作。')
        self.ctx = dict(courseid=cid, cpi=cpis.pop())
        if not all(re.fullmatch('[0-9]+', v) for v in self.ctx.values()):
            raise ChaoxingError('课程或班级信息不完整。')
