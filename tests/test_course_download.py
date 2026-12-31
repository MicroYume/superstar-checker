"""课程资料页下载的安全边界：域名校验、文件名清理、大小上限、防覆盖与失败清理。

全部使用 httpx.MockTransport 合成响应，不访问真实学习通。
"""

import unittest
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from superstar_checker import course_download as cd
from superstar_checker.client import ChaoxingClient, SessionExpired

CHUNK = cd.CHUNK

PAYLOAD = b"%PDF-1.7\nfixture\n%%EOF"
DOWNLOAD = "https://mooc1.chaoxing.com/coursedata/downloadData?courseId=11&dataId=44&ut=s"
REFERER = "https://mooc2-ans.chaoxing.com/mooc2-ans/coursedata/stu-datalist"
CDN = "https://d0.cldisk.com/download/" + "a" * 32 + "?at_=test&ak_=abc&ad_=test&fn=doc"
ENTRY = {"name": "复习指南.docx", "kind": "file", "downloadable": True, "data_id": "44"}


class CourseDownloadTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch("superstar_checker.session_store.load", return_value=None))
        # 避免 ChaoxingClient.__init__ 创建真实 httpx.Client（加载 certifi 证书约 1.5s）
        transport = httpx.Client(transport=httpx.MockTransport(self.route))
        with patch("superstar_checker.client.httpx.Client", return_value=transport):
            self.client = ChaoxingClient(min_interval=0)
        self.client._uid = "fixture-user"
        stack.enter_context(patch.object(self.client, "ensure_login"))
        self.requests = []
        self.response = httpx.Response(200, content=PAYLOAD,
                                       headers={"Content-Type": "application/octet-stream"})
        import superstar_checker.course_data as course_data
        self.resolve = stack.enter_context(patch.object(
            course_data, "resolve_download",
            return_value=(dict(ENTRY), DOWNLOAD, REFERER)))

    def route(self, request):
        self.requests.append((request.method, str(request.url), dict(request.headers)))
        return self.response

    def download(self, **kw):
        options = {"course_id": "11", "class_id": "22", "cpi": "33", "data_id": "44"}
        options.update(kw)
        return cd.download_course_data(self.client, **options)

    def use(self, handler):
        self.client._client.close()
        self.client._client = httpx.Client(transport=httpx.MockTransport(handler))

    def tearDown(self):
        self.client._client.close()

    # ---- 正常下载 ----

    def test_saves_payload_with_original_name_and_metadata(self):
        with TemporaryDirectory() as tmp:
            self.use(self.route)
            result = self.download(output_dir=tmp)
            target = Path(result["path"])
            self.assertEqual(target, Path(tmp) / "复习指南.docx")
            self.assertEqual(target.read_bytes(), PAYLOAD)
            self.assertEqual(result["bytes"], len(PAYLOAD))
            self.assertEqual(result["name"], "复习指南.docx")
            self.assertEqual(result["course_id"], "11")
            self.assertEqual(result["data_id"], "44")
            self.assertTrue(Path(result["path"]).is_absolute())
            self.assertEqual(self.requests[0][2].get("referer"), REFERER)
            self.assertEqual([p.name for p in Path(tmp).iterdir()], ["复习指南.docx"])

    def test_default_directory_is_store_exports_course_data_by_course(self):
        with TemporaryDirectory() as tmp:
            with patch.object(cd, "STORE_DIR", Path(tmp)):
                self.use(self.route)
                result = self.download()
            self.assertEqual(Path(result["path"]),
                             Path(tmp) / "exports" / "course-data" / "11" / "复习指南.docx")
            self.assertEqual(Path(result["path"]).read_bytes(), PAYLOAD)

    # ---- 重名防覆盖 ----

    def test_duplicate_name_gets_numbered_suffix_without_overwrite(self):
        with TemporaryDirectory() as tmp:
            (Path(tmp) / "复习指南.docx").write_bytes(b"old")
            self.use(self.route)
            result = self.download(output_dir=tmp)
            self.assertEqual(Path(result["path"]).name, "复习指南(1).docx")
            self.assertEqual((Path(tmp) / "复习指南.docx").read_bytes(), b"old")
            self.assertEqual(Path(result["path"]).read_bytes(), PAYLOAD)
            result2 = self.download(output_dir=tmp)
            self.assertEqual(Path(result2["path"]).name, "复习指南(2).docx")

    def test_publish_is_atomic_no_overwrite_even_if_target_appears_late(self):
        # unique_path 之后、os.link 之前目标被并发创建：link 必须失败而不是覆盖
        with TemporaryDirectory() as tmp:
            self.use(self.route)
            real_link = cd.os.link
            raced = []

            def racing_link(src, dst):
                Path(dst).write_bytes(b"concurrent")
                raced.append(str(dst))
                return real_link(src, dst)

            with patch.object(cd.os, "link", side_effect=racing_link):
                with self.assertRaisesRegex(cd.CourseDownloadError, "已存在"):
                    self.download(output_dir=tmp)
            self.assertEqual(raced, [str(Path(tmp) / "复习指南.docx")])
            self.assertEqual((Path(tmp) / "复习指南.docx").read_bytes(), b"concurrent")
            self.assertEqual([p.name for p in Path(tmp).iterdir()], ["复习指南.docx"])

    # ---- 文件名清理 ----

    def test_traversal_and_reserved_names_are_sanitized(self):
        cases = {
            "../../etc/passwd": "_.._etc_passwd",
            "..\\win\\system32": "_win_system32",
            "CON": "_CON",
            "nul.txt": "_nul.txt",
            "COM1": "_COM1",
            "a<b>c:d.docx": "a_b_c_d.docx",
            "": "data-44",
            "   ": "data-44",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.resolve.return_value = (dict(ENTRY, name=raw), DOWNLOAD, REFERER)
                with TemporaryDirectory() as tmp:
                    self.use(self.route)
                    result = self.download(output_dir=tmp)
                    self.assertEqual(Path(result["path"]).name, expected)
                    self.assertEqual(Path(result["path"]).read_bytes(), PAYLOAD)

    def test_filename_argument_overrides_entry_name_and_is_cleaned(self):
        with TemporaryDirectory() as tmp:
            self.use(self.route)
            result = self.download(output_dir=tmp, filename="../evil.docx")
            self.assertEqual(Path(result["path"]).name, "_evil.docx")
            self.assertEqual(result["name"], ENTRY["name"])

    # ---- 大小上限 ----

    def test_content_length_over_limit_is_rejected_before_body(self):
        self.response = httpx.Response(
            200, content=b"", headers={"Content-Type": "application/octet-stream",
                                       "Content-Length": str(300 * 1024 * 1024)})
        with TemporaryDirectory() as tmp:
            self.use(self.route)
            with self.assertRaisesRegex(cd.CourseDownloadError, "超过大小上限"):
                self.download(output_dir=tmp, max_mb=200)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_stream_over_limit_aborts_and_cleans_temp(self):
        self.response = httpx.Response(
            200, stream=httpx.ByteStream(b"x" * (3 * 1024 * 1024)),
            headers={"Content-Type": "application/octet-stream"})
        with TemporaryDirectory() as tmp:
            self.use(self.route)
            with self.assertRaisesRegex(cd.CourseDownloadError, "超过大小上限"):
                self.download(output_dir=tmp, max_mb=1)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_short_and_interrupted_streams_leave_no_file(self):
        class BrokenStream(httpx.SyncByteStream):
            def __iter__(self):
                yield b"x" * CHUNK
                raise httpx.ReadError("connection closed")

        for response in (httpx.Response(200, content=b"short", headers={"Content-Length": "300"}),
                         httpx.Response(200, stream=BrokenStream())):
            with self.subTest(response=response), TemporaryDirectory() as tmp:
                self.response = response
                with self.assertRaisesRegex(cd.CourseDownloadError, "不完整|网络中断"):
                    self.download(output_dir=tmp)
                self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_invalid_max_mb_raises_readable_error(self):
        for bad in (0, -1, "abc", None, 1.5, "200"):
            with self.subTest(bad=bad):
                with TemporaryDirectory() as tmp:
                    with self.assertRaises(cd.CourseDownloadError):
                        self.download(output_dir=tmp, max_mb=bad)

    # ---- 异常响应体 ----

    def test_html_response_is_never_saved(self):
        self.response = httpx.Response(
            200, text="<html><body>登录</body></html>",
            headers={"Content-Type": "text/html; charset=utf-8"})
        with TemporaryDirectory() as tmp:
            self.use(self.route)
            with self.assertRaisesRegex(cd.CourseDownloadError, "网页"):
                self.download(output_dir=tmp)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_login_page_with_octet_stream_content_type_is_rejected(self):
        login = ('<html><head><title>统一身份认证</title></head>'
                 '<form action="/fanyalogin">')
        self.response = httpx.Response(
            200, content=login.encode("utf-8"),
            headers={"Content-Type": "application/octet-stream"})
        with TemporaryDirectory() as tmp:
            self.use(self.route)
            with self.assertRaisesRegex(cd.CourseDownloadError, "网页"):
                self.download(output_dir=tmp)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_empty_response_is_rejected(self):
        self.response = httpx.Response(200, content=b"",
                                       headers={"Content-Type": "application/octet-stream"})
        with TemporaryDirectory() as tmp:
            self.use(self.route)
            with self.assertRaisesRegex(cd.CourseDownloadError, "空内容"):
                self.download(output_dir=tmp)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    # ---- 重定向 ----

    def test_follows_302_to_file_bytes_with_referer_only_on_first_hop(self):
        seen = []

        def route(request):
            seen.append((str(request.url), request.headers.get("referer")))
            url = str(request.url)
            if url.startswith("https://mooc1.chaoxing.com/coursedata/downloadData"):
                return httpx.Response(302, headers={
                    "Location": "https://p.ananas.chaoxing.com/static/file"})
            return httpx.Response(200, content=PAYLOAD,
                                  headers={"Content-Type": "application/octet-stream"})

        with TemporaryDirectory() as tmp:
            self.use(route)
            result = self.download(output_dir=tmp)
            self.assertEqual(Path(result["path"]).read_bytes(), PAYLOAD)
            self.assertEqual(seen[0], (DOWNLOAD, REFERER))
            self.assertEqual(seen[1][0], "https://p.ananas.chaoxing.com/static/file")
            self.assertIsNone(seen[1][1])  # 跳转后不沿用 Referer

    def test_file_cdn_only_gets_origin_and_no_session(self):
        self.resolve.return_value = (dict(ENTRY), DOWNLOAD, REFERER + "?enc=PRIVATE&cpi=33")
        self.client._client.cookies.set("vc3", "private-cookie")
        self.response = httpx.Response(302, headers={"Location": CDN})

        def file_host(request):
            self.assertEqual(str(request.url), CDN)
            self.assertNotIn("cookie", request.headers)
            self.assertEqual(request.headers["referer"], "https://mooc2-ans.chaoxing.com/")
            return httpx.Response(200, content=PAYLOAD)

        with TemporaryDirectory() as tmp, httpx.Client(transport=httpx.MockTransport(file_host)) as isolated, \
                patch.object(httpx, "stream", side_effect=isolated.stream) as stream:
            result = self.download(output_dir=tmp)
            self.assertEqual(Path(result["path"]).read_bytes(), PAYLOAD)
            self.assertEqual(len(self.requests), 1)
            self.assertIn("vc3=private-cookie", self.requests[0][2]["cookie"])
            self.assertIs(stream.call_args.kwargs["follow_redirects"], False)

    def test_file_cdn_cannot_redirect_back_into_session(self):
        self.response = httpx.Response(302, headers={"Location": CDN})
        def bounce(request):
            return httpx.Response(302, headers={"Location": DOWNLOAD})
        with TemporaryDirectory() as tmp, httpx.Client(transport=httpx.MockTransport(bounce)) as isolated, \
                patch.object(httpx, "stream", side_effect=isolated.stream) as stream:
            with self.assertRaisesRegex(cd.CourseDownloadError, "重定向"):
                self.download(output_dir=tmp)
            self.assertEqual(len(self.requests), 1)
            self.assertEqual(stream.call_count, 1)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_file_cdn_is_not_a_general_download_host(self):
        with self.assertRaises(cd.CourseDownloadError):
            cd.check_url(CDN)
        with TemporaryDirectory() as tmp, patch.object(httpx, "stream") as stream:
            for bad in (CDN.replace("https:", "http:"), CDN.replace("d0.", "user@d0."),
                        CDN.replace(".com/", ".com.evil/"), CDN.replace(".com/", ".com:8080/"),
                        CDN.replace("/download/", "/preview/"), CDN.replace('a' * 32, 'no-id')):
                with self.subTest(url=bad), self.assertRaises(cd.CourseDownloadError):
                    self.response = httpx.Response(302, headers={"Location": bad})
                    self.download(output_dir=tmp)
            stream.assert_not_called()
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_redirect_to_non_chaoxing_host_is_refused_and_never_requested(self):
        def route(request):
            self.requests.append((str(request.url), None))
            if "downloadData" in str(request.url):
                return httpx.Response(302, headers={"Location": "https://evil.example.com/x"})
            return httpx.Response(200, content=b"stolen")

        with TemporaryDirectory() as tmp:
            self.use(route)
            with self.assertRaisesRegex(cd.CourseDownloadError, "学习通域名"):
                self.download(output_dir=tmp)
            self.assertEqual(list(Path(tmp).iterdir()), [])
            self.assertEqual(len(self.requests), 1)  # 站外地址一次都没请求

    def test_redirect_to_login_page_reports_session_expired(self):
        def route(request):
            self.requests.append((str(request.url), None))
            if "downloadData" in str(request.url):
                return httpx.Response(302, headers={
                    "Location": "https://passport2.chaoxing.com/login?newversion=true"})
            return httpx.Response(200, content=b"x")

        with TemporaryDirectory() as tmp:
            self.use(route)
            with self.assertRaises(SessionExpired):
                self.download(output_dir=tmp)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_403_reports_download_permission(self):
        self.response = httpx.Response(403)
        with TemporaryDirectory() as tmp:
            self.use(self.route)
            with self.assertRaisesRegex(cd.CourseDownloadError, "下载权限"):
                self.download(output_dir=tmp)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    # ---- 域名校验 ----

    def test_check_url_rejects_lookalike_and_untrusted_hosts(self):
        allowed = ["https://mooc1.chaoxing.com/coursedata/downloadData?a=1",
                   "https://chaoxing.com/x", "https://p.ananas.chaoxing.com/x",
                   "https://MOOC1.ChaoXing.COM/x", "https://mooc1.chaoxing.com:443/x"]
        refused = ["https://evilchaoxing.com/x", "https://mooc1.chaoxing.com.evil.com/x",
                   "https://chaoxing.com.evil.com/x", "http://mooc1.chaoxing.com/x",
                   "https://mooc1.chaoxing.com:8443/x",
                   "https://user:pw@mooc1.chaoxing.com/x", "ftp://mooc1.chaoxing.com/x",
                   "https://evil.com/redirect?to=https://mooc1.chaoxing.com"]
        for url in allowed:
            with self.subTest(url=url):
                self.assertEqual(cd.check_url(url), url)
        for url in refused:
            with self.subTest(url=url):
                with self.assertRaises(cd.CourseDownloadError):
                    cd.check_url(url)

    def test_untrusted_download_url_from_resolver_is_refused(self):
        self.resolve.return_value = (dict(ENTRY), "https://evilchaoxing.com/x", REFERER)
        with TemporaryDirectory() as tmp:
            self.use(self.route)
            with self.assertRaisesRegex(cd.CourseDownloadError, "学习通域名"):
                self.download(output_dir=tmp)
            self.assertEqual(self.requests, [])

    # ---- 参数校验 ----

    def test_non_numeric_ids_are_rejected(self):
        for bad in ("11;rm", "../11", "11/22", "", None, "１２"):
            with self.subTest(bad=bad):
                with self.assertRaises(cd.CourseDownloadError):
                    self.download(course_id=bad)
        self.resolve.assert_not_called()

    def test_malicious_cursor_is_rejected(self):
        for bad in ("a b", "a\nb", 'a"b', "a\\b", "a\tb"):
            with self.subTest(bad=bad):
                with self.assertRaises(cd.CourseDownloadError):
                    self.download(cursor=bad)
        self.resolve.assert_not_called()

    # ---- 不可下载条目 ----

    def test_book_and_url_entries_are_rejected_with_reason(self):
        for kind, reason in (("book", "图书"), ("url", "外部链接"), ("folder", "文件夹")):
            with self.subTest(kind=kind):
                self.resolve.return_value = (dict(ENTRY, kind=kind, downloadable=False),
                                             DOWNLOAD, REFERER)
                with TemporaryDirectory() as tmp:
                    with self.assertRaisesRegex(cd.CourseDownloadError, reason):
                        self.download(output_dir=tmp)
                    self.assertEqual(list(Path(tmp).iterdir()), [])
        self.resolve.return_value = (dict(ENTRY, downloadable=False), DOWNLOAD, REFERER)
        with TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(cd.CourseDownloadError, "不支持下载"):
                self.download(output_dir=tmp)

    # ---- 网络异常不泄露底层细节 ----

    def test_network_error_message_has_no_signed_url(self):
        def route(request):
            raise httpx.ConnectError("connect to https://mooc1.chaoxing.com?token=SECRET failed")

        with TemporaryDirectory() as tmp:
            self.use(route)
            with self.assertRaises(cd.CourseDownloadError) as ctx:
                self.download(output_dir=tmp)
            self.assertNotIn("SECRET", str(ctx.exception))
            self.assertNotIn("token=", str(ctx.exception))
            self.assertEqual(list(Path(tmp).iterdir()), [])

    # ---- resolve_download 报错原样透出 ----

    def test_resolver_errors_surface_unchanged(self):
        import superstar_checker.course_data as course_data
        self.resolve.side_effect = course_data.ChaoxingError("文件夹不存在或游标已过期")
        with TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(cd.ChaoxingError, "游标已过期"):
                self.download(output_dir=tmp)


if __name__ == "__main__":
    unittest.main()
