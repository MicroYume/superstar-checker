"""将一条已核实的作业通知归档，并按通知编号回读目标文件夹。"""

import json
from threading import Lock

from . import notice, work
from .client import ChaoxingError

FOLDER_NAME = "已完成作业"
_LOCK = Lock()
_SUBMITTED = {"已交", "已提交", "已完成", "待批阅", "待批改", "已批阅", "已批改"}


def _find_notice(client, folder, notice_id):
    after, seen = "", set()
    for _ in range(notice.MAX_NOTICE_PAGES):
        rows, after, warning = notice.raw_notice_page(client, folder, after=after)
        for row in rows:
            if str(row.get("idCode") or "") == notice_id:
                return row
        if warning or (after and after in seen):
            raise ChaoxingError("收件箱分页中断，无法确认通知位置")
        if not after:
            return None
        seen.add(after)
    raise ChaoxingError(f"收件箱达到 {notice.MAX_NOTICE_PAGES} 页读取上限，无法确认通知位置")


def _folder(client):
    matches = [row for row in notice.list_folders(client) if row["name"] == FOLDER_NAME]
    if len(matches) > 1 or (matches and not matches[0]["uuid"]):
        raise ChaoxingError("无法唯一确定「已完成作业」文件夹")
    return matches[0]["uuid"] if matches else None


def _post(client, operation, data):
    response = client.request("POST", f"{notice.NOTICE_HOST}/pc/notice/{operation}", data=data,
                              max_bytes=1024 * 1024, headers={"X-Requested-With": "XMLHttpRequest",
                              "Referer": f"{notice.NOTICE_HOST}/pc/notice/myNotice"})
    if response.status_code != 200:
        raise ChaoxingError(f"收件箱操作返回 HTTP {response.status_code}")
    try:
        body = response.json()
    except ValueError as exc:
        raise ChaoxingError("收件箱未返回操作结果") from exc
    if not isinstance(body, dict) or not notice._as_bool(body.get("status")):
        raise ChaoxingError("学习通未确认收件箱操作")


def _assignment(client, raw):
    # 移动的单位是整条通知。只处理单一作业，混合附件或折叠通知保留原位。
    attachments = raw.get("attachment")
    if isinstance(attachments, str):
        try:
            attachments = json.loads(attachments)
        except ValueError:
            return None
    if not isinstance(attachments, list) or len(attachments) != 1 or notice._as_bool(raw.get("foldFlag")):
        return None
    # 移动通知要求原附件明确标为作业，不能仅凭旧链接或标题推断。
    attachment = attachments[0]
    web = attachment.get("att_web") if isinstance(attachment, dict) else None
    if not isinstance(web, dict) or web.get("examOrWork") != "work":
        return None
    (entry,) = notice._notice_entries(raw, expand=True)
    if entry["type"] != "work" or not all(entry.get(k) for k in ("course_id", "class_id", "homework_id")):
        return None
    for course in work.list_courses(client):
        if (str(course["course_id"]), str(course["class_id"])) != (str(entry["course_id"]), str(entry["class_id"])):
            continue
        seen = set()
        for page in range(1, 11):
            rows = work.list_homeworks(client, course["course_id"], course["class_id"], course["cpi"], page=page)
            for row in rows:
                if str(row["work_id"]) == str(entry["homework_id"]):
                    return {"course": course["name"], "title": row["title"] or entry["title"],
                            "platform_status": row["status"].strip()}
            ids = {r["work_id"] for r in rows}
            if not ids - seen:
                break
            seen.update(ids)
        break
    return None


def archive(client, notice_id, *, preview=True):
    if not isinstance(notice_id, str) or not notice_id or len(notice_id) > 256 or any(
            c in ",，" or c.isspace() or not c.isprintable() for c in notice_id):
        raise ChaoxingError("请使用一条收件箱通知的 id")
    with _LOCK:
        target = _folder(client)
        if target and _find_notice(client, target, notice_id):
            return {"status": "already_archived", "folder": FOLDER_NAME}
        raw = _find_notice(client, "", notice_id)
        if raw is None or raw.get("folderUUID") or raw.get("folderName"):
            return {"status": "skipped", "reason": "通知不在默认收件箱，或已有分类"}
        assignment = _assignment(client, raw)
        if assignment is None or assignment["platform_status"] not in _SUBMITTED:
            return {"status": "skipped", "reason": "未能确认该通知只对应一份已交作业", **(assignment or {})}
        result = {**assignment, "folder": FOLDER_NAME}
        if preview:
            return {**result, "status": "ready"}
        if not target:
            _post(client, "addFolder", {"folderName": FOLDER_NAME})
            target = _folder(client)
            if not target:
                raise ChaoxingError("未能找到新建的文件夹，通知尚未移动")
        # 响应丢失时也按通知编号回读，避免重复发送移动请求。
        warning = ""
        try:
            _post(client, "moveNoticeToFolder", {"noticeIds": notice_id, "folder_uuid": target})
        except ChaoxingError as exc:
            warning = str(exc)
        try:
            verified = _find_notice(client, target, notice_id)
        except ChaoxingError:
            verified = None
        if verified:
            return {**result, "status": "archived"}
        return {**result, "status": "unconfirmed", "reason": warning or "尚未在目标文件夹回读到该通知"}
