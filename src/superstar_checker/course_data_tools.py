"""注册课程「资料」页 MCP 工具，与章节附件（get_materials）分开。"""

from typing import Any

from . import course_data, course_download


def register(mcp, get_client, guard, list_tool):
    @list_tool
    @guard
    def get_course_data(course_id: str, class_id: str, cpi: str, cursor: str = "",
                        keyword: str = "", max_items: int = 200) -> Any:
        """列出课程「资料」页当前目录的条目（章节任务点附件仍用 get_materials）。
        cursor 为空查根目录；把文件夹条目的 cursor 原样回传展开下一层，
        parent_cursor 返回上一级。keyword 按名称筛选当前目录；条目超过
        max_items（上限 200）时 truncated=true。条目含 data_id、kind
        （folder/file/book/url）、file_type、size、uploaded_at、uploader 和 downloadable。"""
        client = get_client()
        client.ensure_login()
        return course_data.list_course_data(client, course_id, class_id, cpi,
                                            cursor, keyword, max_items)

    @list_tool
    @guard
    def download_course_data(course_id: str, class_id: str, cpi: str, data_id: str,
                             cursor: str = "", filename: str = "",
                             output_dir: str = "", max_mb: int = 200) -> Any:
        """下载课程「资料」页的一个文件，data_id 来自 get_course_data。
        cursor 传文件所在目录的游标（根目录留空），不递归、不批量。默认保存到
        ~/.superstar-checker/exports/course-data/<course_id>/，output_dir 可改目录，
        filename 可改名，重名自动加序号。返回绝对路径、字节数和原始文件名。
        图书、外链和文件夹条目会被拒绝。"""
        client = get_client()
        client.ensure_login()
        return course_download.download_course_data(client, course_id, class_id, cpi,
                                                    data_id, cursor, filename,
                                                    output_dir, max_mb)
