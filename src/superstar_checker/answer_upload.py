"""作答文件按题预检、上传、写入同一份草稿。所有文件先在本机读取，写入不重试。"""

import io
import re
import stat
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlsplit
from zipfile import BadZipFile, ZipFile

from PIL import Image

from . import work
from .answer_formula import upload_formula
from .answer_media import DOCUMENTS, IMAGES, OBJECT_ID, AnswerMedia, size_label, valid_filename
from .client import ChaoxingError

_MIB = 1024 * 1024
_UPLOAD = "https://mooc1.chaoxing.com/upload-ans/ueditorupload/attachment"
_OFFICE = {"docx": "word/document.xml", "xlsx": "xl/workbook.xml", "pptx": "ppt/presentation.xml"}
_MIME = {
    "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif",
    "pdf": "application/pdf", "txt": "text/plain", "zip": "application/zip",
    "doc": "application/msword", "xls": "application/vnd.ms-excel", "ppt": "application/vnd.ms-powerpoint",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}


@dataclass(frozen=True)
class Upload:
    name: str
    ext: str
    body: bytes
    digest: bytes

    @property
    def kind(self):
        return "image" if self.ext in IMAGES else "file"


def _valid_content(body, ext):
    if ext == "pdf":
        return body.startswith(b"%PDF-") and b"%%EOF" in body[-1024:]
    if ext == "txt":
        return "\x00" not in body.decode("utf-8-sig")
    if ext in IMAGES:
        with Image.open(io.BytesIO(body), formats=["JPEG" if ext == "jpg" else ext.upper()]) as img:
            if img.width * img.height > 40_000_000:
                return False
            img.verify()
        return True
    if ext in _OFFICE or ext == "zip":
        # 只读目录，不解压、执行宏或访问外链。
        if not body.startswith(b"PK\x03\x04"):
            return False
        with ZipFile(io.BytesIO(body)) as archive:
            return ext == "zip" or {"[Content_Types].xml", _OFFICE[ext]} <= set(archive.namelist())
    return ext in ("doc", "xls", "ppt") and body.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1")


def _local_file(raw, label, allowed, remaining):
    if not isinstance(raw, str) or raw.startswith(("\\\\", "//")) or "\x00" in raw:
        raise ChaoxingError(f"{label}请指定本机普通文件。")
    path = Path(raw)
    ext = path.suffix[1:].lower()
    if (not path.is_absolute() or ".." in path.parts or path.is_reserved()
            or not valid_filename(path.name) or path.anchor.startswith(("\\\\", "//"))):
        raise ChaoxingError(f"{label}请使用本机绝对路径和有效文件名，不支持网络路径。")
    if ext not in IMAGES | DOCUMENTS or ("image" if ext in IMAGES else "file") not in allowed:
        raise ChaoxingError(f"{label}格式不支持或本题未开放该类附件。")
    try:
        for part in (*reversed(path.parents), path):
            info = part.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ChaoxingError(f"{label}不支持符号链接或重解析点。")
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= min(remaining, 20 * _MIB):
            raise ChaoxingError(f"{label}须为非空普通文件，单个不超过 20 MiB，合计不超过 40 MiB。")
        with path.open("rb") as stream:
            body = stream.read(info.st_size + 1)
        if len(body) != info.st_size or not _valid_content(body, ext):
            raise ChaoxingError(f"{label}内容与扩展名不符、读取时发生变化或图片超过 4000 万像素。")
    except (OSError, ValueError, BadZipFile, SyntaxError, Image.DecompressionBombError, NotImplementedError):
        raise ChaoxingError(f"{label}无法读取或格式异常，TXT 请用 UTF-8。") from None
    return Upload(path.name, ext, body, sha256(body).digest())


def _plan(state, attachments):
    questions = {q["id"]: q for q in state["questions"]}
    if set(attachments) - questions.keys():
        raise ChaoxingError("附件题目 ID 不在本次作业中，请按读题返回的 id 指定。")
    existing = state.get("answer_media", {})
    for qid, previous in existing.items():
        if not previous:
            raise ChaoxingError(f"第 {questions[qid]['number']} 题已有无法安全保留的媒体或编辑器不明确，已停止暂存。")
        if qid in attachments:
            raise ChaoxingError(f"第 {questions[qid]['number']} 题已有附件。改正文请省略该题附件，增删请在学习通操作。")
    planned, remaining, count = {}, 40 * _MIB, 0
    for qid, paths in attachments.items():
        q = questions[qid]
        if not q.get("attachment_types") or not q.get("rich_answer") or q.get("blank_count"):
            raise ChaoxingError(f"第 {q['number']} 题未识别到允许上传的作答编辑器。")
        if not isinstance(paths, list) or not 1 <= len(paths) <= 5 or count + len(paths) > 10:
            raise ChaoxingError("每题请提供 1–5 个文件的列表，整份作业最多 10 个。")
        count += len(paths)
        planned[qid], seen = [], set()
        for index, path in enumerate(paths, 1):
            label = f"第 {q['number']} 题附件 {index}："
            item = _local_file(path, label, q["attachment_types"], remaining)
            if item.digest in seen:
                raise ChaoxingError(f"{label}同一道题出现重复文件，请核对。")
            seen.add(item.digest)
            remaining -= len(item.body)
            planned[qid].append(item)
    return planned


def _receipt(response, file):
    if response.status_code != 200:
        raise ChaoxingError(f"上传返回 HTTP {response.status_code}。")
    try:
        result = response.json()
        if not isinstance(result, dict) or result.get("state") != "SUCCESS":
            raise ChaoxingError("学习通未确认上传成功。")
        url = urlsplit(urljoin(_UPLOAD, result["url"]))
        values = parse_qs(url.query, keep_blank_values=True, max_num_fields=16).get("objectId", [])
        match = re.fullmatch(f"({OBJECT_ID})(?:[.]([a-zA-Z0-9]{{1,8}}))?", values[0]) if len(values) == 1 else None
        if (url.scheme != "https" or url.netloc != "mooc1.chaoxing.com" or url.fragment
                or not url.path.endswith("/ueditorupload/read") or not match
                or result["original"] != file.name or str(result["size"]) != str(len(file.body))
                or result["fileType"].removeprefix(".").lower() != file.ext):
            raise ValueError
        if file.ext in IMAGES:
            suffix = (match[2] or file.ext).lower()
            if suffix != file.ext and {suffix, file.ext} != {"jpg", "jpeg"}:
                raise ValueError
            return AnswerMedia(match[1], suffix)
        return AnswerMedia(values[0], file.ext, file.name, size_label(len(file.body)))
    except (ValueError, AttributeError, KeyError, TypeError, RecursionError):
        raise ChaoxingError("上传回执的对象、名称、格式或大小无法核实。") from None


def _upload(client, uid, hidden, referer, file):
    mime = _MIME[file.ext]
    try:
        resp = client.request("POST", _UPLOAD, expected_uid=uid, timeout=45, max_bytes=128 * 1024,
                              follow_redirects=False, headers={"Referer": referer},
                              params={"uploadtype": "work", "source": "1", "uid": uid,
                                      "enc2": hidden["uploadEnc"], "t": hidden["uploadTimeStamp"]},
                              data={"name": file.name, "type": mime, "size": str(len(file.body))},
                              files={"upfile": (file.name, file.body, mime)})
    except ChaoxingError:
        raise ChaoxingError("上传中断或登录状态改变，结果未知。") from None
    return _receipt(resp, file)


def _destination(state, uid):
    hidden = state["hidden"]
    if not uid or hidden.get("userId") != uid or not (hidden.get("workAnswerId") or hidden.get("answerId")):
        raise ChaoxingError("作答账号或记录无法核对，请重新读题。")
    page = state["page_url"]
    try:
        target = urljoin(page, state["action"])
        parsed = urlsplit(target)
        query = parse_qs(parsed.query, keep_blank_values=True, max_num_fields=128)
    except ValueError:
        raise ChaoxingError("作业暂存地址格式异常。") from None
    if (not work._allowed_question_url(page) or not work._allowed_question_url(target)
            or urlsplit(page).netloc != parsed.netloc or parsed.fragment
            or not re.fullmatch(r"(?:mooc1(?:-\d+)?|mooc2-ans)\.chaoxing\.com", parsed.netloc)
            or not re.fullmatch(r"addStudentWorkNew(?:Web)?", parsed.path.rsplit("/", 1)[-1])
            or any(k.lower() == "pyflag" for k in query)):
        raise ChaoxingError("公式和附件只允许写入同站的学习通作业暂存表单。")
    identity = {k.lower(): hidden.get(k) for k in ("courseId", "classId", "workId", "workAnswerId", "answerId",
                                                   "userId", "jobid", "knowledgeid", "cpi")}
    for name, values in query.items():
        key = name.lower().lstrip("_")
        key = {"clazzid": "classid", "uid": "userid"}.get(key, key)
        if key in identity and values != [identity[key]]:
            raise ChaoxingError("暂存地址与作答记录不一致，请重新读题。")
    return target


def _layout(state):
    return [(q["id"], q["type"], q.get("declared_blanks"), q.get("attachment_types"), q.get("rich_answer"),
             q.get("answer_formats"), q.get("formula_count"))
            for q in state["questions"]]


def _refresh(client, state, uid):
    # 重新打开页面，避免使用过期的上传参数或覆盖他处新加的附件。只用本次页面的表单。
    try:
        page = client.follow(state["page_url"], allow_url=work._allowed_question_url, expected_uid=uid,
                             headers={"Cache-Control": "no-cache"}, timeout=30, max_bytes=work._PAGE_LIMIT)
        fresh = work._read_questions(page)
    except ChaoxingError:
        raise ChaoxingError("无法核对作答页，请重新读题。") from None
    if (not fresh["action"] or not work.same_draft(state, fresh["hidden"], str(page.url))
            or fresh["answer_fields"] != state["answer_fields"] or _layout(fresh) != _layout(state)
            or fresh["draft_fingerprint"] != state.get("draft_fingerprint")
            or fresh["answer_media"] != state.get("answer_media", {})):
        raise ChaoxingError("作答记录、编辑器、原答案或附件有变化，请重新读题。")
    target = _destination({**fresh, "page_url": str(page.url)}, uid)
    if urlsplit(target).path != urlsplit(_destination(state, uid)).path:
        raise ChaoxingError("暂存表单已变化，请重新读题。")
    return target, fresh["hidden"], fresh["answer_media"]


def save_with_media(client, key, state, answers, counts, attachments, confirm_upload, formulas):
    planned = _plan(state, attachments)
    uid = str(client.uid)
    _destination(state, uid)
    # 预览后只能上传同题、同名、同内容的文件；缓存摘要，不缓存本机路径和文件内容。
    manifest = {qid: [(item.name, item.digest) for item in files] for qid, files in planned.items()}
    manifest = (manifest, formulas.manifest(answers) if formulas else None)
    if (planned or formulas) and confirm_upload is not True:
        state["upload_preview"] = manifest
        return {"status": False, "stage": "preview", "uploaded_count": 0, "draft_attempted": False,
                **(formulas.preview(state["questions"]) if formulas else {}),
                "files": [{"id": q["id"], "question": q["number"], "name": item.name, "type": item.kind,
                           "bytes": len(item.body)} for q in state["questions"] for item in planned.get(q["id"], [])],
                "message": "仅本机检查，未上传或暂存。仅经用户授权后传 confirm_upload=true。"}
    if formulas and "upload_preview" not in state:
        raise ChaoxingError("公式须先用 confirm_upload=false 预览，确认后再上传并暂存。")
    if (planned or formulas) and state.get("upload_preview", manifest) != manifest:
        raise ChaoxingError("答案、公式或附件与预览不符，请重新预览。未上传或暂存。")
    target, hidden, media = _refresh(client, state, uid)
    uploaded, stage, position = 0, "upload", {}
    if work._WORK_CACHE.get(key) is not state:
        raise ChaoxingError("读题状态有变化，请重新核对。")
    state["refresh_required"] = True
    urls = {}
    try:
        for item in formulas.images.values():
            position = {"question": next(loc["question"] for loc in formulas.locations if loc["image"] == item.index),
                        "formula_image": item.index}
            if work._WORK_CACHE.get(key) is not state:
                raise ChaoxingError("读题状态有变化。")
            urls[item.index] = upload_formula(client, uid, hidden, state["page_url"], item)
            uploaded += 1
        for q in state["questions"]:
            qid = q["id"]
            if qid in formulas.parts:
                answers["answer" + qid] = formulas.html(qid, urls)
            for index, file in enumerate(planned.get(qid, []), 1):
                position = {"question": q["number"], "attachment": index}
                if work._WORK_CACHE.get(key) is not state:
                    raise ChaoxingError("读题状态有变化。")
                item = _upload(client, uid, hidden, state["page_url"], file)
                uploaded += 1
                media[qid] = (*media.get(qid, ()), item)
            if qid in media:
                answers["answer" + qid] += "".join(item.html() for item in media[qid])
        if formulas:
            # 每张公式都要上传再下载核图。长推导耗时较长，落笔前再检查手机端是否已改动草稿。
            position = {}
            target, hidden, _ = _refresh(client, state, uid)
        if work._WORK_CACHE.get(key) is not state:
            raise ChaoxingError("读题状态有变化。")
        stage, position = "draft", {}
        # 公式是正文的一部分，无普通附件的公式题也需要富文本回读。
        to_check = {**dict.fromkeys(formulas.parts, ()), **media}
        result = work._post_draft(client, state, target, {**hidden, **answers}, counts, media=to_check, uid=uid)
    except ChaoxingError as error:
        message = str(error) + "未发起暂存。" if stage == "upload" else "暂存中断，结果未知。"
        return {"status": False, "saved_only": True, "stage": stage, **position, "uploaded_count": uploaded,
                "platform_accepted": None, "draft_attempted": stage == "draft",
                "verification": {"status": "not_attempted"}, "error": message + "请在学习通核对，勿自动重发。"}
    result.update(uploaded_count=uploaded, draft_attempted=True,
                  stage="draft" if result["verification"]["status"] == "not_attempted" else "verification")
    if formulas:
        result.update(formula_count=len(formulas.locations), formula_uploads=len(urls))
    if result["status"]:
        state.pop("upload_preview", None)
        state["answer_media"] = media
        for q in state["questions"]:
            if q["id"] in formulas.parts:
                q["formula_count"] = len(formulas.parts[q["id"]]) // 2
            if q["id"] in media:
                q.pop("attachment_types", None)
                q["attachment_count"] = len(media[q["id"]])
        state["refresh_required"] = False
    else:
        result["message"] = "未核实整份草稿，请重新读题并在学习通核对，勿自动重发。"
    return result
