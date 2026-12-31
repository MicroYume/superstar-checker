"""通过内存 MCP 和模拟 HTTP 串起目录导航、权限复查及附件落盘。"""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from mcp.shared.memory import create_connected_server_and_client_session

from superstar_checker import server
from superstar_checker.client import ChaoxingClient


class CourseDataFlowTests(unittest.IsolatedAsyncioTestCase):
    async def test_download_reopens_folder_with_fresh_signature_and_permissions(self):
        listing = "https://mooc2-ans.chaoxing.com/mooc2-ans/coursedata/stu-datalist"
        payload = b"%PDF-1.7\n%fixture\n%%EOF"
        downloads = []
        revision = 0
        allowed = True

        def route(request):
            nonlocal revision
            url = request.url
            self.assertEqual(request.method, "GET")
            if url.path == "/visit/stucoursemiddle":
                revision += 1
                return httpx.Response(200, html=(
                    f'<a href="{listing}?courseid=11&amp;clazzid=22&amp;cpi=33'
                    f'&amp;enc=root{revision}&amp;openc=open{revision}">资料</a>'))
            if url.path.endswith("/stu-datalist"):
                self.assertEqual(url.host, "mooc2-ans.chaoxing.com")
                self.assertEqual(url.params["openc"], f"open{revision}")
                if url.params.get("dataId", "0") == "0":
                    self.assertEqual(url.params["enc"], f"root{revision}")
                    return httpx.Response(200, html=f"""
                        <input type="hidden" id="dataId" value="0">
                        <ul class="dataBody_td" type="afolder" id="77" dataname="讲义">
                          <li><dt onclick="toOpen('讲义','afolder',77,'','','',2,1,'2','sub{revision}','','0','')">讲义</dt></li>
                        </ul>""")
                self.assertEqual(url.params["dataId"], "77")
                self.assertEqual(url.params["enc"], f"sub{revision}")
                return httpx.Response(200, html=f"""
                    <input type="hidden" id="dataId" value="77">
                    <ul class="dataBody_td" id="78" type="pdf" dataname="实验手册.pdf"
                        isdown="{int(allowed)}"><li class="dataBody_size_stu">1 KB</li></ul>""")
            if url.path.endswith("/coursedata/downloadData"):
                self.assertEqual(url.host, "mooc1.chaoxing.com")
                downloads.append(url.params["dataId"])
                self.assertIn("vc3=fixture", request.headers["cookie"])
                self.assertIn("dataId=77", request.headers["referer"])
                return httpx.Response(302, headers={"Location": "https://p.ananas.chaoxing.com/file"})
            self.assertEqual(str(url), "https://p.ananas.chaoxing.com/file")
            return httpx.Response(200, content=payload, headers={"Content-Type": "application/pdf"})

        session = {"uid": "fixture", "cookies": {"vc3": "fixture"}}
        with patch("superstar_checker.session_store.load", return_value=session), TemporaryDirectory() as tmp:
            with httpx.Client(transport=httpx.MockTransport(route)) as http, \
                    patch.object(httpx, "Client", return_value=http), \
                    patch.object(server, "get_client", return_value=ChaoxingClient(min_interval=0)):
                async with create_connected_server_and_client_session(server.mcp) as mcp:
                    async def call(tool, **kwargs):
                        response = await mcp.call_tool(tool, dict(course_id="11", class_id="22", cpi="33", **kwargs))
                        self.assertFalse(response.isError, response.content)
                        self.assertEqual(json.loads(response.content[0].text), response.structuredContent)
                        return response.structuredContent

                    root = await call("get_course_data")
                    self.assertNotIn("error", root)
                    cursor = root["items"][0]["cursor"]
                    child = await call("get_course_data", cursor=cursor)
                    self.assertNotIn("error", child)
                    self.assertEqual(child["path"], ["资料", "讲义"])
                    args = dict(cursor=cursor, data_id=child["items"][0]["data_id"], output_dir=tmp)
                    saved = await call("download_course_data", **args)
                    self.assertNotIn("error", saved)
                    target = Path(tmp) / "实验手册.pdf"
                    self.assertEqual(Path(saved["path"]), target)
                    self.assertEqual(target.read_bytes(), payload)
                    allowed = False
                    self.assertIn("error", await call("download_course_data", **args))
                    self.assertEqual(downloads, ["78"])
                    self.assertEqual(list(Path(tmp).iterdir()), [target])
