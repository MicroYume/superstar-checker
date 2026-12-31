"""合成课程 CLI 沙盒。用 .venv/Scripts/python.exe tests/demo_course.py --help 体验。"""

import sys
from pathlib import Path
from unittest.mock import patch

import httpx

from superstar_checker import cli, session_store
from superstar_checker.client import ChaoxingClient

ROOT = Path(__file__).resolve().parents[1] / 'build' / 'demo-course'
GUIDE = '''电路基础 · 期末复习指南（模拟资料）
复习范围：直流纯电阻电路。电阻遵循欧姆定律 U = IR；电压、电流、电阻分别用 V、A、Ω 表示。
串联时各电阻的电流相同，等效电阻是阻值之和。并联时各支路两端电压相同，总电流等于支路电流之和。
用 P = UI 计算电阻消耗的功率，单位 W。复习时请区分恒压和恒流两种条件。
'''


def route(request):
    url = request.url
    if request.method != 'GET':
        raise AssertionError('演示环境只允许读取')
    if url.host == 'i.chaoxing.com' and url.path == '/':
        return httpx.Response(200)
    if url.path == '/mycourse/backclazzdata':
        return httpx.Response(200, json={'result': 1, 'hasMore': False, 'channelList': [
            {'content': {'id': n+10, 'cpi': n+20, 'course': {'data': [{'id': n, 'name': title}]}}}
            for n, title in [(101, '电路基础'), (102, '工程制图')]] + [
            {'cataName': '课程', 'cataid': '100000002', 'content': {
                'dtype': 'Course', 'roletype': 1, 'id': 900, 'name': '模拟教学课程',
                'cpi': 901, 'isFiled': 0, 'coursestate': 0,
                'person': {'data': [{'userid': 'demo'}]},
                'clazz': [{'clazzId': 902, 'clazzName': '默认班级', 'clazzStudentCount': 0, 'state': 0}]}}]})
    if url.path == '/mooc2-ans/mycourse/studentcourse':
        return httpx.Response(200, html='<div class="chapter_unit"><h2 class="chapter">绪论</h2>'
                                       '<ul><li><div id="cur71"><a>课程导读</a></div></li></ul></div>')
    if url.path == '/mooc-ans/knowledge/cards':
        return httpx.Response(200, html='<script>mArg={"attachments":[]};</script>'
                              if url.params['num'] == '0' else '')
    if url.path == '/visit/stucoursemiddle':
        n = url.params['courseid']
        if n in ('101', '102') and url.params['clazzid'] == str(int(n)+10) and url.params['cpi'] == str(int(n)+20):
            return httpx.Response(200, html=f'<a href="/coursedata/stu-datalist?courseid={n}">资料</a>')
    if url.path == '/coursedata/stu-datalist':
        if url.params['courseid'] == '102':
            return httpx.Response(200, html='<div class="NoResult">暂无资料</div>')
        if 'dataId' not in url.params:
            return httpx.Response(200, html='''
                <ul class="dataBody_td" id="31" type="afolder" dataname="教学文件" enc="demo"></ul>
                <ul class="dataBody_td" id="32" type="pdf" dataname="课程大纲.pdf" isdown="0"></ul>''')
        if url.params.get('dataId') == '31' and url.params.get('enc') == 'demo':
            return httpx.Response(200, html='''
                <ul class="dataBody_td" id="51" type="txt" dataname="期末复习指南.txt" isdown="1"></ul>''')
    if url.path == '/coursedata/downloadData' and url.params.get('dataId') == '51':
        return httpx.Response(200, text=GUIDE)
    return httpx.Response(404)


def main():
    if hasattr(sys.stderr, 'reconfigure'):
        sys.stderr.reconfigure(encoding='utf-8')
    if len(sys.argv) > 1 and sys.argv[1] not in {'--help', '-h', 'courses', 'status', 'course-data',
                                              'download-data', 'practice-quiz', 'materials', 'chapters',
                                              'created-courses', 'prepare-authoring', 'export-question-import'}:
        raise SystemExit('离线演示不支持该命令。仅支持查看模拟会话、课程、章节、附件、资料浏览与下载、离线出题。')
    fake = {'uid': 'demo', 'cookies': {'vc3': 'demo'}}
    with patch.object(session_store, 'STORE_DIR', ROOT), patch.object(session_store, 'load', return_value=fake), \
            httpx.Client(transport=httpx.MockTransport(route)) as http, patch.object(httpx, 'Client', return_value=http):
        with patch('superstar_checker.client.ChaoxingClient', return_value=ChaoxingClient(min_interval=0)):
            cli.main()


if __name__ == '__main__':
    main()
