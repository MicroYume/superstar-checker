"""超星页面/JSON 响应解析。

超星大量接口返回 HTML 或"HTML 里内嵌 JS 对象"，这里统一负责解析成结构化数据。
解析规则基于 Samueli924/chaoxing、chaoxing-homework-checker/API.md 等开源实现交叉验证。
"""

import json
import re
from urllib.parse import parse_qs, urljoin, urlparse

from bs4 import BeautifulSoup

from . import secret_font
from .answer_media import editor_tools, split_media
from .draft_check import draft_fingerprint, read_field
from .question_content import image_reference, read_parts, readable_text, source_evidence
from .question_tables import QuestionSoup

# 题型代码（页面 data 属性原始值）：0单选 1多选 2简答(问答) 3判断 4填空 5名词解释
# 6论述 7计算 8其他 9分录 10资料 11连线 14完形填空 15阅读理解
QUESTION_TYPE_NAMES = {
    "0": "单选", "1": "多选", "2": "简答", "3": "判断", "4": "填空",
    "5": "名词解释", "6": "论述", "7": "计算", "8": "其他", "9": "分录",
    "10": "资料", "11": "连线", "14": "完形填空", "15": "阅读理解",
}


# ---- 课程 ----

def parse_courses(clazz_json: dict) -> list[dict]:
    """解析 mycourse/backclazzdata 的 JSON，返回课程列表。"""
    courses = []
    for channel in clazz_json.get("channelList") or []:
        content = channel.get("content") or {}
        course_data = (content.get("course") or {}).get("data") or []
        if not course_data:
            continue  # 群聊频道等无课程条目
        course = course_data[0]
        courses.append({
            "course_id": course.get("id"),
            "name": course.get("name", ""),
            "teacher": course.get("teacherfactor", ""),
            "class_id": content.get("id"),
            "cpi": content.get("cpi"),
            "isretire": content.get("isretire", 0),
            "end_date": content.get("endDate", ""),
            "active": str(content.get("isretire", 0)).strip().lower() in ("0", "false"),
        })
    return courses


# ---- 章节 ----

def parse_chapters(html: str) -> list[dict]:
    """解析 mooc2-ans/mycourse/studentcourse 页面，返回章节树（拍平）。"""
    soup = BeautifulSoup(html, "html.parser")
    items = []
    for unit in soup.select("div.chapter_unit"):
        chapter_title = ""
        chapter_head = unit.find(["h2", "h3", "div"], class_=re.compile("chapter"))
        if chapter_head:
            chapter_title = chapter_head.get_text(" ", strip=True)
        for li in unit.find_all("li"):
            knowledge_id = None
            for div in li.find_all("div", id=re.compile(r"^cur\d+$")):
                knowledge_id = re.match(r"^cur(\d+)$", div.get("id", "")).group(1)
                break
            if not knowledge_id:
                continue
            title_el = li.select_one("a.clicktitle") or li.find("a")
            title = title_el.get_text(" ", strip=True) if title_el else ""
            # 去掉前缀序号中的纯空白
            job_input = li.find("input", class_="knowledgeJobCount")
            job_count = job_input.get("value", "0") if job_input else "0"
            tips = li.select_one("span.bntHoverTips")
            tips_text = tips.get_text(strip=True) if tips else ""
            items.append({
                "knowledge_id": knowledge_id,
                "title": re.sub(r"\s+", " ", title),
                "chapter": re.sub(r"\s+", " ", chapter_title),
                "job_count": int(job_count or 0),
                "finished": "已完成" in tips_text,
            })
    return items


# ---- 章节卡片（任务点） ----

def parse_marg(html: str) -> dict | None:
    """从 knowledge/cards 页面提取内嵌的 mArg JSON 对象。"""
    match = re.search(r"mArg\s*=\s*\{(.*?)\};", html, re.S)
    if not match:
        return None
    # 不要删除整段文本中的空格：字段值（课件名、题目、URL）可能包含空格。
    raw = "{" + match.group(1) + "}"
    try:
        return json.loads(raw)
    except ValueError:
        # 宽松处理：去掉尾逗号再试
        raw = re.sub(r",\}", "}", re.sub(r",\]", "]", raw))
        try:
            return json.loads(raw)
        except ValueError:
            return None


def attachment_kind(att: dict) -> str:
    """把 attachment 映射为 video/audio/document/work/read/other。"""
    if att.get("card_type") == "workid" or att.get("type") == "workid" or att.get("workid"):
        return "work"
    prop = att.get("property") or {}
    if att.get("type") in ("video",) or (isinstance(prop, dict) and prop.get("type") == "video"):
        return "video"
    if att.get("type") in ("audio",) or (isinstance(prop, dict) and prop.get("type") == "audio"):
        return "audio"
    if att.get("type") in ("document", "doc") or "document" in str(att.get("card_type", "")):
        return "document"
    if att.get("type") == "read" or att.get("card_type") == "read":
        return "read"
    # 兜底：有 objectId 且带 job 的当视频/音频处理（dtype 由 ananas status 判断）
    if att.get("objectId") and att.get("job"):
        return "media"
    return "other"


def otherinfo_node_id(att: dict) -> str:
    """从 otherInfo 中提取 knowledgeid（nodeId_xxx-cpi_yyy）。"""
    info = att.get("otherInfo") or att.get("otherinfo") or ""
    match = re.search(r"nodeId_(\d+)", str(info))
    return match.group(1) if match else ""


def trim_otherinfo(att: dict) -> str:
    """上报时 otherInfo 截断到第一个 & 之前。"""
    info = str(att.get("otherInfo") or att.get("otherinfo") or "")
    return info.split("&", 1)[0]


# ---- 作业 ----

# 学生端表示"还没有有效提交"的状态文案（"待批阅"属于已提交，不在其中）
_UNDONE_STATUSES = ("未交", "未做", "未完成", "缺交", "待重做", "未开始")


def parse_work_list(html: str) -> list[dict]:
    """解析 mooc2/work/list 页面，返回作业列表。

    兼容两种条目结构：
    - 旧版/API.md：li 带 data 属性（详情页 URL，含 workId/answerId）
    - 新版：.bottomList ul li，详情 URL 在 a[href] 或 onclick 里
    """
    soup = BeautifulSoup(html, "html.parser")
    works, seen = [], set()

    def add_from_url(url: str, scope) -> None:
        query = parse_qs(urlparse(url).query)
        work_id = (query.get("workId") or [""])[0]
        if not work_id or work_id in seen:
            return
        seen.add(work_id)
        title_el = scope.select_one(".overHidden2") or scope.select_one(".titTxt a")
        status_el = scope.select_one(".status") or scope.select_one("p.status")
        time_el = scope.select_one(".time") or scope.select_one(".pt5")
        status_text = status_el.get_text(strip=True) if status_el else ""
        works.append({
            "work_id": work_id,
            "answer_id": (query.get("workAnswerId") or query.get("answerId") or [""])[0],
            "detail_url": url,
            "title": title_el.get_text(" ", strip=True) if title_el else "",
            "status": status_text,
            "deadline": time_el.get_text(" ", strip=True) if time_el else "",
            # .tag 图标只区分是否过期，判断已交只能靠状态文案
            "done": bool(status_text)
                    and not any(s in status_text for s in _UNDONE_STATUSES),
            "is_reviewed": "已批阅" in status_text or "已批改" in status_text,
            "status_source": "work-list",
        })

    # 结构一：li[data]（旧版）
    for li in soup.find_all("li", attrs={"data": re.compile(r"workId")}):
        add_from_url(li.get("data", ""), li)
    # 结构二：任意 li，其内链接/onclick 带 workId（新版 .bottomList 等）
    if not works:
        for li in soup.find_all("li"):
            url = ""
            a = li.find("a", href=re.compile(r"workId="))
            if a:
                url = a.get("href", "")
            else:
                onclick = li.find(attrs={"onclick": re.compile(r"workId")})
                if onclick:
                    m = re.search(r"['\"]([^'\"]*workId[^'\"]*)['\"]",
                                  onclick.get("onclick", ""))
                    if m and m.group(1).startswith("/"):
                        url = m.group(1)
            if url:
                add_from_url(url if url.startswith("http") else urljoin("https://mooc1.chaoxing.com", url), li)
    return works


def page_text_cleaner(html):
    dst_fontmap = None
    if secret_font.is_encrypted_page(html):
        embedded = secret_font.extract_embedded_font(html)
        if embedded:
            try:
                dst_fontmap = secret_font._font_to_map(embedded)
            except Exception:
                dst_fontmap = None

    def _clean(text: str) -> str:
        text = re.sub(r"\s+", " ", text).strip()
        if dst_fontmap:
            text = secret_font.decrypt(dst_fontmap, text)
        return text

    return _clean


def _enabled_answer(node):
    return not (node.has_attr("readonly") or node.has_attr("disabled")
                or node.find_parent("fieldset", disabled=True) or node.get("contenteditable") == "false")


def work_form(soup):
    """仅返回作答表单；空 action 使用旧版作答页的暂存地址。"""
    blocks = soup.select("div.singleQuesId, div.questionLi")
    candidates = []
    for form in soup.find_all("form"):
        owned = form.select("div.singleQuesId, div.questionLi")
        if blocks and (not owned or all(b.select_one(".mark_name .qtContent") for b in owned)):
            continue
        known = re.fullmatch(r"addStudentWorkNew(?:Web)?", urlparse(form.get("action") or "").path.rsplit("/", 1)[-1])
        inputs = []
        for block in owned:
            qid = block.get("data") or ""
            for node in block.select('textarea, input:not([type="hidden"]), [contenteditable]'):
                if (node.get("id", "").startswith("answerEditor") or node.get("name") == "answer" + qid
                        or node.get("type") in ("radio", "checkbox") or node.has_attr("contenteditable")):
                    inputs.append(node)
        if inputs and not any(_enabled_answer(c) for c in inputs):
            continue
        markers = form.select('input#answerwqbid, input[name="answerwqbid"], input[name^="answertype"]')
        if not inputs and markers and not any(_enabled_answer(c) for c in markers):
            continue
        # 待批阅页可能只剩 answertype；旧版单选仍会有整卷或逐题的隐藏答案字段。
        if not inputs and markers and not form.select_one('input#answerwqbid, input[name="answerwqbid"]'):
            if not any(block.get("data") and block.find("input", attrs={"name": "answer" + block["data"]})
                       for block in owned):
                continue
        if known or (owned and (inputs or markers)):
            candidates.append((bool(known), form))
    if not candidates:
        # 批阅页查询成绩仍需要作答记录号，不保留纠错等无关表单字段。
        hidden = {}
        for key in ("workAnswerId", "answerId"):
            values = {n["value"] for n in soup.select(f'input[name="{key}"], input[id="{key}"]') if n.get("value")}
            if len(values) == 1:
                hidden[key] = values.pop()
        return "", hidden
    _, form = max(candidates, key=lambda item: item[0])
    action = (form.get("action") or "").strip() or "/work/addStudentWorkNewWeb"
    hidden = {}
    for inp in form.find_all("input", attrs={"type": "hidden"}):
        name = inp.get("name") or inp.get("id")
        if name:
            hidden[name] = inp.get("value", "")

    return action, hidden


def _inspect_answer(block, question, fields, action, tools, media):
    """单个富文本编辑器与逐空/合并填空分开处理，保留已有附件的对象信息。"""
    qid = question["id"]
    name = "answer" + qid
    form = block.find_parent("form")
    if not qid or not form or question["type"] in ("0", "1", "3"):
        return
    editors = block.find_all("textarea", id=name)
    single = (len(editors) == 1 and editors[0].get("name") == name and _enabled_answer(editors[0])
              and not fields and not question["blank_count"] and (form.get("action") or "").strip() == action
              and question["type"] in ("2", "4", "5", "6", "7", "8"))
    # 新版 4 为简答；旧版合并填空同样可能标为 4，以实际编辑器为准。
    init = re.compile(r'''\bUE\.getEditor\(\s*["']''' + re.escape(name) + r'''["']''')
    if single and any(init.search(str(s.string)) for s in block.find_all("script") if not s.find_parent("textarea")):
        question["rich_answer"] = True
        if question["type"] == "4":
            question["type_name"] = "简答"
        files = [t for t in tools if t in ("image", "file")]
        if files:
            question["attachment_types"] = files
        if "latex" in tools:
            question["answer_formats"] = ["text", "latex"]
    for field in fields or [name]:
        value = read_field(block, field)
        if value is None and not (single or block.find(["textarea", "input"], attrs={"name": field})):
            continue
        fragment, items = split_media(value, keep_formulas=bool(question.get("answer_formats")))
        if fragment and (count := len(fragment.find_all("img"))):
            question["formula_count"] = count
        if items == ():
            continue
        if items and single and question.get("rich_answer"):
            media[qid] = items
            question["attachment_count"] = len(items)
        else:
            media[qid] = None
            question.pop("answer_formats", None)
            question["attachment_warning"] = "答案含无法保留的媒体或编辑器不明确，请在学习通处理。"
        question.pop("attachment_types", None)


def parse_work_page(html: str, base_url: str = "", *, with_content: bool = False,
                    keep_missing_images: bool = False) -> dict:
    """解析作答页，同时保留题目图片和多空编辑器字段映射。"""
    soup = QuestionSoup(html, "html.parser")
    _clean = page_text_cleaner(html)
    action, hidden = work_form(soup)
    tools = editor_tools(soup, action, hidden)
    answer_media = {}
    questions = []
    answer_fields = {}
    for block in soup.select("div.singleQuesId") or soup.select("div.questionLi"):
        outer_data = block.get("data", "")  # 题目 id
        timu = block.select_one("div.TiMu") or block.select_one("div.Cy_TItle")
        qtype = ""
        if timu and timu.get("data"):
            qtype = str(timu.get("data")).split(",")[0].strip()
        review_title = block.select_one(".mark_name .qtContent")
        title_el = block.select_one(".Zy_TItle, .mark_name .qtContent") or timu
        title = _clean(title_el.get_text(" ", strip=True) if title_el
                       else block.get_text(" ", strip=True))
        answer_input = block.find("input", id=re.compile(r"^answertype"))
        if answer_input and not qtype:
            qtype = answer_input.get("value", "")
        type_label = ""
        if review_title is not None:
            # 只读页的标签可能形如「（综合应用题，10分）」。保留原名，诊断报告不带出题干。
            for badge in block.select(".mark_name .colorShallow, .mark_name .questionType"):
                if review_title in badge.parents:
                    continue
                text = _clean(badge.get_text(" ", strip=True)).strip("()（）【】[] ")
                label = re.split(r"[，,、（(\s]", text, maxsplit=1)[0]
                if re.fullmatch(r"[\u3400-\u9fff]{1,20}题", label) or label in QUESTION_TYPE_NAMES.values():
                    type_label = label
                    break
            if not qtype and type_label:
                qtype = next((code for code, name in QUESTION_TYPE_NAMES.items()
                              if name == type_label.removesuffix("题")), "")
        options = []
        option_selector = "ul.Zy_ulTop > li, .mark_letter > li"
        if qtype in ("0", "1", "3") and not block.select_one(option_selector):
            option_selector = "ul:not(.Zy_ulTk) > li"
        option_nodes = block.select(f"{option_selector}, .answerBg")
        if option_selector.startswith("ul:not") and title_el is not timu and title_el is not None:
            option_nodes = [node for node in option_nodes if title_el not in node.parents]
        # 一些页面把 answerBg 放在 li 内，另一些直接用它表示独立选项。
        if option_nodes:
            nodes = {id(node) for node in option_nodes}
            option_nodes = [node for node in option_nodes
                            if (node.name == "li" or not node.select_one(option_selector))
                            and not any(id(p) in nodes and p.name == "li" for p in node.parents)]
        for li in option_nodes:
            text = li.get("aria-label") or li.get_text(" ", strip=True)
            text = _clean(text)
            if li.find("table"):
                text = readable_text(read_parts(li, base_url, _clean)) or text
            # 页面 UI 拼在选项后面的冗余字样
            text = re.sub(r"(选择|正确答案)$", "", text).strip()
            if text:
                options.append(text)
        if (title_el or block).find("table"):
            title = readable_text(read_parts(title_el or block, base_url, _clean, rich_math=True,
                                             excluded=option_nodes))
        editor_pattern = re.compile(
            rf"^answerEditor{re.escape(outer_data)}(\d+)$")
        editors = []
        for editor in block.find_all(attrs={"id": editor_pattern}):
            match = editor_pattern.fullmatch(editor.get("id", ""))
            field_name = editor.get("name") or editor.get("id")
            if match and field_name:
                editors.append((int(match.group(1)), field_name))
        editors.sort()
        field_names = [name for _, name in editors]
        if field_names:
            answer_fields[outer_data] = field_names
        size = hidden.get(f"tiankongsize{outer_data}", "")
        declared = int(size) if re.fullmatch(r"[0-9]{1,4}", size) else 0

        images = []
        seen_images = set()
        for image in block.find_all("img"):
            if any(node.has_attr("hidden") or node.get("aria-hidden") == "true"
                   or node.get("contenteditable") in ("", "true", "plaintext-only")
                   or "mark_answer" in node.get("class", []) or node.name in ("template", "button", "textarea")
                   for node in (image, *image.parents)):
                continue
            if review_title is not None and review_title not in image.parents and not any(
                    option in image.parents for option in option_nodes):
                continue
            ref = image_reference(image, base_url, _clean)
            if ref and ref["url"] not in seen_images:
                seen_images.add(ref["url"])
                images.append(ref)
        question = {
            "number": len(questions) + 1,
            "id": outer_data,
            "type": qtype,
            "type_name": "填空" if field_names else
                QUESTION_TYPE_NAMES.get(qtype, type_label or (f"未知({qtype})" if qtype else "未知题型")),
            "title": title,
            "title_html": title_el.decode_contents() if title_el else "",
            "images": images,
            "blank_count": declared or len(field_names),
            "options": options,
        }
        if declared:
            question["declared_blanks"] = declared
        if action:
            _inspect_answer(block, question, field_names, action, tools, answer_media)
        if with_content:
            question["stem"] = read_parts(
                title_el or block, base_url, _clean, skip_options=title_el is None,
                keep_missing_images=keep_missing_images, rich_math=True, excluded=option_nodes)
            question["choices"] = [
                read_parts(option, base_url, _clean, keep_missing_images=keep_missing_images, rich_math=True)
                or [_clean(str(option.get("aria-label") or ""))]
                for option in option_nodes
            ]
            question["stem_evidence"] = source_evidence(title_el or block, base_url, _clean, excluded=option_nodes)
            question["choice_evidence"] = [source_evidence(node, base_url, _clean, option=True)
                                           for node in option_nodes]
        questions.append(question)
    heading = soup.select_one(".workTitle, .work-title, .ceyan_name h3, h2.mark_title")
    page_title = heading or soup.title
    return {"action": action, "hidden": hidden, "questions": questions,
            "name": _clean(page_title.get_text(" ", strip=True)) if page_title else "",
            "assignment_title": _clean(heading.get_text(" ", strip=True)) if heading else "",
            "answer_fields": answer_fields, "answer_media": answer_media,
            "draft_fingerprint": draft_fingerprint(soup, questions, answer_fields) if action else None}


def parse_work_score(html: str) -> dict:
    """解析已批阅作业详情页：总分 + 每题我的答案/正确答案（尽力解析）。"""
    from .work_review import detail_total, grade_question, question_blocks
    soup = QuestionSoup(html, "html.parser")
    clean = page_text_cleaner(html)
    result = {"total_score": detail_total(soup), "questions": []}
    for block in question_blocks(soup):
        stem = block.select_one(".mark_name .qtContent, .Zy_TItle") or block.select_one(".TiMu") or block
        q = {"title": clean(stem.get_text(" ", strip=True))[:200], **grade_question(block)}
        for key, primary, fallback in (("correct_answer", ".rightAnswerContent", ".colorGreen"),
                                       ("my_answer", ".stuAnswerContent", ".colorDeep")):
            answer = block.select_one(primary) or block.select_one(fallback)
            if answer:
                q[key] = clean(answer.get_text(" ", strip=True))
        result["questions"].append(q)
    if not result["questions"]:
        text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
        result["raw_excerpt"] = text[:3000]
    return result
