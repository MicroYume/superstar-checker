"""浏览课程「资料」页。游标只记录课程和目录 ID，签名与下载权限每次从页面获取。"""

import base64
import json
import re
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlsplit

from bs4 import BeautifulSoup

from .client import ChaoxingClient, ChaoxingError, SessionExpired
from .study import MOOC1
from .work import course_page, is_chaoxing_url

_DATA_PAGE = "资料"
_MAX_DEPTH = 5
_MAX_PAGES = 20
_MAX_BYTES = 6 * 1024 * 1024
_KNOWN_EXTS = {"pptx", "ppt", "docx", "doc", "xlsx", "xls", "pdf", "zip", "rar",
               "7z", "mp4", "mp3", "txt", "md", "jpg", "png", "gif"}
_EXT_RE = re.compile(r"^[A-Za-z0-9]{1,10}$")
_SIZE_RE = re.compile(r"\d+(?:\.\d+)?\s*[KMG]?B", re.I)
_DATE_RE = re.compile(r"\d{4}[-/.]\d{1,2}[-/.]\d{1,2}")
_LIST_PATH = re.compile(r"/coursedata(?:/stu-datalist)?/?$", re.I)


def _digits(value) -> str:
    text = str(value or "").strip()
    return text if re.fullmatch(r"[0-9]{1,32}", text) else ""


def _cell_text(el) -> str:
    return re.sub(r"\s+", " ", el.get_text(" ", strip=True))


def _to_open_args(row) -> list[str]:
    """只读 toOpen 的字面参数，不执行页面脚本。名称可能含逗号和转义引号。"""
    for node in [row, *row.select("[onclick]")]:
        text = node.get("onclick", "")
        start = re.search(r"\btoOpen\s*\(", text)
        if not start:
            continue
        args = []
        pos = start.end()
        while len(args) < 10:
            token = _ARG.match(text, pos)
            if not token:
                break
            arg = token[1].strip()
            if arg.startswith(("'", '"')):
                arg = re.sub(r"\\(['\"\\])", r"\1", arg[1:-1])
            args.append(arg)
            if token[2] == ")":
                break
            pos = token.end()
        if args:
            return args
    return []


_ARG = re.compile(r"""\s*('(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|[^,()'"\s]*)\s*([,)])""")


def _ext_of(name: str) -> str:
    dot = name.rfind(".")
    if dot <= 0:
        return "other"
    ext = name[dot + 1:].lower()
    return ext if _EXT_RE.match(ext) else "other"


def _classify(type_name: str, name: str) -> tuple[str, str]:
    lowered = (type_name or "").lower()
    if lowered == "afolder":
        return "folder", "folder"
    if lowered == "book":
        return "book", "book"
    if lowered == "url":
        return "url", "url"
    if lowered in _KNOWN_EXTS:
        return "file", lowered
    ext = _ext_of(name)
    if ext != "other":
        return "file", ext
    return "file", lowered or "other"


def _size_of(el) -> str:
    size_el = el.select_one(".dataBody_size_stu") or el.select_one("[class*=size]")
    if not size_el:
        return ""
    match = _SIZE_RE.search(_cell_text(size_el))
    return match.group(0).replace(" ", "") if match else ""


def _meta_of(el, name: str) -> tuple[str, str]:
    by = el.select_one(".dataBody_creater_stu, .dataBody_author, .dataBody_creator, "
                       ".dataBody_uploadName, .uploader, [class*=uploader]")
    uploader = el.get("uploader") or (_cell_text(by) if by else "")
    time_cell = el.select_one(".dataBody_time_stu")
    uploaded_at = el.get("uploadtime") or (_cell_text(time_cell) if time_cell else "")
    if uploader and uploaded_at:
        return uploaded_at, uploader
    for cell in el.find_all(["td", "span", "div", "p", "li"]):
        text = _cell_text(cell)
        if not text or text == name:
            continue
        if not uploaded_at and (match := _DATE_RE.search(text)):
            uploaded_at = match.group(0)
        if not uploader and text.startswith("上传"):
            uploader = re.sub(r"^上传(?:者|人)?[:：]?\s*", "", text).strip() or text
    return uploaded_at, uploader


def _parse_rows(soup) -> list[dict]:
    entries: list[dict] = []
    seen: set[str] = set()
    for el in soup.select("ul.dataBody_td[type][id], tr[type][id]"):
        data_id = _digits(el["id"])
        if not data_id or data_id in seen:
            continue
        seen.add(data_id)
        type_name = str(el.get("type") or "").lower()
        args = _to_open_args(el)
        title = el.select_one("a.rename_title[title], a[name][title]")
        name = (el.get("dataname") or el.get("data-name") or (title and title["title"])
                or (args and unquote(args[0])) or _cell_text(el)[:120]).strip()
        kind, file_type = _classify(type_name, name)
        uploaded_at, uploader = _meta_of(el, name)
        size = _size_of(el)
        url = ""
        isdown = str(el.get("isdown") or el.get("data-isdown") or "").strip()
        folder_enc = ""
        if kind == "url":
            anchor = el.select_one("a[href]")
            url = (el.get("url") or el.get("href") or (args[5] if len(args) > 5 else "")
                   or (anchor and anchor["href"]) or "")
            if url.lower().startswith(("http%3a", "https%3a")):
                url = unquote(url)
        elif kind == "folder":
            folder_enc = el.get("enc") or el.get("data-enc") or (args[9] if len(args) >= 10 else "")
        elif kind == "file":
            link = el.select_one('a[href*="/coursedata/downloadData"]')
            url = (link and link["href"]) or el.get("href", "")
        downloadable = kind == "file" and isdown == "1"
        entries.append({
            "data_id": data_id,
            "name": name or data_id,
            "kind": kind,
            "parent": el.get("parent") or el.get("data-parent"),
            "file_type": file_type,
            "size": size,
            "uploaded_at": uploaded_at,
            "uploader": uploader,
            "downloadable": downloadable,
            "url": url,
            "folder_enc": folder_enc,
        })
    return entries


def _check_page(resp, label):
    if resp.status_code == 401 or re.search(
            r"用户登录|请登录|登录学习通|<form[^>]+(?:fanyalogin|passport2\.chaoxing\.com)", resp.text, re.I):
        raise SessionExpired()
    if resp.status_code != 200:
        raise ChaoxingError(f"{label}返回 HTTP {resp.status_code}，请重新打开课程并检查访问权限")


def _page_info(soup, text: str) -> tuple[int, int]:
    current = total = 0
    for el in soup.find_all("input"):
        name = str(el.get("name") or el.get("id") or "")
        value = el.get("value")
        if isinstance(value, list):
            value = value[0] if value else ""
        if name == "currentPageNo":
            current = int(_digits(value) or 0)
        elif name in ("totalPages", "totalPage"):
            total = int(_digits(value) or 0)
    if not current or not total:
        match = re.search(r"showPage\(\s*(\d{1,8})\s*,\s*(\d{1,8})\s*[,)]", text)
        if match:
            current = current or int(match.group(1))
            total = total or int(match.group(2))
    return max(current, 1), max(total, current, 1)


def _fetch_dir(client, url: str, referer: str) -> dict:
    resp = client.follow(url, headers={"Referer": referer},
                         allow_url=is_chaoxing_url, max_bytes=_MAX_BYTES)
    _check_page(resp, "资料目录")
    soup = BeautifulSoup(resp.text, "html.parser")
    entries = _parse_rows(soup)
    if not entries:
        body = soup.select_one(".dataBody")
        empty = soup.select_one(".NoResult") or (body is not None and not body.find() and not _cell_text(body))
        if not empty or "正在加载" in soup.get_text() or soup.select_one(".dataBody_td, tr[type][id]"):
            raise ChaoxingError("未能识别资料目录，请重新获取课程资料页")
    for entry in entries:
        if entry["url"]:
            entry["url"] = urljoin(str(resp.url), entry["url"])
            if entry["kind"] == "url" and not entry["url"].startswith(("https://", "http://")):
                entry["url"] = ""
    return {"url": str(resp.url), "entries": entries, "pages": _page_info(soup, resp.text)}


def _course_menu(client, course_id, class_id, cpi):
    resp = course_page(client, course_id, class_id, cpi)
    _check_page(resp, "课程页")
    soup = BeautifulSoup(resp.text, "html.parser")
    parts = urlsplit(str(resp.url))
    # 新版页面只有挂载点。用同一学生、同一课程的导航参数取一次服务端菜单。
    if (parts.scheme == "https" and parts.netloc == "mooc2-ans.chaoxing.com"
            and parts.path == "/mooc2-ans-vue/fanyav3/stu" and soup.select_one("div#fanyav3")):
        args = dict(parse_qsl(parts.query))
        expected = {"courseId": str(course_id), "clazzId": str(class_id), "cpi": str(cpi), "ut": "s"}
        if not all(args.get(k) == v for k, v in expected.items()) or not args.get("enc"):
            raise ChaoxingError("新版课程页的资料入口参数不符，请重新获取课程列表")
        params = {"courseid": course_id, "clazzid": class_id, "cpi": cpi,
                  **{key: args[key] for key in ("enc", "t", "v") if key in args}}
        resp = client.follow("https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/stu", params=params,
                             headers={"Referer": str(resp.url)}, allow_url=is_chaoxing_url, max_bytes=_MAX_BYTES)
        _check_page(resp, "课程菜单")
        soup = BeautifulSoup(resp.text, "html.parser")
    return str(resp.url), soup


def _discover_entry(client, course_id, class_id, cpi) -> tuple[str, str]:
    page_url, soup = _course_menu(client, course_id, class_id, cpi)
    for el in soup.select("[href], [data-url], [data-href], [url], [data]"):
        for key in ("href", "data-url", "data-href", "url", "data"):
            raw = el.get(key, "")
            if "coursedata" not in raw.lower():
                continue
            absolute = urljoin(page_url, raw)
            if is_chaoxing_url(absolute) and _LIST_PATH.search(urlsplit(absolute).path):
                # 学生端菜单常只给路径。仅在同源入口补全导航所需的字段，保留链接已有的签名。
                if urlsplit(absolute).hostname == urlsplit(page_url).hostname:
                    fields = {"courseid": course_id, "clazzid": class_id, "cpi": cpi, "ut": "s"}
                    for name in ("enc", "openc", "t"):
                        node = soup.find("input", id=name)
                        if node and node.get("value"):
                            fields[name] = node["value"]
                    parts = urlsplit(absolute)
                    given = dict(parse_qsl(parts.query))
                    missing = {k: v for k, v in fields.items() if k not in given}
                    if missing:
                        query = "&".join(filter(None, (parts.query, urlencode(missing))))
                        absolute = parts._replace(query=query).geturl()
                return absolute, page_url
    raise ChaoxingError("课程页未找到可信的「资料」标签链接，请确认课程已开放资料页")


def _url_with(url: str, updates: dict) -> str:
    """保留原始主机、路径与未提及的查询参数，只覆盖/删除 updates 里的键。"""
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    for key, value in updates.items():
        if value is None:
            query.pop(key, None)
        else:
            query[key] = str(value)
    return parts._replace(query=urlencode(query)).geturl()


def _open_folder_url(page_url: str, folder: dict) -> str:
    """在受信入口同源路径上保留 openc 等参数，替换 dataId/dataName/enc/parent 并重置页码。"""
    enc = folder.get("folder_enc") or ""
    if not enc:
        raise ChaoxingError("文件夹条目缺少目录签名（enc），无法展开，请重新列出")
    return _url_with(page_url, {
        "dataId": folder["data_id"],
        "dataName": folder["name"],
        "enc": enc,
        "parent": folder["parent"] or dict(parse_qsl(urlsplit(page_url).query)).get("dataId", "0"),
        "pages": 1,
        "currentPageNo": None,
    })


def _encode_cursor(ctx: dict, ids: list[str]) -> str:
    payload = {"v": 1, "course": str(ctx["course_id"]), "class": str(ctx["class_id"]),
               "cpi": str(ctx["cpi"]), "ids": list(ids)}
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(cursor: str, course_id, class_id, cpi) -> list[str]:
    if len(cursor) > 4096:
        raise ChaoxingError("资料页游标过长，请重新从根目录获取")
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        payload = json.loads(base64.b64decode(padded, altchars=b"-_", validate=True))
    except (ValueError, RecursionError):
        raise ChaoxingError("资料页游标无效，请重新从根目录获取") from None
    if not isinstance(payload, dict) or payload.get("v") != 1:
        raise ChaoxingError("资料页游标无效，请重新从根目录获取")
    if (str(payload.get("course")) != str(course_id)
            or str(payload.get("class")) != str(class_id)
            or str(payload.get("cpi")) != str(cpi)):
        raise ChaoxingError("资料页游标与当前课程不符，请重新从根目录获取")
    ids = payload.get("ids")
    if not isinstance(ids, list) or len(ids) > _MAX_DEPTH or not ids:
        raise ChaoxingError("资料页游标无效，请重新从根目录获取")
    if any(not _digits(item) for item in ids):
        raise ChaoxingError("资料页游标无效，请重新从根目录获取")
    return [str(item) for item in ids]


def _validate_data_id(data_id) -> str:
    text = str(data_id or "").strip()
    if not text.isdigit():
        raise ChaoxingError("data_id 无效，必须是资料页条目返回的数字 ID")
    return text


def _iter_pages(client, directory: dict):
    page = directory
    for index in range(1, _MAX_PAGES + 1):
        current, total = page["pages"]
        if current != index or (index > 1 and not page["entries"]):
            raise ChaoxingError("资料页翻页异常，请重新获取目录")
        yield page
        if current >= total or index == _MAX_PAGES:
            return
        url = _url_with(page["url"], {"pages": index + 1, "currentPageNo": index + 1})
        page = _fetch_dir(client, url, page["url"])


def _find_in_directory(client, directory: dict, data_id: str) -> tuple[dict | None, str]:
    """在目录（含后续页）里按 ID 查找条目；返回 (条目, 找到时所在页URL)。"""
    for page in _iter_pages(client, directory):
        for entry in page["entries"]:
            if entry["data_id"] == data_id:
                return entry, page["url"]
    if page["pages"][0] < page["pages"][1]:
        raise ChaoxingError("已达到资料页扫描上限，未找到条目，请在学习通核对")
    return None, directory["url"]


def _load_dir(client, course_id, class_id, cpi, cursor: str = "") -> dict:
    """重新读课程页入口，按游标 ID 链逐层重新取签名并打开目录。"""
    ctx = {"course_id": str(course_id), "class_id": str(class_id), "cpi": str(cpi)}
    ids = _decode_cursor(cursor, course_id, class_id, cpi) if cursor else []
    entry_url, page_referer = _discover_entry(client, course_id, class_id, cpi)
    current = _fetch_dir(client, entry_url, page_referer)
    names: list[str] = []
    for folder_id in ids:
        folder, found_url = _find_in_directory(client, current, folder_id)
        if folder is None or folder["kind"] != "folder":
            raise ChaoxingError("文件夹不存在或游标已过期，请重新从根目录获取")
        current = _fetch_dir(client, _open_folder_url(found_url, folder), found_url)
        names.append(folder["name"])
    current["ctx"] = ctx
    current["names"] = names
    current["ids"] = ids
    return current


def _item_of(entry: dict, directory: dict) -> dict:
    item = {
        "data_id": entry["data_id"],
        "name": entry["name"],
        "kind": entry["kind"],
        "file_type": entry["file_type"],
        "size": entry["size"],
        "uploaded_at": entry["uploaded_at"],
        "uploader": entry["uploader"],
        "downloadable": entry["downloadable"],
    }
    if entry["kind"] == "folder":
        if len(directory["ids"]) < _MAX_DEPTH:
            item["cursor"] = _encode_cursor(directory["ctx"], directory["ids"] + [entry["data_id"]])
    elif entry["kind"] == "url":
        item["url"] = entry["url"]
    if not item["downloadable"]:
        if entry["kind"] == "folder":
            item["reason"] = "文件夹需用 cursor 继续展开" if "cursor" in item else "已达到目录深度上限"
        elif entry["kind"] == "book":
            item["reason"] = "图书没有普通下载链接"
        elif entry["kind"] == "url":
            item["reason"] = "外链需自行访问"
        else:
            item["reason"] = "该文件暂无下载链接或无下载权限"
    return item


def list_course_data(client: ChaoxingClient, course_id, class_id, cpi,
                     cursor: str = "", keyword: str = "", max_items: int = 200) -> dict:
    """列出课程「资料」页当前目录的条目。cursor 为空表示根目录。"""
    try:
        limit = int(max_items)
    except (TypeError, ValueError):
        limit = 200
    limit = max(1, min(limit, 200))
    directory = _load_dir(client, course_id, class_id, cpi, cursor)
    keyword_filter = keyword.strip().lower() if keyword else ""
    items: list[dict] = []
    truncated = False
    message = ""
    has_entries = False
    for page in _iter_pages(client, directory):
        has_entries |= bool(page["entries"])
        stop = False
        for entry in page["entries"]:
            if keyword_filter and keyword_filter not in entry["name"].lower():
                continue
            if len(items) >= limit:
                truncated = True
                stop = True
                break
            items.append(_item_of(entry, directory))
        if stop:
            break
    if not truncated and page["pages"][0] < page["pages"][1]:
        truncated = True
        message = f"已达到 {_MAX_PAGES} 页扫描上限，后续资料请在学习通查看"
    if truncated and not message:
        message = f"资料条目较多，已列出前 {len(items)} 条，可用 keyword 缩小范围"
    if not truncated and not items:
        if has_entries:
            message = "当前目录没有匹配项。keyword 只筛选当前目录，清空关键词后可用文件夹的 cursor 逐层查找。"
        elif cursor:
            message = "当前文件夹为空，可用 parent_cursor 返回上一级。"
        else:
            message = "课程「资料」页当前为空。章节任务点附件请用 get_materials（命令行 materials）另查。"
    path = [_DATA_PAGE] + directory["names"]
    parent_cursor = ""
    if len(directory["ids"]) > 1:
        parent_cursor = _encode_cursor(directory["ctx"], directory["ids"][:-1])
    return {"path": path, "parent_cursor": parent_cursor, "items": items,
            "truncated": truncated, "message": message}


def resolve_download(client: ChaoxingClient, course_id, class_id, cpi,
                     data_id, cursor: str = "") -> tuple[dict, str, str]:
    """复查对应目录里的原始公开条目，返回 (条目, 受信下载绝对 URL, 当前资料页 referer)。

    拒绝图书、外链、文件夹和不可下载项；不接受任意 URL 输入。
    """
    data_id = _validate_data_id(data_id)
    directory = _load_dir(client, course_id, class_id, cpi, cursor)
    entry, found_url = _find_in_directory(client, directory, data_id)
    if entry is None:
        raise ChaoxingError("当前目录未找到该资料条目。请核对文件所在目录的 cursor，或重新列出目录确认文件是否已移动或删除")
    if entry["kind"] == "book":
        raise ChaoxingError("图书条目没有普通下载链接，不能下载")
    if entry["kind"] == "url":
        raise ChaoxingError("外链条目不能用登录会话抓取，请自行访问链接")
    if entry["kind"] == "folder":
        raise ChaoxingError("文件夹条目不能直接下载，请用 cursor 展开")
    if not entry["downloadable"]:
        raise ChaoxingError("该文件暂无下载链接或无下载权限")
    url = entry["url"]
    if url:
        parts = urlsplit(url)
        expected = {"dataid": data_id, "courseid": str(course_id), "classid": str(class_id),
                    "clazzid": str(class_id), "cpi": str(cpi)}
        params = parse_qsl(parts.query, keep_blank_values=True)
        if (not is_chaoxing_url(url) or not parts.path.endswith("/coursedata/downloadData")
                or not any(k.lower() == "dataid" for k, v in params)
                or any(expected.get(k.lower(), v) != v for k, v in params)):
            raise ChaoxingError("资料下载地址不受信任或条目编号不匹配，请重新读取目录")
    else:
        url = f"{MOOC1}/coursedata/downloadData?" + urlencode({
            "courseId": course_id, "classId": class_id, "cpi": cpi, "dataId": data_id, "ut": "s"})
    return entry, url, found_url
