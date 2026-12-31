"""课程「资料」页的 MCP、CLI 与旧 get_materials 接口测试。全部使用合成样本，不访问真实账户。"""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from mcp.shared.memory import create_connected_server_and_client_session

from superstar_checker import cli, course_data, course_download, materials, server
from superstar_checker.client import ChaoxingError

COURSE = ("12", "34", "56")
ROOT = {
    "path": ["资料"], "parent_cursor": "", "truncated": False, "message": "",
    "items": [
        {"data_id": "77", "name": "课件", "kind": "folder", "file_type": "folder",
         "size": "", "uploaded_at": "", "uploader": "", "downloadable": False,
         "cursor": "cursor-77", "reason": "文件夹需用 cursor 继续展开"},
        {"data_id": "90", "name": "网络协议分析-课后习题题库.zip", "kind": "file",
         "file_type": "zip", "size": "2 MB", "uploaded_at": "2026-12-01",
         "uploader": "老师", "downloadable": True},
    ],
}
CHILD = {
    "path": ["资料", "课件"], "parent_cursor": "", "truncated": False, "message": "",
    "items": [{"data_id": "78", "name": "网络协议分析_期末考点复习指南.docx", "kind": "file",
               "file_type": "docx", "size": "1 KB", "uploaded_at": "2026-12-02",
               "uploader": "老师", "downloadable": True}],
}
MATERIAL_ROW = {
    "name": "第一章课件", "kind": "document", "chapter": "第一章",
    "url": "https://mooc1.chaoxing.com/attach/1", "filesize": "1 MB",
    "downloadable": True,
}


def call_cli(*args, client=None):
    """运行 CLI 命令并返回解析后的 JSON 输出。"""
    argv = ["superstar-checker", *args]
    out, err = io.StringIO(), io.StringIO()
    with patch.object(cli.sys, "argv", argv), redirect_stdout(out), redirect_stderr(err):
        with patch("superstar_checker.client.ChaoxingClient", return_value=client):
            cli.main()
    return json.loads(out.getvalue())


class CourseDataInterfaceTests(unittest.IsolatedAsyncioTestCase):
    async def call(self, tool, **kwargs):
        async with create_connected_server_and_client_session(server.mcp) as mcp:
            response = await mcp.call_tool(tool, dict(course_id=COURSE[0], class_id=COURSE[1],
                                                      cpi=COURSE[2], **kwargs))
            self.assertFalse(response.isError, response.content)
            payload = json.loads(response.content[0].text)
            self.assertEqual(payload, response.structuredContent)
            return payload

    async def test_get_course_data_uses_registered_tool_with_structured_content(self):
        with patch.object(course_data, "list_course_data", return_value=CHILD) as listing, \
                patch.object(server, "get_client", return_value=Mock()):
            result = await self.call("get_course_data", cursor="cursor-77",
                                     keyword="复习", max_items=50)
        self.assertEqual(result, CHILD)
        listing.assert_called_once()

    async def test_download_course_data_uses_registered_tool(self):
        client = Mock()
        saved = {"path": str(Path("downloads") / "复习指南.docx"), "bytes": 12,
                 "name": "复习指南.docx", "course_id": "12", "data_id": "78"}
        with patch.object(course_download, "download_course_data",
                          return_value=saved) as download, \
                patch.object(server, "get_client", return_value=client):
            result = await self.call("download_course_data", data_id="78",
                                     cursor="cursor-77", filename="指南.docx",
                                     output_dir="downloads", max_mb=10)
        self.assertEqual(result, saved)
        download.assert_called_once_with(client, "12", "34", "56", "78", "cursor-77",
                                         "指南.docx", "downloads", 10)

    async def test_registered_tool_reports_chaoxing_error_payload(self):
        with patch.object(course_data, "list_course_data",
                          side_effect=ChaoxingError("资料页游标无效，请重新从根目录获取")), \
                patch.object(server, "get_client", return_value=Mock()):
            async with create_connected_server_and_client_session(server.mcp) as mcp:
                response = await mcp.call_tool("get_course_data",
                                               {"course_id": "12", "class_id": "34",
                                                "cpi": "56"})
        payload = json.loads(response.content[0].text)
        self.assertEqual(payload, {"error": "资料页游标无效，请重新从根目录获取"})


class CourseDataCliTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock()

    def test_cli_course_data_delegates(self):
        with patch.object(course_data, "list_course_data",
                          return_value=ROOT) as listing:
            result = call_cli("course-data", *COURSE, "--keyword", "题库",
                              "--cursor", "cursor-77", "--max-items", "80",
                              client=self.client)
        self.assertEqual(result, ROOT)
        listing.assert_called_once_with(self.client, "12", "34", "56",
                                        "cursor-77", "题库", 80)

    def test_cli_download_data_delegates(self):
        saved = {"path": "p", "bytes": 3, "name": "n", "course_id": "12", "data_id": "78"}
        with patch.object(course_download, "download_course_data",
                          return_value=saved) as download:
            result = call_cli("download-data", *COURSE, "78", "--cursor", "cursor-77",
                              "--filename", "指南.docx", "--output-dir", "downloads",
                              "--max-mb", "50", client=self.client)
        self.assertEqual(result, saved)
        download.assert_called_once_with(self.client, "12", "34", "56", "78",
                                         "cursor-77", "指南.docx", "downloads", 50)

    def test_cli_reports_chaoxing_error_and_exits(self):
        with patch.object(course_data, "list_course_data",
                          side_effect=ChaoxingError("登录会话不存在或已失效")):
            err = io.StringIO()
            with patch.object(cli.sys, "argv", ["superstar-checker", "course-data", *COURSE]), \
                    redirect_stdout(io.StringIO()), redirect_stderr(err), \
                    patch("superstar_checker.client.ChaoxingClient", return_value=self.client):
                with self.assertRaises(SystemExit) as caught:
                    cli.main()
        self.assertEqual(caught.exception.code, 1)
        self.assertIn("登录会话不存在或已失效", err.getvalue())


class MaterialsRegressionTests(unittest.TestCase):
    """get_materials 的调用方式、字段和数据源不受资料页新工具影响。"""

    def test_list_materials_keeps_chapter_attachment_fields(self):
        client = Mock()
        client.follow.return_value = SimpleNamespace(status_code=200, json=lambda: {
            "download": "https://mooc1.chaoxing.com/attach/1", "filesize": "1 MB"})
        chapters = [{"knowledge_id": "k1", "title": "第一章", "finished": False,
                     "job_count": 1}]
        with patch.object(materials, "fetch_chapters", return_value=chapters), \
                patch.object(materials, "fetch_card_attachments",
                             return_value=([{"objectId": "obj-1", "type": "document",
                                             "property": {"name": "第一章课件"}}], {})), \
                patch.object(course_data, "list_course_data",
                             side_effect=AssertionError("不应触碰资料页")):
            results = materials.list_materials(client, *COURSE)
        self.assertEqual(results, [MATERIAL_ROW])


class ToolRegistryTests(unittest.TestCase):
    def test_new_tools_registered(self):
        tools = server.mcp._tool_manager.list_tools()
        names = {tool.name for tool in tools}
        self.assertIn("get_course_data", names)
        self.assertIn("download_course_data", names)
        descriptions = " ".join(tool.description for tool in tools)
        self.assertIn("资料", descriptions)


if __name__ == "__main__":
    unittest.main(verbosity=2)
