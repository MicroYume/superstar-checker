"""课程「资料」页浏览与定位的外部行为测试。全部使用合成页面与 MockTransport。

夹具按公开核对的资料页结构搭建：
- 受信入口来自课程页「资料」链接，带 enc/openc 签名。
- 列表行 ul.dataBody_td[type][id]（onclick 可能在后代 dt 上）或 tr[type][id]。
- 文件夹行 onclick=toOpen(百分号编码名, type, 数字id, ..., 第10参数目录enc)。
- 分页隐藏字段 currentPageNo/totalPages 或 page.showPage(当前页,总页)。
- isdown=1 无 href 时下载接口 downloadData?courseId=&classId=&cpi=&dataId=&ut=s。
- 游标只含目录 ID 链，签名每次从当前页刷新；主机保留受信入口原始主机。
"""

import base64
import json
import unittest
from contextlib import ExitStack
from unittest.mock import patch
from urllib.parse import parse_qs, quote, urlsplit

import httpx

from superstar_checker import course_data
from superstar_checker.client import ChaoxingClient, ChaoxingError, SessionExpired

LISTING = "https://mooc2-ans.chaoxing.com/mooc2-ans/coursedata/stu-datalist"


def _course_page(revision: int = 0) -> str:
    return (f'<a href="{LISTING}?courseid=9&amp;clazzid=8&amp;cpi=p'
            f'&amp;enc=root{revision}&amp;openc=open{revision}">资料</a>'
            '<input id="workEnc" value="0123456789abcdef0123456789abcdef">')


def _folder(name: str, folder_id: str, enc: str) -> str:
    args = [quote(name), "afolder", folder_id, "", "", "", "2", "1", "2", enc, "", "0", ""]
    onclick = "toOpen(" + ",".join(args) + ")"
    return (f'<ul class="dataBody_td" type="afolder" id="{folder_id}" dataname="{name}">'
            f'<li><dt onclick=\'{onclick}\'>{name}</dt></li></ul>')


def _file(name: str, data_id: str, type_name: str, size: str, isdown: str = "1",
          href: str = "") -> str:
    href_attr = f' href="{href}"' if href else ""
    return (f'<ul class="dataBody_td" id="{data_id}" type="{type_name}" dataname="{name}"'
            f' isdown="{isdown}"{href_attr}><li class="dataBody_size_stu">{size}</li></ul>')


def _book(name: str, data_id: str) -> str:
    return (f'<ul class="dataBody_td" id="{data_id}" type="book" dataname="{name}" '
            'isdown="0"><li class="dataBody_size_stu">-</li></ul>')


def _url(name: str, data_id: str, target: str) -> str:
    return (f'<ul class="dataBody_td" id="{data_id}" type="url" dataname="{name}" '
            f'isdown="0"><li><a href="{target}">{name}</a></li></ul>')


ROOT_ROWS = (_folder("课件", "101", "aaaabbbbccccddddeeeeffff00001111")
             + _folder("软件", "102", "ffffeeeeddddeeeecccc00001111")
             + _file("网络协议分析-课后习题题库.zip", "201", "zip", "10.2MB")
             + _file("第一章.pptx", "202", "pptx", "1.1MB")
             + _book("超星图书示例", "301")
             + _url("外部资源", "401", "https://example.com/x"))

FOLDER_ROWS = _file("网络协议分析_期末考点复习指南.docx", "203", "docx", "2.5MB")
FOLDER2_ROWS = _file("实验报告模板.doc", "204", "doc", "0.3MB", isdown="0")


def _dir_html(rows: str, current: int = 1, total: int = 1) -> str:
    return (f'<html><body><input type="hidden" id="dataId" value="0">'
            f'<div class="dataBody">{rows}</div>'
            f'<div class="page"><input type="hidden" name="currentPageNo" value="{current}">'
            f'<input type="hidden" name="totalPages" value="{total}"></div></body></html>')


DIR_HTML = _dir_html(ROOT_ROWS)
FOLDER_HTML = _dir_html(FOLDER_ROWS)
FOLDER2_HTML = _dir_html(FOLDER2_ROWS)


def _encode_ids(ids):
    payload = {"v": 1, "course": "9", "class": "8", "cpi": "p", "ids": ids}
    return base64.urlsafe_b64encode(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    ).decode().rstrip("=")


class CourseDataTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.requests: list[tuple[str, dict]] = []
        self.pages = {
            "root": {"html": DIR_HTML, "calls": 0},
            "101": {"html": FOLDER_HTML, "calls": 0},
            "102": {"html": FOLDER2_HTML, "calls": 0},
        }
        self.page_override = None

        def route(request):
            path = request.url.path
            params = dict(request.url.params)
            self.requests.append((path, params))
            if path == "/visit/stucoursemiddle":
                return httpx.Response(200, text=_course_page())
            if path == urlsplit(LISTING).path:
                if self.page_override:
                    return self.page_override(params)
                data_id = params.get("dataId", "0")
                if data_id == "0":
                    return httpx.Response(200, text=self.pages["root"]["html"])
                key = data_id if data_id in self.pages else None
                if key:
                    self.pages[key]["calls"] += 1
                    return httpx.Response(200, text=self.pages[key]["html"])
                return httpx.Response(404, text="not found")
            if path == "/coursedata/downloadData":
                return httpx.Response(200, content=b"FAKEBYTES",
                                      headers={"Content-Type": "application/octet-stream"})
            return httpx.Response(404, text="unexpected")

        mock_http = stack.enter_context(httpx.Client(transport=httpx.MockTransport(route)))
        with patch("superstar_checker.session_store.load", return_value=None), \
                patch.object(httpx, "Client", return_value=mock_http):
            self.client = ChaoxingClient(min_interval=0)

    def list_root(self, **kw):
        return course_data.list_course_data(self.client, "9", "8", "p", **kw)

    def test_root_lists_entries_in_order_with_kinds(self):
        result = self.list_root()
        items = result["items"]
        self.assertEqual(result["path"], ["资料"])
        self.assertEqual(result["parent_cursor"], "")
        self.assertFalse(result["truncated"])
        self.assertEqual([item["kind"] for item in items],
                         ["folder", "folder", "file", "file", "book", "url"])
        self.assertEqual([item["name"] for item in items],
                         ["课件", "软件", "网络协议分析-课后习题题库.zip", "第一章.pptx",
                          "超星图书示例", "外部资源"])
        zip_item = items[2]
        self.assertEqual(zip_item["data_id"], "201")
        self.assertEqual(zip_item["file_type"], "zip")
        self.assertEqual(zip_item["size"], "10.2MB")
        self.assertTrue(zip_item["downloadable"])
        book = items[4]
        self.assertEqual(book["kind"], "book")
        self.assertFalse(book["downloadable"])
        self.assertIn("图书", book["reason"])
        url_item = items[5]
        self.assertEqual(url_item["kind"], "url")
        self.assertEqual(url_item["url"], "https://example.com/x")
        self.assertFalse(url_item["downloadable"])

    def test_folder_cursor_opens_directory_with_fresh_signature(self):
        root = self.list_root()
        folder_cursor = root["items"][0]["cursor"]
        # 游标只含 ID 链，不含签名
        decoded = json.loads(base64.urlsafe_b64decode(folder_cursor + "=="))
        self.assertEqual(decoded["ids"], ["101"])
        self.assertNotIn("enc", json.dumps(decoded))
        inner = course_data.list_course_data(self.client, "9", "8", "p", cursor=folder_cursor)
        self.assertEqual(inner["path"], ["资料", "课件"])
        self.assertEqual([item["name"] for item in inner["items"]],
                         ["网络协议分析_期末考点复习指南.docx"])
        self.assertTrue(inner["items"][0]["downloadable"])
        # 打开文件夹时 enc 应为该文件夹行的第10参数签名，openc 保留入口签名
        folder_calls = [params for path, params in self.requests
                        if path == urlsplit(LISTING).path and params.get("dataId") == "101"]
        self.assertTrue(folder_calls)
        self.assertEqual(folder_calls[0]["enc"], "aaaabbbbccccddddeeeeffff00001111")
        self.assertEqual(folder_calls[0]["openc"], "open0")

    def test_parent_cursor_returns_to_previous_level(self):
        self.pages["101"]["html"] = _dir_html(_folder("软件", "102", "nested"))
        root = self.list_root()
        cursor = root["items"][0]["cursor"]
        inner = course_data.list_course_data(self.client, "9", "8", "p", cursor=cursor)
        self.assertEqual(inner["parent_cursor"], "")
        nested_cursor = inner["items"][0]["cursor"]
        nested = course_data.list_course_data(self.client, "9", "8", "p", cursor=nested_cursor)
        self.assertEqual(nested["path"], ["资料", "课件", "软件"])
        self.assertEqual(nested["parent_cursor"], cursor)
        back = course_data.list_course_data(self.client, "9", "8", "p",
                                            cursor=nested["parent_cursor"])
        self.assertEqual(back["path"], ["资料", "课件"])

    def test_keyword_filters_current_directory_only(self):
        result = self.list_root(keyword="期末")
        self.assertEqual(result["items"], [])
        self.assertIn("当前目录", result["message"])
        self.assertIn("cursor", result["message"])
        root = self.list_root()
        cursor = root["items"][0]["cursor"]
        inner = course_data.list_course_data(self.client, "9", "8", "p",
                                             cursor=cursor, keyword="复习")
        self.assertEqual([item["name"] for item in inner["items"]],
                         ["网络协议分析_期末考点复习指南.docx"])

    def test_pagination_merges_pages(self):
        def override(params):
            data_id = params.get("dataId", "0")
            if data_id != "0":
                return httpx.Response(404)
            if params.get("currentPageNo") == "2":
                return httpx.Response(200, text=_dir_html(
                    _file("第二页课件.pptx", "206", "pptx", "2MB"), current=2, total=2))
            return httpx.Response(200, text=DIR_HTML.replace(
                'name="totalPages" value="1"', 'name="totalPages" value="2"'))

        self.page_override = override
        result = self.list_root()
        names = [item["name"] for item in result["items"]]
        self.assertIn("第二页课件.pptx", names)
        self.assertIn("网络协议分析-课后习题题库.zip", names)
        self.assertFalse(result["truncated"])

    def test_pagination_folder_on_page_two_opens(self):
        def override(params):
            data_id = params.get("dataId", "0")
            if data_id != "0":
                self.assertEqual(params.get("enc"), "ffffeeeeddddeeeecccc00001111")
                return httpx.Response(200, text=FOLDER2_HTML)
            if params.get("currentPageNo") == "2":
                return httpx.Response(200, text=_dir_html(
                    _folder("软件", "102", "ffffeeeeddddeeeecccc00001111"),
                    current=2, total=2))
            return httpx.Response(200, text=_dir_html(_book("参考书", "91"), total=2))

        self.page_override = override
        result = self.list_root()
        software = next(item for item in result["items"] if item["name"] == "软件")
        inner = course_data.list_course_data(self.client, "9", "8", "p",
                                             cursor=software["cursor"])
        self.assertEqual([item["name"] for item in inner["items"]], ["实验报告模板.doc"])
        self.assertFalse(inner["items"][0]["downloadable"])

    def test_pagination_truncated_at_max_items(self):
        many = "".join(_file(f"文件{i}.pptx", str(500 + i), "pptx", "1KB")
                       for i in range(60))
        self.pages["root"]["html"] = _dir_html(many)
        result = self.list_root(max_items=10)
        self.assertEqual(len(result["items"]), 10)
        self.assertTrue(result["truncated"])
        self.assertIn("keyword", result["message"])

    def test_pagination_error_not_silent(self):
        def override(params):
            if params.get("currentPageNo") == "2":
                return httpx.Response(500, text="boom")
            return httpx.Response(200, text=DIR_HTML.replace(
                'name="totalPages" value="1"', 'name="totalPages" value="2"'))

        self.page_override = override
        with self.assertRaises(ChaoxingError):
            self.list_root()

    def test_repeated_page_is_not_a_complete_list(self):
        self.pages["root"]["html"] = _dir_html(ROOT_ROWS, total=2)
        with self.assertRaisesRegex(ChaoxingError, "翻页异常"):
            self.list_root()

    def test_scan_limit_is_reported_even_when_no_names_match(self):
        def override(params):
            number = int(params.get("pages", 1))
            return httpx.Response(200, text=_dir_html(_book("书", str(number)), number, 30))

        self.page_override = override
        result = self.list_root(keyword="不存在")
        self.assertTrue(result["truncated"])
        self.assertIn("扫描上限", result["message"])
        self.assertLess(len(self.requests), 30)

    def test_relative_tab_uses_current_page_fields_for_root_and_folder(self):
        page = httpx.Response(200, request=httpx.Request('GET',
            'https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/stu'), html='''
            <input id="enc" value="course-sign"><input id="openc" value="open-sign">
            <input id="workEnc" value="not-for-data"><input id="t" value="123">
            <a title="资料" data-url="/mooc2-ans/coursedata/stu-datalist">资料</a>''')
        with patch.object(course_data, 'course_page', return_value=page):
            root = self.list_root()
            child = self.list_root(cursor=root['items'][0]['cursor'])
        self.assertEqual(child['path'], ['资料', '课件'])
        expected = {'courseid': '9', 'clazzid': '8', 'cpi': 'p', 'ut': 's',
                    'enc': 'course-sign', 'openc': 'open-sign', 't': '123'}
        self.assertEqual(self.requests[0][1], expected)
        self.assertEqual(self.requests[-1][1]['openc'], 'open-sign')
        self.assertEqual(self.requests[-1][1]['enc'], 'aaaabbbbccccddddeeeeffff00001111')

    def test_vue_student_shell_loads_same_course_menu_then_follows_tab(self):
        origin = 'https://mooc2-ans.chaoxing.com'
        shell = origin + '/mooc2-ans-vue/fanyav3/stu?courseId=9&clazzId=8&cpi=p&ut=s&enc=view&t=33&v=2'
        menu = origin + '/mooc2-ans/mycourse/stu'
        def route(request):
            url = request.url
            if url.path == '/visit/stucoursemiddle':
                return httpx.Response(302, headers={'Location': shell})
            if url.path == '/mooc2-ans-vue/fanyav3/stu':
                return httpx.Response(200, html='<div id="fanyav3"></div>')
            if str(url).partition('?')[0] == menu:
                self.assertEqual(dict(url.params), {'courseid': '9', 'clazzid': '8', 'cpi': 'p',
                                                     'enc': 'view', 't': '33', 'v': '2'})
                return httpx.Response(200, html='''<input id="openc" value="menu-sign">
                    <a data-url="/mooc2-ans/coursedata/stu-datalist">资料</a>''')
            self.assertEqual(str(url).partition('?')[0], LISTING)
            self.assertEqual(url.params['openc'], 'menu-sign')
            self.assertTrue(request.headers['referer'].startswith(menu + '?'))
            return httpx.Response(200, html=DIR_HTML)

        with httpx.Client(transport=httpx.MockTransport(route)) as http, patch.object(self.client, '_client', http):
            self.assertEqual(len(self.list_root()['items']), 6)

    def test_vue_menu_fallback_requires_matching_student_context(self):
        shell = 'https://mooc2-ans.chaoxing.com/mooc2-ans-vue/fanyav3/stu?courseId=9&clazzId=8&cpi=p&ut=s&enc=view&t=33'
        for bad in (shell.replace('courseId=9', 'courseId=7'), shell.replace('ut=s', 'ut=t'),
                    shell.replace('mooc2-ans.', 'other.'), shell.replace('&enc=view', '')):
            page = httpx.Response(200, request=httpx.Request('GET', bad), html='<div id="fanyav3"></div>')
            with self.subTest(url=bad), patch.object(course_data, 'course_page', return_value=page), \
                    self.assertRaisesRegex(ChaoxingError, '资料'):
                self.list_root()
        self.assertEqual(self.requests, [])

    def test_student_row_metadata_including_short_date(self):
        self.pages['root']['html'] = _dir_html('''
            <ul class="dataBody_td" id="500" type="pdf" dataname="2021-01-01.pdf">
              <li class="dataBody_creater_stu">李老师</li>
              <li class="dataBody_time_stu">03-12 17:05</li>
            </ul><ul class="dataBody_td" id="501" type="afolder" dataname="讲义">
              <li class="dataBody_time_stu">2025-04-15 19:21</li>
            </ul>''')
        first, second = self.list_root()['items']
        self.assertEqual((first['uploader'], first['uploaded_at']), ('李老师', '03-12 17:05'))
        self.assertEqual(second['uploaded_at'], '2025-04-15 19:21')

    def test_signed_anchor_and_metadata(self):
        self.pages["root"]["html"] = _dir_html("""
            <ul class="dataBody_td" id="501" type="pdf" isdown="1">
              <li><a class="rename_title" title="讲义.pdf">讲义…</a></li>
              <li class="dataBody_creator">张老师</li><li>2026-09-01</li>
              <li><a href="https://mooc1.chaoxing.com/coursedata/downloadData?dataId=501&amp;enc=signed">下载</a></li>
            </ul>""")
        item, = self.list_root()["items"]
        self.assertEqual((item["name"], item["uploader"], item["uploaded_at"]),
                         ("讲义.pdf", "张老师", "2026-09-01"))
        self.assertNotIn("signed", json.dumps(item))
        _, url, _ = course_data.resolve_download(self.client, "9", "8", "p", "501")
        self.assertIn("enc=signed", url)

    def test_empty_folder_lists_no_items(self):
        self.pages["101"]["html"] = _dir_html("")
        root = self.list_root()
        inner = course_data.list_course_data(self.client, "9", "8", "p",
                                             cursor=root["items"][0]["cursor"])
        self.assertEqual(inner["items"], [])
        self.assertIn("parent_cursor", inner["message"])

    def test_empty_root_and_unrecognized_structure_are_distinct(self):
        self.pages["root"]["html"] = '<div class="NoResult">暂无资料</div>'
        self.assertIn("get_materials", self.list_root(keyword="指南")["message"])
        for html in ('<input id="dataId" value="0">', _dir_html('<div>课件.pdf</div>'),
                     _dir_html('<ul class="dataBody_td" type="pdf" id="invalid"></ul>')):
            with self.subTest(html=html), self.assertRaisesRegex(ChaoxingError, "未能识别"):
                self.pages["root"]["html"] = html
                self.list_root()

    def test_missing_folder_cursor_mentions_how_to_recover(self):
        with self.assertRaisesRegex(ChaoxingError, "cursor"):
            course_data.resolve_download(self.client, "9", "8", "p", "203")

    def test_stale_cursor_raises_actionable_error(self):
        with self.assertRaisesRegex(ChaoxingError, "文件夹不存在或游标已过期|资料目录返回 HTTP"):
            course_data.list_course_data(self.client, "9", "8", "p",
                                         cursor=_encode_ids(["999"]))

    def test_cursor_for_other_course_rejected(self):
        payload = {"v": 1, "course": "1", "class": "1", "cpi": "1", "ids": ["101"]}
        cursor = base64.urlsafe_b64encode(
            json.dumps(payload, separators=(",", ":")).encode()).decode().rstrip("=")
        with self.assertRaisesRegex(ChaoxingError, "课程不符"):
            course_data.list_course_data(self.client, "9", "8", "p", cursor=cursor)

    def test_missing_signature_raises(self):
        # 文件夹行缺第10参数签名时应报错，而不是构造未签名 URL
        self.pages["root"]["html"] = (
            '<ul class="dataBody_td" type="afolder" id="109" dataname="无签名">'
            "<li><dt onclick=\"toOpen('%E6%97%A0%E7%AD%BE%E5%90%8D',afolder,109,'','','',"
            "'2','1','2','','','0','')\">无签名</dt></li></ul>")
        with self.assertRaisesRegex(ChaoxingError, "签名"):
            course_data.list_course_data(self.client, "9", "8", "p",
                                         cursor=_encode_ids(["109"]))

    def test_showpage_pagination_variant(self):
        def override(params):
            if params.get("currentPageNo") == "2":
                return httpx.Response(200, text=_dir_html(
                    _file("第三讲.pptx", "207", "pptx", "1MB"), current=2, total=2))
            return httpx.Response(200, text=(
                '<html><body><div class="dataBody">' + ROOT_ROWS + '</div>'
                '<script>page.showPage(1,2);</script></body></html>'))

        self.page_override = override
        result = self.list_root()
        self.assertIn("第三讲.pptx", [item["name"] for item in result["items"]])

    def test_tr_rows_parsed(self):
        self.pages["root"]["html"] = (
            '<table class="dataBody"><tbody>'
            '<tr type="afolder" id="110" dataname="表格目录" isdown="0" '
            'onclick="toOpen(%27%E8%A1%A8%E6%A0%BC%E7%9B%AE%E5%BD%95%27,afolder,110,'
            "'','','','2','1','2','aabbccddeeff00112233445566778899','',"
            "'0','')\"><td>表格目录</td></tr>"
            '<tr type="pptx" id="210" dataname="表格课件.pptx" isdown="1">'
            '<td class="dataBody_size_stu">3.3MB</td></tr>'
            '</tbody></table>')
        result = self.list_root()
        kinds = [item["kind"] for item in result["items"]]
        self.assertEqual(kinds, ["folder", "file"])
        self.assertEqual(result["items"][0]["name"], "表格目录")
        self.assertEqual(result["items"][1]["size"], "3.3MB")

    def test_isdown_zero_not_downloadable(self):
        self.pages["root"]["html"] = FOLDER2_HTML
        self.assertFalse(self.list_root()["items"][0]["downloadable"])
        with self.assertRaisesRegex(ChaoxingError, "权限"):
            course_data.resolve_download(self.client, "9", "8", "p", "204")

    def test_resolve_download_returns_entry_url_and_referer(self):
        entry, url, referer = course_data.resolve_download(
            self.client, "9", "8", "p", "201")
        self.assertEqual(entry["data_id"], "201")
        self.assertEqual(entry["name"], "网络协议分析-课后习题题库.zip")
        self.assertIn("/coursedata/downloadData", url)
        params = dict(parse_qs(urlsplit(url).query))
        self.assertEqual(params["courseId"], ["9"])
        self.assertEqual(params["classId"], ["8"])
        self.assertEqual(params["dataId"], ["201"])
        self.assertIn("coursedata", referer)

    def test_resolve_download_in_folder_via_cursor(self):
        root = self.list_root()
        cursor = root["items"][0]["cursor"]
        entry, url, referer = course_data.resolve_download(
            self.client, "9", "8", "p", "203", cursor=cursor)
        self.assertEqual(entry["name"], "网络协议分析_期末考点复习指南.docx")
        self.assertIn("downloadData", url)
        self.assertIn("coursedata", referer)

    def test_resolve_download_finds_file_on_later_page(self):
        def override(params):
            if params.get("currentPageNo") == "2":
                return httpx.Response(200, text=_dir_html(
                    _file("第二页文件.pdf", "209", "pdf", "1MB"), current=2, total=2))
            return httpx.Response(200, text=DIR_HTML.replace(
                'name="totalPages" value="1"', 'name="totalPages" value="2"'))

        self.page_override = override
        entry, url, referer = course_data.resolve_download(
            self.client, "9", "8", "p", "209")
        self.assertEqual(entry["name"], "第二页文件.pdf")
        self.assertIn("downloadData", url)

    def test_resolve_download_rejects_book_url_folder_and_missing(self):
        for data_id, fragment in (("301", "图书"), ("401", "外链"), ("101", "文件夹")):
            with self.subTest(data_id=data_id):
                with self.assertRaisesRegex(ChaoxingError, fragment):
                    course_data.resolve_download(self.client, "9", "8", "p", data_id)
        with self.assertRaisesRegex(ChaoxingError, "未找到"):
            course_data.resolve_download(self.client, "9", "8", "p", "999")
        with self.assertRaisesRegex(ChaoxingError, "data_id 无效"):
            course_data.resolve_download(self.client, "9", "8", "p", "abc")

    def test_resolve_download_rejects_untrusted_href(self):
        self.pages["root"]["html"] = _dir_html(
            _file("可疑文件.zip", "208", "zip", "1KB", href="https://evil.example.com/x.zip"))
        with self.assertRaisesRegex(ChaoxingError, "不受信任"):
            course_data.resolve_download(self.client, "9", "8", "p", "208")

    def test_download_url_built_for_isdown_without_href(self):
        entry, url, _ = course_data.resolve_download(self.client, "9", "8", "p", "202")
        self.assertEqual(url.split("?")[0],
                         "https://mooc1.chaoxing.com/coursedata/downloadData")
        self.assertEqual(dict(parse_qs(urlsplit(url).query))["dataId"], ["202"])

    def test_login_page_response_raises_session_expired(self):
        def route_login(request):
            path = request.url.path
            if path == "/visit/stucoursemiddle":
                return httpx.Response(200, text=_course_page())
            if path == urlsplit(LISTING).path:
                return httpx.Response(200, text="<html>passport2.chaoxing.com 用户登录</html>")
            return httpx.Response(404)

        self.client._client = httpx.Client(transport=httpx.MockTransport(route_login))
        self.addCleanup(self.client._client.close)
        with self.assertRaises(SessionExpired):
            self.list_root()

    def test_missing_entry_link_raises(self):
        def route_no_link(request):
            if request.url.path == "/visit/stucoursemiddle":
                return httpx.Response(200, text="<html><a href='/x'>其他</a></html>")
            return httpx.Response(404)

        self.client._client = httpx.Client(transport=httpx.MockTransport(route_no_link))
        self.addCleanup(self.client._client.close)
        with self.assertRaisesRegex(ChaoxingError, "资料"):
            self.list_root()


if __name__ == "__main__":
    unittest.main()
