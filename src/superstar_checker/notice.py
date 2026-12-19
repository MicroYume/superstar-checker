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
from urllib.parse import parse_qs, urljoin, urlsplit

from .client import CaptchaRequired, ChaoxingError, ChaoxingClient, SessionExpired

NOTICE_HOST = "https://notice.chaoxing.com"
MAX_NOTICE_PAGES = 200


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


def _task_fields(web):
    """旧通知只在学习通的跳转链接中携带任务类型和编号。只解析，不访问链接。"""
    from .work import MOOC1, is_chaoxing_url

    kind = str(web.get("examOrWork") or "").strip().lower()
    if web.get("classId") and web.get("clazzId") and str(web["classId"]) != str(web["clazzId"]):
        return "unknown", None, None, None
    ids = [web.get("courseId"), web.get("clazzId") or web.get("classId"), web.get("examOrWorkId")]
    query = {}
    try:
        link = web.get("url")
        url = urljoin(MOOC1, link if isinstance(link, str) else "")
        parsed = urlsplit(url)
        if is_chaoxing_url(url) and parsed.path.rstrip("/").lower() == "/examapi/intoexamorwork":
            query = parse_qs(parsed.query, max_num_fields=64)
    except ValueError:
        return "unknown", None, None, None
    kinds = {str(v).strip().lower() for v in [kind, *query.get("workOrExam", [])] if v}
    if len(kinds) > 1:
        return "unknown", None, None, None
    kind = next(iter(kinds), "")
    if kind not in ("work", "exam"):
        # 兼容只有作业编号的旧结构。单独的网页附件类型 25 不能证明是作业。
        if kind or not ids[2] or web.get("url"):
            return "unknown", None, None, None
        kind = "work"
    for pos, key in enumerate(("courseId", "classId", "taskrefId")):
        values = set(query.get(key, []))
        if len(values) > 1 or (values and ids[pos] and str(ids[pos]) not in values):
            return "unknown", None, None, None
        value = next(iter(values), "")
        if not ids[pos] and value.isascii() and value.isdecimal() and len(value) <= 32:
            ids[pos] = value
    return kind, *ids


def _notice_entries(item: dict, expand: bool):
    """通知列表每条显示一次；核对待办时展开每个作业和考试附件。"""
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
        kind, cid, clazz, wid = _task_fields(web)
        if kind == "unknown" and str(att.get("attachmentType")) != "25" and not (
                web.get("examOrWork") or web.get("examOrWorkId")):
            continue
        entry = {**base, "type": kind, "title": web.get("title"), "homework_id": wid,
                 "course_id": cid, "class_id": clazz, "publish_time": web.get("content"),
                 "url": web.get("url") if isinstance(web.get("url"), str) else None}
        if kind == "exam":
            entry["exam_id"] = wid
        if kind == "unknown":
            entry["reason"] = "通知类型缺失或编号冲突，无法区分作业与考试"
        if expand:
            entry["attachment_index"] = index
        if kind == "work" and wid:
            from . import work as _work
            if cid and clazz:
                _work._NOTICE_CLASSES.setdefault(str(wid), set()).add((str(cid), str(clazz)))
            if entry["url"]:
                _work._LIST_CACHE.setdefault(str(wid), entry["url"])
            if entry["url"] and entry["title"]:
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


def named_notices(client, folder_name, keyword, limit, unread_only, course_name="", course_id=""):
    folder_uuid = ""
    if folder_name:
        folders = list_folders(client)
        match = next((f for f in folders if f["name"] == folder_name), None)
        if match is None:
            raise ChaoxingError(f"没有叫 {folder_name!r} 的文件夹，现有: {[f['name'] for f in folders]}")
        folder_uuid = match["uuid"]
    return list_notices(client, folder_uuid, keyword, limit, unread_only,
                        course_name=course_name, course_id=course_id)


def _course_names(client, required):
    from . import work
    try:
        courses = work.list_courses(client)
    except (SessionExpired, CaptchaRequired):
        raise
    except (ChaoxingError, ValueError) as exc:
        if required:
            raise ChaoxingError("暂时无法按课程名筛选，请稍后重试或改用 course_id。") from exc
        return {}
    return {(str(c["course_id"]), str(c["class_id"])): c.get("name") or "" for c in courses}


def list_notices(client: ChaoxingClient, folder_uuid: str = "", keyword: str = "",
                 limit: int = 50, unread_only: bool = False, *,
                 course_name: str = "", course_id: str = "") -> list[dict]:
    """先按班级补齐课程名，匹配后再截取 limit 条，保留独立通知。"""
    if limit < 1:
        raise ChaoxingError("limit 必须为正整数。")
    course_name = course_name.strip().casefold()
    keyword = keyword.strip()
    needle = keyword.casefold()
    names = _course_names(client, bool(course_name))
    # 平台 kw 只搜标题。命中课程名时需在完整的文件夹分页里同时匹配标题和课程。
    local = bool(needle and any(needle in name.casefold() for name in names.values()))
    out, last_value, seen = [], "", set()
    for _ in range(MAX_NOTICE_PAGES):
        rows, last_value, _ = notice_page(client, folder_uuid, "" if local else keyword, last_value)
        for parsed in rows:
            if unread_only and parsed.get("is_read"):
                continue
            cid = str(parsed.get("course_id") or "")
            if course_id and str(course_id) != cid:
                continue
            name = names.get((cid, str(parsed.get("class_id") or "")), "")
            if course_name and course_name not in name.casefold():
                continue
            title = str(parsed.get("title") or parsed.get("content") or "")
            if local and needle not in name.casefold() and needle not in title.casefold():
                continue
            out.append({**parsed, "course_name": name} if cid else parsed)
            if len(out) == limit:
                return out
        if not last_value or last_value in seen:
            break
        seen.add(last_value)
    return out
