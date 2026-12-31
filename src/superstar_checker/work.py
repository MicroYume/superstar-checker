"""作业模块：列表、抓题、提交、批阅成绩。

提交采用 new_xxt 验证过的做法：先 GET 作答页收集 <form> 全量隐藏字段
（standardEnc / enc_work / token 等），再把答案回填 POST 到 form action。
"""

import re
from html import escape
from threading import Lock
from urllib.parse import parse_qs, unquote, urlencode, urljoin, urlsplit

from bs4 import BeautifulSoup

from .client import CaptchaRequired, ChaoxingClient, ChaoxingError, SessionExpired
from .decode import parse_courses, parse_work_list, parse_work_page, parse_work_score, work_form
from .draft_check import draft_fingerprint, verify_draft

MOOC1 = "https://mooc1.chaoxing.com"
_PAGE_LIMIT = 6 * 1024 * 1024
_READ_ONLY_HINT = "当前是只读页面，可以查看或导出题目，无法暂存答案。"


def _access_info(parsed):
    return {"read_only": False} if parsed["action"] else {"read_only": True, "message": _READ_ONLY_HINT}

# MCP server 进程内缓存：work_id -> 作答页状态
_WORK_CACHE: dict[str, dict] = {}
_SAVE_LOCK = Lock()
# work_id -> 详情页 URL（来自列表）
_LIST_CACHE: dict[str, str] = {}
_NOTICE_CLASSES: dict[str, set[tuple[str, str]]] = {}
_LIST_ROWS: dict[tuple[str, str, str, str], dict] = {}
_WORK_TITLES: dict[str, str] = {}  # 按详情链接区分同编号的班级作业。
# (course_id, class_id) -> 已扫描的章节测验列表（增量缓存）
_QUIZ_CACHE: dict[tuple, list[dict]] = {}
_QUIZ_SCANNED: dict[tuple, set] = {}


def clear_caches() -> None:
    """清除与当前登录账号绑定的作业、通知和测验缓存。"""
    _WORK_CACHE.clear()
    _LIST_CACHE.clear()
    _NOTICE_CLASSES.clear()
    _LIST_ROWS.clear()
    _WORK_TITLES.clear()
    _QUIZ_CACHE.clear()
    _QUIZ_SCANNED.clear()
    from .todos import clear_scans
    from .question_view import clear_pages
    clear_scans()
    clear_pages()


def read_course_response(client) -> dict:
    """读取 backclazzdata 课程响应。学生（roletype 3）和教师（roletype 1）共用。"""
    resp = client.follow("https://mooc1-api.chaoxing.com/mycourse/backclazzdata",
                         params={"view": "json", "rss": "1"},
                         allow_url=is_chaoxing_url, max_bytes=_PAGE_LIMIT)
    try:
        body = resp.json()
    except ValueError:
        raise ChaoxingError("课程列表接口未返回 JSON，请重新登录或检查网络")
    if not isinstance(body, dict) or body.get("result") != 1:
        raise ChaoxingError("课程列表接口未返回成功状态")
    return body


def list_courses(client):
    return parse_courses(read_course_response(client))


def course_page(client: ChaoxingClient, course_id, clazz_id, cpi):
    """作业栏和考试栏共用的学生课程页。"""
    return client.follow(f"{MOOC1}/visit/stucoursemiddle", params={
        "courseid": course_id, "clazzid": clazz_id, "cpi": cpi,
        "ismooc2": "1", "v": "2",
    }, headers={"Referer": "https://mooc2-ans.chaoxing.com/mooc2-ans/visit/interaction"},
        allow_url=is_chaoxing_url, max_bytes=_PAGE_LIMIT)


def get_work_enc(client: ChaoxingClient, course_id, clazz_id, cpi) -> str:
    resp = course_page(client, course_id, clazz_id, cpi)
    match = re.search(r'id="workEnc"[^>]*value="([^"]+)"', resp.text) or \
        re.search(r"value=\"([0-9a-f]{32})\"[^>]*id=\"workEnc\"", resp.text)
    if not match:
        # 兜底：302 目标 URL 里的 enc= 签名
        match = re.search(r"enc=([0-9a-f]{32})", str(resp.url))
    if not match:
        raise ChaoxingError("未能从课程页提取 workEnc（页面结构可能变化）")
    return match.group(1)


def list_homeworks(client: ChaoxingClient, course_id, clazz_id, cpi, *, page: int = 1) -> list[dict]:
    enc = get_work_enc(client, course_id, clazz_id, cpi)
    resp = client.follow(f"{MOOC1}/mooc2/work/list", params={
        "courseId": course_id, "classId": clazz_id, "cpi": cpi,
        "ut": "s", "enc": enc, "pageNum": str(page),
    }, headers={"Referer": "https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/stu"},
        allow_url=is_chaoxing_url, max_bytes=_PAGE_LIMIT)
    if resp.status_code != 200:
        raise ChaoxingError(f"作业列表返回 HTTP {resp.status_code}")
    works = parse_work_list(resp.text)
    for w in works:
        if w["work_id"] and w["detail_url"]:
            _LIST_ROWS[str(course_id), str(clazz_id), str(cpi), w["work_id"]] = w.copy()
            _LIST_CACHE[w["work_id"]] = w["detail_url"]
            if w["title"]:
                _WORK_TITLES[urljoin(MOOC1, w["detail_url"])] = w["title"]
    return works


def is_chaoxing_url(url: str) -> bool:
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        return (parsed.scheme == "https" and parsed.port in (None, 443)
                and parsed.username is None and parsed.password is None
                and (host == "chaoxing.com" or host.endswith(".chaoxing.com")))
    except ValueError:
        return False


def _allowed_question_url(url: str) -> bool:
    return is_chaoxing_url(url) and not re.search(
        r"/[^/]*(?:exam|testpaper)[^/]*", unquote(urlsplit(url).path), re.I)


def _read_questions(response, *, with_content: bool = False) -> dict:
    if response.status_code != 200:
        raise ChaoxingError(f"题目页无法读取（HTTP {response.status_code}）")
    parsed = parse_work_page(response.text, str(response.url), with_content=with_content)
    if not parsed["questions"]:
        raise ChaoxingError("未能从网页提取题目。请检查是否为作业或章节测验的作答页")
    return parsed


def _work_id_from_url(url: str) -> str:
    query = {key.lower(): values[0] for key, values in parse_qs(urlsplit(url).query).items()}
    return query.get("workid", "")


def _assignment_name(parsed, page_url, final_url, work_id):
    if parsed["assignment_title"]:
        return parsed["assignment_title"]
    for url in (page_url, final_url):
        if title := _WORK_TITLES.get(url):
            return title
    # 通知跳转后链接可能已经不同。同一作业号只在已知标题唯一时复用。
    titles = {name for url, name in _WORK_TITLES.items()
              if work_id and (_work_id_from_url(url) == work_id or url == _LIST_CACHE.get(work_id))}
    if len(titles) == 1:
        return titles.pop()
    return _page_name(parsed)


def _page_name(parsed):
    name = parsed["name"]
    return "" if name in {"学习通", "超星学习通", "作业详情", "作业列表", "章节测验", "作业"} else name


def fetch_homework(client: ChaoxingClient, work_id: str,
                   detail_url: str = "", *, with_content: bool = False,
                   course_id="", class_id="", cpi="") -> dict:
    """按班级解析作业入口，在校对最终页后缓存完整作答表单。"""
    from .work_links import check_identity, resolve
    page_url, identity = resolve(client, work_id, detail_url, course_id=course_id, class_id=class_id, cpi=cpi)
    resp = client.follow(page_url, headers={"Referer": f"{MOOC1}/mooc2/work/list"},
                         allow_url=_allowed_question_url, max_bytes=_PAGE_LIMIT)
    parsed = _read_questions(resp, with_content=with_content)
    actual_id, course, clazz = check_identity(identity, str(resp.url), hidden=parsed["hidden"])
    _remember_page(actual_id, parsed, resp, source_url=page_url, course_key=(course, clazz))
    result = {"work_id": actual_id, **_access_info(parsed), "questions": parsed["questions"]}
    if with_content:
        result["name"] = _assignment_name(parsed, page_url, str(resp.url), actual_id)
    return result


def same_draft(state: dict, hidden: dict, page_url: str) -> bool:
    # 回看时只关联同一张作答表。若平台改换链接或作答记录，宁可显示无历史。
    return state.get("page_url") == page_url and all(
        state["hidden"].get(key) == hidden.get(key)
        for key in ("workAnswerId", "answerId", "workId", "jobid", "userId", "courseId", "classId", "cpi"))


def _remember_page(key, parsed, response, **extra):
    previous = _WORK_CACHE.get(key, {})
    page_url = str(response.url)
    if not parsed["action"]:
        _revoke_draft(page_url, extra.get("source_url"), parsed["hidden"])
    if not key:
        return
    history = previous.get("history", {}) if same_draft(previous, parsed["hidden"], page_url) else {}
    _WORK_CACHE[key] = {
        "action": parsed["action"],
        "hidden": parsed["hidden"],
        "questions": parsed["questions"],
        "answer_fields": parsed["answer_fields"],
        "answer_media": parsed.get("answer_media", {}),
        "draft_fingerprint": parsed.get("draft_fingerprint"),
        "page_url": page_url,
        "title": parsed.get("assignment_title", ""),
        "history": history,
        **extra,
    }


def _revoke_draft(page_url, source_url, hidden):
    urls = {page_url, source_url} - {None, ""}
    record = hidden.get("workAnswerId") or hidden.get("answerId")
    for state in list(_WORK_CACHE.values()):
        old = state["hidden"]
        if (state.get("page_url") in urls or state.get("source_url") in urls
                or (record and record == (old.get("workAnswerId") or old.get("answerId")))):
            state["action"] = ""


def diagnose_homework(client_factory, work_id: str, question_number: int = 1, detail_url: str = ""):
    from .issue_report import question_report
    # ensure_login 可能切换账号并清理缓存，务必在读取缓存之前调用。
    try:
        client = client_factory()
        client.ensure_login()
        state = _WORK_CACHE.get(work_id, {})
        from .work_links import resolve
        url = state.get("page_url")
        if detail_url or (not url and (work_id in _LIST_CACHE or work_id in _NOTICE_CLASSES)):
            url, _ = resolve(client, work_id, detail_url)
        candidates = [state] if work_id else list(_WORK_CACHE.values())
        return question_report(client, urljoin(MOOC1, url) if url else "", question_number, candidates)
    except SessionExpired:
        return {"error": "请先登录学习通，再重新生成报告。"}
    except Exception:
        # 此入口的返回值会被直接转发。底层异常可能包含带签名的链接或本地路径。
        from . import __version__
        return {"report": f"Superstar Checker {__version__} · 单题问题报告\n工具未能完成单题检查。"}


_TRUE_WORDS = {"true", "对", "正确", "t", "√", "a", "yes", "1", "是"}
_FALSE_WORDS = {"false", "错", "错误", "f", "×", "x", "b", "no", "0", "否"}


def _format_answer(qtype: str, raw) -> str:
    text = str(raw).strip()
    if qtype in ("0", "1"):  # 单选/多选：只保留选项字母
        letters = re.sub(r"[\s,，、;；]+", "", text).upper()
        if not re.fullmatch(r"[A-Z]" if qtype == "0" else r"[A-Z]+", letters):
            raise ChaoxingError("选择题请提供选项字母，例如 A 或 ABD")
        return letters
    if qtype == "3":  # 判断：true/false
        low = text.lower()
        if low in _TRUE_WORDS or low.startswith("t") or low.startswith("对"):
            return "true"
        if low in _FALSE_WORDS or low.startswith("f") or low.startswith("错"):
            return "false"
        raise ChaoxingError(f"判断题答案无法识别：{text!r}（请给 true/false）")
    # 简答/论述/其他：包一层 HTML
    return "<p>" + escape(text, quote=False) + "</p><br/>"


def _format_editor_answer(raw) -> str:
    """Match the HTML content UEditor places in each answer editor field."""
    return "<p>" + escape(str(raw).strip(), quote=False) + "</p>"


def _blank_answers(raw, expected: int, number: int) -> list[str]:
    if isinstance(raw, str):
        parts = [raw] if expected == 1 else raw.split("|")
    elif isinstance(raw, list) and all(isinstance(part, str) for part in raw):
        parts = raw
    else:
        raise ChaoxingError(f"第 {number} 题请提供文本或按空排列的文本列表")
    if expected and len(parts) != expected:
        difference = expected - len(parts)
        hint = f"还差 {difference} 个答案" if difference > 0 else f"多了 {-difference} 个答案"
        raise ChaoxingError(f"第 {number} 题有 {expected} 个空，收到 {len(parts)} 个答案，{hint}")
    if not parts:
        raise ChaoxingError(f"第 {number} 题没有提供答案")
    for index, part in enumerate(parts, 1):
        if not part.strip():
            raise ChaoxingError(f"第 {number} 题第 {index} 空为空，请填写后再暂存")
    return [_format_editor_answer(part) for part in parts]


def save_homework(client: ChaoxingClient, work_id: str,
                  answers: dict[str, str | list[str]], attachments: dict[str, list[str]] | None = None,
                  confirm_upload: bool = False) -> dict:
    """仅暂存作业/测验答案（pyFlag=1）。附件和暂存均不自动重试。"""
    if not _SAVE_LOCK.acquire(blocking=False):
        raise ChaoxingError("已有暂存操作正在进行，请等回读完成再操作。")
    try:
        return _save(client, work_id, answers, attachments, confirm_upload)
    finally:
        _SAVE_LOCK.release()


def _save(client, work_id, answers, attachments, confirm_upload):
    state = _WORK_CACHE.get(work_id)
    if not state:
        raise ChaoxingError(
            f"内存中没有作业 {work_id} 的作答状态，请先调用 get_homework/get_quiz_questions")
    if not state["action"]:
        raise ChaoxingError(_READ_ONLY_HINT)
    if state.get("refresh_required"):
        raise ChaoxingError("上次附件或暂存结果尚未核实，请先重新读题并核对学习通草稿，勿直接重发。")
    if attachments is not None and (not isinstance(attachments, dict) or not attachments):
        raise ChaoxingError("attachments 请按题目 ID 提供非空文件列表。仅暂存文字时省略附件参数。")
    data = {}
    qtypes = {q["id"]: q["type"] for q in state["questions"]}
    if not qtypes or "" in qtypes or len(qtypes) != len(state["questions"]):
        raise ChaoxingError("题目编号缺失或重复，无法逐题暂存。")
    unknown = [qid for qid in answers if qid not in qtypes]
    if unknown:
        raise ChaoxingError(f"以下题目 id 不在本次作业中: {unknown}")

    missing = [q["id"] for q in state["questions"] if q["id"] not in answers]
    if missing:
        raise ChaoxingError(f"以下题目未提供答案: {missing}")

    sent_counts = {}
    for number, question in enumerate(state["questions"], 1):
        qid, qtype = question["id"], question["type"]
        raw = answers[qid]
        editor_fields = state.get("answer_fields", {}).get(qid, [])
        declared = question.get("declared_blanks", 0)
        if editor_fields or (qtype == "4" and not question.get("rich_answer")) or declared:
            if declared and editor_fields and declared != len(editor_fields):
                raise ChaoxingError(f"第 {number} 题声明了 {declared} 个空，但只识别到 "
                                    f"{len(editor_fields)} 个独立编辑器，请在学习通核对")
            parts = _blank_answers(raw, declared or len(editor_fields), number)
            sent_counts[qid] = len(parts)
            if editor_fields:
                data.update(zip(editor_fields, parts))
            elif qtype == "4":
                data[f"answertype{qid}"] = qtype
                data[f"answer{qid}"] = "".join(parts)
            else:
                raise ChaoxingError(f"第 {number} 题的填空编辑器未识别，请在学习通核对")
            continue
        if not isinstance(raw, str):
            raise ChaoxingError(f"第 {number} 题请提供单个文本答案")
        data[f"answertype{qid}"] = qtype
        if not raw.strip() and qid not in (attachments or {}) and not state.get("answer_media", {}).get(qid):
            raise ChaoxingError(f"题目 {qid} 有空白答案")
        formatted = _format_answer(qtype, raw)
        if question.get("rich_answer"):
            formatted = formatted.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "</p><p>")
        data[f"answer{qid}"] = formatted
        sent_counts[qid] = 1
    data["answerwqbid"] = ",".join(q["id"] for q in state["questions"]) + ","
    data["pyFlag"] = "1"  # 永远仅暂存；自动提交已在服务端禁用

    action = state["action"]
    post_url = action if action.startswith("http") else urljoin(state["page_url"], action)
    if not is_chaoxing_url(post_url):
        raise ChaoxingError("作业表单的保存地址不属于学习通")
    from .answer_formula import FormulaPlan
    formulas = FormulaPlan(state["questions"], answers)
    if confirm_upload and not (attachments or formulas):
        raise ChaoxingError("仅暂存文字时请省略 confirm_upload。")
    if formulas or attachments or state.get("answer_media") or any(q.get("attachment_types") for q in state["questions"]):
        from .answer_upload import save_with_media
        return save_with_media(client, work_id, state, data, sent_counts, attachments or {}, confirm_upload, formulas)
    return _post_draft(client, state, post_url, {**state["hidden"], **data}, sent_counts)


def _post_draft(client, state, post_url, data, sent_counts, *, media=None, uid=None):
    # 诊断只需知道请求中有几个答案及其核对状态。原答案和平台原文不进入记录。
    attempt = {"sent": sent_counts, "receipt": "unknown", "items": {}}
    state.setdefault("history", {})["last_draft"] = attempt
    resp = client.request("POST", post_url, data=data, max_bytes=_PAGE_LIMIT, expected_uid=uid,
                          follow_redirects=False, timeout=30, headers={
        "Content-Type": "application/x-www-form-urlencoded",
        "Referer": state["page_url"],
    })
    body_text = resp.text
    if "验证码" in body_text:
        raise ChaoxingError("保存触发风控验证码，请稍后再试")
    try:
        body = resp.json()
        flag = body.get("status") if isinstance(body, dict) else None
        accepted = flag if isinstance(flag, bool) else None
        result = {} if media else {"response": body}
    except ValueError:
        accepted = None
        result = {"http": resp.status_code}
        if not media:
            result["response_excerpt"] = re.sub(r"\s+", " ", body_text)[:500]
    result.update(status=False, saved_only=True, platform_accepted=accepted)
    if not 200 <= resp.status_code < 300 or accepted is False:
        attempt["receipt"] = "rejected"
        result["verification"] = {"status": "not_attempted", "reason": "平台未接受暂存请求"}
        return result
    attempt["receipt"] = "accepted" if accepted else "unknown"
    page_html, reason = "", ""
    try:
        page = client.follow(state["page_url"], allow_url=_allowed_question_url, expected_uid=uid, timeout=30,
                             headers={"Cache-Control": "no-cache"}, max_bytes=_PAGE_LIMIT)
        if page.status_code == 200:
            soup = BeautifulSoup(page.text, "html.parser")
            current_action, hidden = work_form(soup)
            if not current_action:
                if soup.select_one("div.singleQuesId, div.questionLi"):
                    _revoke_draft(str(page.url), state["page_url"], hidden)
                reason = "回读页面缺少作答表单，无法核对草稿"
            elif same_draft(state, hidden, str(page.url)):
                page_html = soup
            else:
                reason = "回读页面与原作答记录不符，请到学习通核对"
        else:
            reason = f"草稿页返回 HTTP {page.status_code}"
    except ChaoxingError:
        reason = "草稿页无法重新打开，请到学习通核对"
    check = verify_draft(page_html, state["questions"], state.get("answer_fields", {}), data, media)
    if reason:
        check["reason"] = reason
    result["verification"] = check
    for row in check["items"]:
        attempt["items"].setdefault(row["id"], []).append((row.get("blank"), row["status"]))
    result["status"] = check["status"] == "matched"
    if result["status"] and uid is not None:
        state["draft_fingerprint"] = draft_fingerprint(page_html, state["questions"], state["answer_fields"])
    return result


def list_quizzes(client: ChaoxingClient, course_id, clazz_id, cpi,
                 max_chapters: int = 5, rescan: bool = False) -> list[dict]:
    """扫描章节任务点，列出章节测验（work 类附件）。

    结果按课程缓存，增量扫描；标题带"测验/测试/练习"的章节优先。
    单次调用扫描 max_chapters 个章节（默认 5，避免 MCP 客户端 30s 超时），
    可重复调用直到返回数量不再增加（即扫描完毕）。
    """
    # cpi 和 uid 都是上下文的一部分，避免跨学期或切换账号后复用旧结果。
    key = (str(client.uid), str(course_id), str(clazz_id), str(cpi))
    cached = _QUIZ_CACHE.setdefault(key, [])
    scanned_kids = _QUIZ_SCANNED.setdefault(key, set())
    if rescan:
        cached.clear()
        scanned_kids.clear()

    todo_all = [c for c in quiz_chapters(client, course_id, clazz_id, cpi)
                if c["knowledge_id"] not in scanned_kids]
    todo = todo_all[: max(1, min(max_chapters, 200))]
    for ch in todo:
        try:
            found = chapter_quizzes(client, course_id, clazz_id, cpi, ch)
        except (CaptchaRequired, SessionExpired):
            raise
        except ChaoxingError:
            continue
        cached.extend(found)
        scanned_kids.add(ch["knowledge_id"])
    return cached


def quiz_chapters(client, course_id, clazz_id, cpi):
    from .study import fetch_chapters
    chapters = fetch_chapters(client, course_id, clazz_id, cpi)
    keywords = ("测验", "测试", "练习", "作业", "quiz", "test")

    def named_quiz(ch):
        return any(k in ch["title"].lower() for k in keywords)

    # 有些章节作业不计入任务点，尤其是已交、待批阅的作业。
    return sorted((ch for ch in chapters if ch["job_count"] > 0 or named_quiz(ch)),
                  key=lambda ch: not named_quiz(ch))


def _quiz_params(course_id, clazz_id, cpi, knowledge_id, att, defaults):
    jobid = att["jobid"]
    return {
        "api": "1", "workId": jobid.removeprefix("work-"), "jobid": jobid, "originJobId": jobid,
        "needRedirect": "true", "skipHeader": "true", "knowledgeid": knowledge_id,
        "ktoken": defaults.get("ktoken", ""), "cpi": cpi, "ut": "s", "clazzId": clazz_id,
        "type": "", "enc": att.get("enc", ""), "mooc2": "1", "courseid": course_id,
    }


def chapter_quizzes(client, course_id, clazz_id, cpi, chapter):
    from .decode import attachment_kind
    from .study import fetch_card_attachments
    kid = chapter["knowledge_id"]
    atts, defaults = fetch_card_attachments(client, course_id, clazz_id, cpi, kid)
    found = []
    for att in atts:
        jobid = att.get("jobid")
        if not isinstance(jobid, str) or not jobid or not (
                attachment_kind(att) == "work" or jobid.startswith("work-")):
            continue
        prop = att.get("property") or {}
        params = _quiz_params(course_id, clazz_id, cpi, kid, att, defaults)
        found.append({"knowledge_id": kid, "chapter": chapter["title"],
                      "name": prop.get("name") or prop.get("title") or "",
                      "jobid": jobid, "enc": att.get("enc"), "isPassed": att.get("isPassed"),
                      "url": f"{MOOC1}/mooc-ans/api/work?{urlencode(params)}"})
    return found


def fetch_quiz_questions(client: ChaoxingClient, course_id, clazz_id, cpi,
                         knowledge_id: str, jobid: str, *, with_content: bool = False) -> dict:
    """抓取章节测验的题目（只读，不提交）。"""
    from .study import fetch_card_attachments

    atts, defaults = fetch_card_attachments(client, course_id, clazz_id,
                                            cpi, knowledge_id)
    att = next((a for a in atts if a.get("jobid") == jobid), None)
    if att is None:
        raise ChaoxingError(f"章节 {knowledge_id} 下没有任务点 {jobid}")
    params = _quiz_params(course_id, clazz_id, cpi, knowledge_id, att, defaults)
    resp = client.follow(f"{MOOC1}/mooc-ans/api/work", params=params,
        headers={"Referer": f"{MOOC1}/mooc-ans/mycourse/studentstudy"},
        allow_url=_allowed_question_url, max_bytes=_PAGE_LIMIT)
    parsed = _read_questions(resp, with_content=with_content)
    _remember_page(jobid, parsed, resp, kind="quiz")
    return {"knowledge_id": knowledge_id, "jobid": jobid, **_access_info(parsed),
            "name": parsed["assignment_title"] or (att.get("property") or {}).get("name")
                    or (att.get("property") or {}).get("title") or _page_name(parsed),
            "questions": parsed["questions"]}


def get_homework_score(client: ChaoxingClient, course_id, clazz_id, cpi,
                       work_id: str, work_answer_id: str = "", *, for_notebook: bool = False) -> dict:
    """查已批阅/已提交作业的得分与正确答案。

    流程：record-list（校验+次数）→ record-detail（AJAX 接口，含每题对错与正确答案）。
    work_answer_id 缺省时会自动从缓存的作答状态或详情页提取。
    """
    key = (str(course_id), str(clazz_id), str(cpi), str(work_id))
    row = _LIST_ROWS.get(key, {})
    state = _WORK_CACHE.get(work_id) or _WORK_CACHE.get(f"work-{work_id}") or {}
    hidden = state.get("hidden", {})
    same_course = all(not hidden.get(k) or str(hidden[k]) == v
                      for k, v in zip(("courseId", "classId", "cpi"), key))
    if any(value and value != expected for value, expected in zip(state.get("course_key", ()), key)):
        same_course = False
    # 旧的按作业号缓存也存放通知链接。同号作业已知属于别的班时不能回退到该链接。
    other_class = any(k[-1] == key[-1] and k != key for k in _LIST_ROWS)
    if other_class and (not row or state.get("source_url") != urljoin(MOOC1, row["detail_url"])):
        same_course = False
    cached_id = (hidden.get("workAnswerId") or hidden.get("answerId")) if same_course else None
    if not work_answer_id:
        work_answer_id = cached_id or row.get("answer_id")
    if not work_answer_id:
        from .work_links import check_identity, resolve
        if row or key[:2] in _NOTICE_CLASSES.get(key[-1], set()):
            url, identity = resolve(client, work_id, course_id=course_id, class_id=clazz_id, cpi=cpi)
            resp = client.follow(urljoin(MOOC1, url), headers={"Referer": f"{MOOC1}/mooc2/work/list"},
                                 allow_url=_allowed_question_url, max_bytes=_PAGE_LIMIT)
            _, fields = work_form(BeautifulSoup(resp.text, "html.parser"))
            check_identity(identity, str(resp.url), hidden=fields)
            work_answer_id = fields.get("workAnswerId") or fields.get("answerId")
    if not work_answer_id:
        return {"error": "缺少作答编号，请从作业列表获取 answer_id，或先读取这份作业。"}
    work_answer_id = str(work_answer_id)

    resp = client.follow(f"{MOOC1}/mooc-ans/work/record-list", params={
        "courseId": course_id, "classId": clazz_id, "workId": work_id,
        "workAnswerId": work_answer_id, "cpi": cpi,
        "api": "1", "mooc2": "1", "ut": "s",
    }, headers={"Referer": f"{MOOC1}/mooc2/work/list"}, allow_url=_allowed_question_url,
        max_bytes=_PAGE_LIMIT)
    if resp.status_code != 200:
        return {"error": f"批阅记录获取失败（HTTP {resp.status_code}）"}
    if "作业记录已被删除" in resp.text:
        return {"error": "作答记录不存在（可能未提交过，或参数不匹配）"}

    detail = client.follow(f"{MOOC1}/mooc-ans/work/record-detail", params={
        "courseId": course_id, "classId": clazz_id, "workId": work_id,
        "workAnswerId": work_answer_id, "times": "0", "cpi": cpi,
        "ut": "s", "isdisplaytable": "0", "firstHeader": "2",
        "isWork": "false", "workSystem": "0", "api": "1",
        "archive": "false", "mooc2": "1",
    }, headers={"Referer": str(resp.url)}, allow_url=_allowed_question_url, max_bytes=_PAGE_LIMIT)
    if detail.status_code != 200:
        return {"error": f"批阅详情获取失败（HTTP {detail.status_code}）"}
    from .work_review import attach_history, matches_detail, record_history
    if not matches_detail(detail.text, str(detail.url), work_answer_id):
        return {"error": "批阅详情的作答编号与本次查询不一致，请重新读取作业列表。"}
    attempts, record_title = record_history(resp.text)
    if for_notebook:
        from .mistakes import export_review
        title = row.get("title") or record_title
        if not title and same_course and (cached_id == work_answer_id or not cached_id):
            title = state.get("title")
        if not title and not other_class:
            titles = {name for link, name in _WORK_TITLES.items() if _work_id_from_url(link) == work_id}
            if len(titles) == 1:
                title = titles.pop()
        return export_review(client, detail.text, str(detail.url), title)
    return attach_history(parse_work_score(detail.text), attempts, work_answer_id, row.get("status"))
