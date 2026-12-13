"""超星收件箱（notice.chaoxing.com 站内通知）。

入口：直接访问 https://notice.chaoxing.com/pc/notice/myNotice 建立该域会话
接口（同源）：
- POST /pc/notice/getNoticeFolders  文件夹列表
- POST /pc/notice/getNoticeList     消息列表（响应在 notices.list，游标 notices.lastGetId）

老师发的作业/测验通知带结构化 attachment（attachmentType=25）：
{examOrWorkId, examOrWork: "work"/"exam", clazzId, courseId, title, url, content(时间)}
普通文本通知：content 正文、createrName 发件人、isread 已读、imgs 图片。
"""

import json
from urllib.parse import urljoin

from .client import ChaoxingError, ChaoxingClient

NOTICE_HOST = "https://notice.chaoxing.com"


def _as_bool(value) -> bool:
    """兼容接口返回 0/1、布尔值或字符串形式的状态字段。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return str(value or "").strip().lower() in {"1", "true", "yes", "y"}


def _ensure_session(client: ChaoxingClient) -> None:
    """确保已持有 notice.chaoxing.com 域的会话 cookie（冷启动走一遍入口）。

    个人门户不再内嵌带 ?s= 签名的收件箱链接（菜单改由 JS 异步加载），
    直接访问 myNotice 页面即可在 notice 域建立会话；未登录时会被跳回
    passport2，由 ChaoxingClient.follow 抛出 SessionExpired。
    """
    jar = client._client.cookies.jar
    if not any(getattr(c, "domain", "").endswith("notice.chaoxing.com") for c in jar):
        from .work import is_chaoxing_url
        client.follow(f"{NOTICE_HOST}/pc/notice/myNotice", allow_url=is_chaoxing_url, max_bytes=6 * 1024 * 1024,
                      headers={"Referer": "https://i.chaoxing.com/"})


def _raw_notices(client: ChaoxingClient, folder_uuid: str, keyword: str,
                 last_value: str, notice_type: str = "") -> dict:
    resp = client.request("POST", f"{NOTICE_HOST}/pc/notice/getNoticeList", data={
        "type": "2", "notice_type": notice_type, "lastValue": last_value,
        "sort": "", "folderUUID": folder_uuid, "kw": keyword,
        "startTime": "", "endTime": "", "gKw": "", "gName": "", "year": "",
        "tag": "", "fidsCode": "", "queryFolderNoticePrevYear": "",
        "filterSenderPuids": "",
    }, max_bytes=6 * 1024 * 1024, headers={"Content-Type": "application/x-www-form-urlencoded",
                "X-Requested-With": "XMLHttpRequest",
                "Referer": f"{NOTICE_HOST}/pc/notice/myNotice"})
    body = resp.json()
    if not body.get("status"):
        raise ChaoxingError(f"获取消息列表失败: {body.get('msg')}")
    return body


def list_folders(client: ChaoxingClient) -> list[dict]:
    """收件箱文件夹列表（含用户自建文件夹与未读/总数）。"""
    _ensure_session(client)
    resp = client.request("POST", f"{NOTICE_HOST}/pc/notice/getNoticeFolders", max_bytes=1024 * 1024,
                          headers={"X-Requested-With": "XMLHttpRequest",
                                   "Referer": f"{NOTICE_HOST}/pc/notice/myNotice"})
    body = resp.json()
    if not body.get("status"):
        raise ChaoxingError(f"获取文件夹失败: {body.get('msg')}")
    return [{"name": f.get("folderName"), "uuid": f.get("uuid"),
             "notice_count": f.get("noticeCount", 0),
             "unread": f.get("noReadCount", 0)}
            for f in (body.get("msg") or [])]


def _notice_entries(item: dict, expand: bool):
    """通知列表每条显示一次；核对待办时展开每个作业附件。"""
    base = {
        "id": item.get("idCode"),
        "sender": item.get("createrName"),
        "time": item.get("completeTime"),
        "is_read": _as_bool(item.get("isread", 0)),
        "type": "text",
    }
    atts = item.get("attachment") or []
    if isinstance(atts, str):
        try:
            atts = json.loads(atts)
        except ValueError:
            atts = []
    entries = []
    for index, att in enumerate(atts if isinstance(atts, list) else []):
        web = att.get("att_web") if isinstance(att, dict) else None
        if not isinstance(web, dict):
            continue
        kind, wid = web.get("examOrWork"), web.get("examOrWorkId")
        if not kind and not wid and str(att.get("attachmentType")) != "25":
            continue
        entry = {**base, "type": kind or "work", "title": web.get("title"), "homework_id": wid,
                 "course_id": web.get("courseId"), "class_id": web.get("clazzId"),
                 "publish_time": web.get("content"), "url": web.get("url")}
        if expand:
            entry["attachment_index"] = index
        if wid and entry["url"]:
            from . import work as _work
            _work._LIST_CACHE.setdefault(str(wid), entry["url"])
            if entry["title"]:
                _work._WORK_TITLES.setdefault(urljoin(_work.MOOC1, entry["url"]), entry["title"])
        entries.append(entry)
        if not expand:
            break
    if entries:
        return entries
    base["content"] = (item.get("content") or "")[:500]
    imgs = item.get("imgs") or []
    if imgs:
        base["images"] = [i.get("imgUrl") for i in imgs if i.get("imgUrl")]
    return [base]


def raw_notice_page(client, folder_uuid, keyword="", after=""):
    _ensure_session(client)
    notices = _raw_notices(client, folder_uuid, keyword, after).get("notices") or {}
    items = notices.get("list") or []
    following = str(notices.get("lastGetId") or "")
    finished = _as_bool(notices.get("lastPage"))
    warning = ""
    if "lastPage" in notices and not finished and not following and items:
        warning = "平台标有下一页但缺少分页位置，后续通知未核对"
    if finished:
        following = ""
    return items, following, warning


def notice_page(client, folder_uuid, keyword="", after="", *, expand=False):
    items, following, warning = raw_notice_page(client, folder_uuid, keyword, after)
    return [row for item in items for row in _notice_entries(item, expand)], following, warning


def named_notices(client, folder_name, keyword, limit, unread_only):
    folder_uuid = ""
    if folder_name:
        folders = list_folders(client)
        match = next((f for f in folders if f["name"] == folder_name), None)
        if match is None:
            raise ChaoxingError(f"没有叫 {folder_name!r} 的文件夹，现有: {[f['name'] for f in folders]}")
        folder_uuid = match["uuid"]
    return list_notices(client, folder_uuid, keyword, limit, unread_only)


def list_notices(client: ChaoxingClient, folder_uuid: str = "", keyword: str = "",
                 limit: int = 50, unread_only: bool = False) -> list[dict]:
    """拉取通知列表（自动翻页到 limit 条），归一化输出。"""
    out, last_value, seen = [], "", set()
    for _ in range(20):  # 翻页保护
        rows, last_value, _ = notice_page(client, folder_uuid, keyword, last_value)
        for parsed in rows:
            if unread_only and parsed.get("is_read"):
                continue
            out.append(parsed)
        if len(out) >= limit:
            out = out[:limit]
            break
        if not last_value or last_value in seen:
            break
        seen.add(last_value)
    return out
