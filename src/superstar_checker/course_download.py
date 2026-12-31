"""课程「资料」页文件下载：流式有界写入、逐跳域名校验、失败无残留。"""

import os
import re
import tempfile
import unicodedata
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx

from . import course_data
from .client import DEFAULT_HEADERS, ChaoxingError, ChaoxingClient, SessionExpired
from .session_store import STORE_DIR
from .work import is_chaoxing_url

DEFAULT_MAX_MB = 200
CHUNK = 64 * 1024
MAX_REDIRECTS = 8


class CourseDownloadError(ChaoxingError):
    """资料页下载的可读业务错误，message 直接展示给用户。"""


def default_root() -> Path:
    """默认下载根目录：导出目录下的资料子目录，按课程编号分目录。"""
    return STORE_DIR / "exports" / "course-data"


def _clean_id(value, field: str) -> str:
    """路径/URL 依赖的标识：只允许 ASCII 数字，杜绝注入与全角混淆。"""
    text = str(value or "").strip()
    if not re.fullmatch(r"[0-9]+", text):
        raise CourseDownloadError(f"{field} 无效，必须是资料页返回的数字编号")
    return text


def check_url(url: str) -> str:
    """只接受 is_chaoxing_url 认可的地址：HTTPS、无端口/userinfo、裸 chaoxing.com 或子域。"""
    if not is_chaoxing_url(url):
        raise CourseDownloadError("下载地址不属于学习通域名或不受信任，已拒绝以免泄露登录 Cookie")
    return str(url)


# ---- 文件名清理 ----

# Windows 保留名，含上标数字变体（COM¹ 等），与 export_files 的口径一致。
_RESERVED = re.compile(
    r"(?:CON|PRN|AUX|NUL|COM[1-9\u00b9\u00b2\u00b3]|LPT[1-9\u00b9\u00b2\u00b3])(?:\..*)?",
    re.I)


def safe_name(raw: str, fallback: str) -> str:
    """清理远程文件名：去路径分隔符与控制字符，规避保留名，空则回退。"""
    name = unicodedata.normalize("NFC", str(raw or "").strip())
    name = re.sub(r'[<>:"/\\|?*]', "_", name)
    name = re.sub(r"[\x00-\x1f\x7f]", "_", name)
    name = name.strip(" .")
    if len(name.encode("utf-8")) > 180:
        stem, dot, ext = name.rpartition(".")
        if dot and ext and len(ext) <= 12:
            keep = 180 - len(ext.encode("utf-8")) - 1
            stem = stem.encode("utf-8")[:max(keep, 1)].decode("utf-8", "ignore")
            name = f"{stem}.{ext}"
        else:
            name = name.encode("utf-8")[:180].decode("utf-8", "ignore")
        name = name.strip(" .")
    if not name:
        name = str(fallback or "download")
    elif _RESERVED.fullmatch(name):
        name = "_" + name
    return name


def unique_path(directory: Path, name: str) -> Path:
    """目标已存在时在扩展名前追加序号，绝不覆盖既有文件。"""
    candidate = directory / name
    if not candidate.exists():
        return candidate
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    index = 1
    while True:
        suffix = f".{ext}" if ext else ""
        candidate = directory / f"{stem}({index}){suffix}"
        if not candidate.exists():
            return candidate
        index += 1


# ---- 异常响应体检测 ----

_LOGIN_MARKERS = (
    "passport2.chaoxing.com", "/fanyalogin", 'name="fid"', "doublefactorlogin",
    "统一身份认证", "二维码登录", "账号密码登录",
)
_HTML_PREFIX = re.compile(r"<\s*(?:!doctype\s+html|html\b|head\b|body\b)", re.I)


def _looks_like_html(head: str) -> bool:
    stripped = head.lstrip()
    return bool(_HTML_PREFIX.match(stripped)) or "<html" in stripped.lower()


def _is_login_page(head: str) -> bool:
    lowered = head.lower()
    return any(marker in lowered for marker in _LOGIN_MARKERS)


# ---- 流式下载 ----

def _is_file_cdn(url: str) -> bool:
    """只接受学习通下载接口跳转到的文件分发路径，不能作为会话请求的起点。"""
    parts = urlsplit(url)
    return (parts.scheme == "https" and parts.netloc.lower() in ("d0.cldisk.com", "d0.cldisk.com:443")
            and re.fullmatch(r"/download/[0-9a-fA-F]{32}", parts.path) is not None)


def _redirect_target(resp) -> str:
    """跟随一次 3xx：校验目标域名，登录页跳转视为会话失效。"""
    location = resp.headers.get("location", "")
    if not location:
        raise CourseDownloadError("下载接口返回了空的重定向")
    nxt = urljoin(str(resp.url), location)
    if urlsplit(nxt).hostname == "passport2.chaoxing.com":
        raise SessionExpired()
    return nxt if _is_file_cdn(nxt) else check_url(nxt)


def _save_body(resp, handle, max_bytes: int) -> int:
    content_type = resp.headers.get("content-type", "").partition(";")[0].strip().lower()
    if content_type in ("text/html", "application/xhtml+xml"):
        raise CourseDownloadError("下载接口返回了网页，请检查登录状态和下载权限")
    if content_type == "application/json" or content_type.endswith("+json"):
        raise CourseDownloadError("下载接口返回了异常信息，请检查下载权限")
    declared = resp.headers.get("content-length")
    if declared is not None and not re.fullmatch(r"[0-9]{1,20}", declared):
        raise CourseDownloadError("服务器报告的文件长度无效")
    limit_error = f"文件超过大小上限（{max_bytes // (1024 * 1024)} MiB），已中止"
    if declared and int(declared) > max_bytes:
        raise CourseDownloadError(limit_error)
    total = 0
    for chunk in resp.iter_bytes(chunk_size=CHUNK):
        if not total:
            head = chunk[:4096].decode("utf-8-sig", "ignore")
            if _looks_like_html(head) or _is_login_page(head):
                raise CourseDownloadError("下载接口返回了网页，请检查登录状态和下载权限")
        total += len(chunk)
        if total > max_bytes:
            raise CourseDownloadError(limit_error)
        handle.write(chunk)
    if not total:
        raise CourseDownloadError("服务器返回了空内容，未保存文件")
    if declared and not resp.headers.get("content-encoding") and total != int(declared):
        raise CourseDownloadError("下载文件长度与服务器声明不符，文件不完整，请重试")
    return total


def _stream_to_temp(client: ChaoxingClient, url: str, referer: str, max_bytes: int, handle, uid: str) -> int:
    headers = {"Referer": referer, "Accept-Encoding": "identity"}
    for _ in range(MAX_REDIRECTS + 1):
        try:
            isolated = _is_file_cdn(url)
            if isolated:
                # 分发站需要来源站点；独立请求不带登录 Cookie、目录游标或完整 Referer。
                if client.uid != uid:
                    raise CourseDownloadError("账号已切换，请重新读取课程资料")
                public_headers = {**DEFAULT_HEADERS, "Accept-Encoding": "identity",
                                  "Referer": urljoin(referer, "/")}
                stream = httpx.stream("GET", url, headers=public_headers, timeout=30.0, follow_redirects=False)
            else:
                stream = client.stream_get(url, headers=headers, expected_uid=uid)
            with stream as resp:
                if resp.status_code in (301, 302, 303, 307, 308):
                    if isolated:
                        raise CourseDownloadError("文件分发站返回额外重定向，已停止下载")
                    url = _redirect_target(resp)
                    headers.pop("Referer", None)
                    continue
                if resp.status_code == 401:
                    raise SessionExpired()
                if resp.status_code == 403:
                    raise CourseDownloadError("下载被拒绝（HTTP 403），请检查下载权限或在网页完成验证")
                if resp.status_code != 200:
                    raise CourseDownloadError(f"下载失败：服务器返回 HTTP {resp.status_code}")
                return _save_body(resp, handle, max_bytes)
        except (httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
            raise CourseDownloadError("下载失败：文件地址无效或网络中断，请重新获取资料") from exc
    raise CourseDownloadError("下载重定向次数过多，已中止")


def _reject_reason(entry: dict) -> str:
    """条目不可下载时的中文原因。"""
    kind = str(entry.get("kind") or "")
    if kind == "book":
        return "这是超星图书，只能在线阅读，没有普通下载链接"
    if kind == "url":
        return "这是外部链接，需要自行在浏览器中访问，不通过登录会话抓取"
    if kind == "folder":
        return "这是文件夹，请先用资料页列表展开后下载其中的文件"
    return "该条目不支持下载"


def download_course_data(client: ChaoxingClient, course_id, class_id, cpi,
                         data_id, cursor='', filename='', output_dir='',
                         max_mb=DEFAULT_MAX_MB) -> dict:
    """下载课程资料页中的一个文件，返回保存结果。

    目录定位与权限校验交给 course_data.resolve_download；这里只负责
    安全落盘：流式有界写入、逐跳域名校验、失败清理、防覆盖命名。
    """
    course_id = _clean_id(course_id, "course_id")
    class_id = _clean_id(class_id, "class_id")
    cpi = _clean_id(cpi, "cpi")
    data_id = _clean_id(data_id, "data_id")
    if not re.fullmatch(r"[A-Za-z0-9_-]{0,4096}", cursor):
        raise CourseDownloadError("cursor 无效，请原样回传资料页列表返回的游标")
    if isinstance(max_mb, bool) or not isinstance(max_mb, int):
        raise CourseDownloadError("大小上限无效，必须是正整数（MB）")
    if max_mb <= 0:
        raise CourseDownloadError("大小上限必须大于 0 MB")
    max_bytes = max_mb * 1024 * 1024

    uid = client.uid

    entry, download_url, referer = course_data.resolve_download(
        client, course_id, class_id, cpi, data_id, cursor)
    if not isinstance(entry, dict) or not entry:
        raise CourseDownloadError("资料条目信息不完整，无法下载")
    if not entry.get("downloadable"):
        raise CourseDownloadError(_reject_reason(entry))
    download_url = check_url(str(download_url or "").strip())

    raw_name = str(filename or entry.get("name") or "").strip()
    name = safe_name(raw_name, f"data-{data_id}")

    temp_path = None
    try:
        directory = (Path(output_dir).expanduser() if output_dir else default_root() / course_id).resolve()
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(prefix=".download-", dir=directory, delete=False) as handle:
            temp_path = Path(handle.name)
            total = _stream_to_temp(client, download_url, referer, max_bytes, handle, uid)
        target = unique_path(directory, name)
        # 同目录硬链接原子发布，不用会覆盖并发写入的 replace。
        try:
            os.link(temp_path, target)
        except FileExistsError as exc:
            raise CourseDownloadError("目标文件已存在，请重试或更换文件名") from exc
    except (OSError, ValueError, RuntimeError) as exc:
        raise CourseDownloadError("保存文件失败，请检查目录、写入权限、磁盘空间与硬链接支持") from exc
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)

    return {
        "path": str(target),
        "bytes": total,
        "name": entry["name"],
        "course_id": course_id,
        "data_id": data_id,
    }
