"""FastMCP 服务器：把超星客户端能力暴露为 MCP 工具。"""

import asyncio
import base64
import functools
import json
from typing import Any, Literal

from mcp.server.fastmcp import Context, FastMCP
from mcp import McpError
from mcp.types import CallToolResult, ImageContent, ResourceLink, TextContent
from pydantic import BaseModel, Field

from . import materials, notice, question_markdown, session_store, study, todos, work
from .export_files import find_export
from .client import ChaoxingClient, ChaoxingError
from .decode import QUESTION_TYPE_NAMES
from .question_export import QuestionImages, number_parts, numbered_images, parts_as_text
from .study import MANAGER

mcp = FastMCP(
    "superstar-checker",
    instructions=(
        "超星学习通工具集。典型流程：login → get_courses → "
        "start_studying（后台按真实时长刷视频，study_status 查进度，stop_studying 停止）/"
        "study_chapter（文档打卡）/ (get_quizzes → get_quiz_questions → save_homework 测验) / "
        "get_inbox_folders + get_inbox_notices（收件箱作业通知整理）。"
        "用户要求提取网页题目时用 extract_questions。"
        "用户问能否导出时，提供离线 HTML、PDF、Markdown（需视觉核对）和对话查看。"
        "默认用老师的作业名。用户指定命名规则时将按该规则得到的文件名传给 filename。"
        "Markdown 仅在你能看图时传 can_review_images=true；写出后必须调用 review_question_markdown，"
        "逐批比对原选项、图片及成稿，根据实际所见反馈。只在 verified 后告知已核对。"
        "未指定格式时使用 ask；若返回 needs_user_choice，把 question 问给用户，"
        "选定后用同一来源和所选 output 重调。文件导出完成后给出文件入口。"
        "查询待办用 get_todos，按 next 读完各批。错题本用 export_mistakes。"
        "答题后调用 save_homework 仅暂存，按 verification 报告未写入或无法核对的题号和空号，勿自动重发。"
        "检查某题的配图或漏填问题时用 diagnose_homework，只转发 report 内的文字。"
        "本系统【不支持自动提交】（风险控制，已禁用）：暂存后必须提醒用户在学习通"
        "App/网页中人工核对并手动提交。收件箱通知的 is_read 只代表通知已读，"
        "不代表作业已完成。"
    ),
)

_client: ChaoxingClient | None = None


def get_client() -> ChaoxingClient:
    global _client
    if _client is None:
        _client = ChaoxingClient()
    return _client


def _guard(fn):
    """把 ChaoxingError 转成 {'error': ...} 返回，避免 MCP 调用直接崩栈。"""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ChaoxingError as e:
            return {"error": str(e)}
        except Exception as e:
            # MCP 工具应返回结构化错误，避免解析器或接口格式变化直接打断会话。
            return {"error": f"工具执行失败: {e}"}
    return wrapper


def _with_question_images(client: ChaoxingClient, result: dict) -> dict | CallToolResult:
    """Attach fetchable question images as MCP image blocks and retain JSON data."""
    questions = result.get("questions") if isinstance(result, dict) else None
    if not isinstance(questions, list) or not any(q.get("images") for q in questions):
        return result

    content = [TextContent(type="text", text=result["message"])] if result.get("read_only") else []
    image_count = 0
    image_bytes = 0
    for question in questions:
        content.append(TextContent(
            type="text", text=json.dumps(question, ensure_ascii=False)))
        for image in question.get("images", []):
            url = image.get("url", "")
            if not url:
                continue
            label = f"题目 {question.get('id', '')} 图片: {image.get('alt') or url}"
            if image_count >= 12:
                content.append(TextContent(type="text", text=f"{label}（已达到图片数量上限）"))
                continue
            image_count += 1
            try:
                response = client.follow(url, allow_url=work.is_chaoxing_url,
                                         max_bytes=4 * 1024 * 1024, headers={
                    "Referer": "https://mooc1.chaoxing.com/mooc2/work/list"})
                mime_type = response.headers.get("content-type", "").split(";", 1)[0].lower()
                if (response.status_code != 200 or not mime_type.startswith("image/")
                        or len(response.content) > 4 * 1024 * 1024
                        or image_bytes + len(response.content) > 8 * 1024 * 1024):
                    content.append(TextContent(type="text", text=f"{label} URL: {url}"))
                    continue
                image_bytes += len(response.content)
                content.append(TextContent(type="text", text=label))
                content.append(ImageContent(
                    type="image", data=base64.b64encode(response.content).decode("ascii"),
                    mimeType=mime_type))
            except ChaoxingError:
                content.append(TextContent(type="text", text=f"{label} URL: {url}"))

    return CallToolResult(content=content, structuredContent=result)


# ---- 登录 ----

@mcp.tool()
@_guard
def login(phone: str, password: str) -> dict:
    """登录超星账号（手机号+密码）。成功后会话持久化，重启后免登录。"""
    client = get_client()
    result = client.login(phone, password)
    result["message"] = "登录成功，会话已保存"
    return result


@mcp.tool()
@_guard
def login_status() -> dict:
    """检查当前会话是否有效。未登录时返回 login_hint（让用户在终端执行的登录命令）。"""
    client = get_client()
    if not client.has_session():
        client._reload_from_store()
    if not client.has_session():
        return {"logged_in": False,
                "login_hint": "请在 cmd 中运行以下命令登录（密码在终端输入，有 * 回显，"
                              "不要把密码发到对话里）：",
                "command": client_login_hint(),
                "note": "登录成功后直接重试即可，无需重启 MCP"}
    return {"logged_in": client.check_login(), "uid": client.uid}


def client_login_hint(qr: bool = False, terminal: bool = False) -> str:
    from .client import login_hint
    return login_hint(qr, terminal)


@mcp.tool()
@_guard
def login_guide() -> dict:
    """返回引导用户自己在终端完成登录的命令（密码不经过对话，也可改用扫码）。
    当其他工具报"登录会话不存在或已失效"时，把本工具返回的 command 原样给用户执行。"""
    return {
        "command": client_login_hint(),
        "command_qr": client_login_hint(qr=True),
        "command_qr_terminal": client_login_hint(qr=True, terminal=True),
        "steps": ["打开一个 cmd 窗口", "粘贴运行上面任一命令（两条等价，任选其一）",
                  "密码方式：按提示输入手机号和密码（密码有 * 回显，可用 Backspace 删除、Esc 清空）",
                  "扫码方式：浏览器会显示二维码，用学习通 App「扫一扫」并在手机点确认；"
                  "也可使用 command_qr_terminal 打开原生像素二维码窗口（--half-block/--ascii 可切换终端回退）；"
                  "每张码约 150 秒，过期自动换下一张，最多 4 张",
                  "看到 \"status\": true 即登录成功",
                  "回到本对话直接重试之前的操作，无需重启 MCP"],
    }


@mcp.tool()
@_guard
def logout() -> dict:
    """清除登录会话（内存 cookie + 本地持久化文件）。"""
    get_client().clear_session()
    return {"status": True, "message": "已清除本地会话"}


# ---- 课程与刷课 ----

@mcp.tool()
@_guard
def get_courses() -> Any:
    """获取课程列表（course_id/class_id/cpi 用于后续所有课程级工具）。"""
    client = get_client()
    client.ensure_login()
    return work.list_courses(client)


@mcp.tool()
@_guard
def get_chapters(course_id: str, class_id: str, cpi: str) -> Any:
    """获取课程章节树，标注每个小节的任务数与完成状态。"""
    client = get_client()
    client.ensure_login()
    return study.fetch_chapters(client, course_id, class_id, cpi)


@mcp.tool()
@_guard
def study_chapter(course_id: str, class_id: str, cpi: str, knowledge_id: str,
                  include_videos: bool = False) -> dict:
    """完成一个章节小节（knowledge_id 来自 get_chapters）的任务点。
    默认只处理文档/阅读打卡（秒级完成）；视频按超星规则必须真实时长播放，
    include_videos=True 时同步等待刷完（一个 30 分钟视频要 30 分钟，慎用），
    建议改用 start_studying 后台刷。章节测验用作业工具处理。"""
    client = get_client()
    client.ensure_login()
    attachments, defaults = study.fetch_card_attachments(
        client, course_id, class_id, cpi, knowledge_id)
    if not attachments:
        return {"knowledge_id": knowledge_id, "results": [], "summary": "未发现任务点"}
    if not include_videos:
        attachments = [a for a in attachments
                       if study.attachment_kind(a) not in ("video", "audio", "media")]
    results = study.study_attachments(client, course_id, class_id, cpi,
                                      knowledge_id, attachments, defaults)
    passed = sum(1 for r in results if r["status"] in ("passed", "skipped"))
    return {"knowledge_id": knowledge_id, "results": results,
            "summary": f"{passed}/{len(results)} 个任务点完成"}


@mcp.tool()
@_guard
def start_studying(course_id: str, class_id: str, cpi: str) -> dict:
    """后台开始刷整门课：扫描未完成章节并按视频真实时长逐个播放（1x，
    不跳进度），文档/阅读即时打卡。立即返回；用 study_status 查进度，
    stop_studying 停止（进度保留，可续播）。同一时间只能跑一门课。"""
    client = get_client()
    client.ensure_login()
    return MANAGER.start(client, course_id, class_id, cpi)


@mcp.tool()
@_guard
def study_status() -> dict:
    """查询后台刷课任务的实时进度（当前章节/视频、已处理数量）。"""
    return MANAGER.status()


@mcp.tool()
@_guard
def stop_studying() -> dict:
    """停止后台刷课。当前视频进度保留在服务端，下次 start_studying 自动续播。"""
    return MANAGER.stop()


# ---- 作业 ----

_EXPORT_FORMATS = {"html": "HTML 网页（可离线打开、打印）", "pdf": "PDF 文件",
                   "md": "Markdown 文件（需要 AI 看图核对）", "text": "在对话中查看"}
_FORMAT_QUESTION = "你想导出 HTML、PDF、Markdown（需要 AI 看图核对），还是在对话中查看？"


class QuestionExportChoice(BaseModel):
    output: str = Field(title="题目格式", description=_FORMAT_QUESTION,
                        json_schema_extra={"enum": list(_EXPORT_FORMATS.values())})


class QuizSource(BaseModel):
    course_id: str
    class_id: str
    cpi: str
    knowledge_id: str
    jobid: str


@mcp.tool()
async def extract_questions(
    ctx: Context,
    page_url: str = "",
    work_id: str = "",
    quiz: QuizSource | None = None,
    output: Literal["ask", "text", "pdf", "html", "md"] = "ask",
    start: int = 1,
    limit: int | None = None,
    filename: str = "",
    can_review_images: bool = False,
) -> CallToolResult:
    """提取学习通作业或章节测验网页的题目，保留题干、选项、配图和空数。

    来源任选一种：学习通作答页 page_url（可附 work_id）、已列出的 work_id、
    或 get_quizzes 返回的章节参数 quiz。start 是从 1 开始的题号，可用 limit 分批取题；
    默认文本每批最多 20 题，文件默认导出剩余全部题目。filename 默认为老师的作业名；
    用户有自己的命名规则时传计算好的文件名。md 模式需要调用方有视觉能力并在导出后分批核对。
    已选格式时直接传 html、pdf、md 或 text。否则用 ask 请求选择；若收到 needs_user_choice，
    先把 question 问给用户，再按其回答重调本工具。文件模式返回路径、资源链接和摘要。
    """
    if (not page_url and not work_id and quiz is None) or (quiz and (page_url or work_id)):
        return _question_error("请提供作业网页链接、作业 ID 或章节测验参数")
    if start < 1 or (limit is not None and limit < 1):
        return _question_error("start 和 limit 必须为正整数")
    if output == "ask":
        output = await _ask_export_format(ctx)
        if output == "cancel":
            return CallToolResult(content=[_question_json({"status": "cancelled"})])
        if output is None:
            return CallToolResult(content=[_question_json({
                "status": "needs_user_choice", "question": _FORMAT_QUESTION,
                "choices": _EXPORT_FORMATS,
            })])
    if output == "md" and not can_review_images:
        return CallToolResult(content=[_question_json({"status": "vision_required",
            "message": "Markdown 需要能看图的 AI。若当前模型具备视觉能力，请传 output=md、can_review_images=true 重试。"})])
    result = await asyncio.to_thread(
        _extract_questions, page_url, work_id, quiz, output, start, limit, filename)
    return _question_error(result["error"]) if isinstance(result, dict) else result


async def _ask_export_format(ctx):
    params = ctx.session.client_params
    capability = params.capabilities.elicitation if params else None
    # Earlier MCP clients advertised an empty object for form support.
    if capability is None or (capability.form is None and capability.url is not None):
        return None
    try:
        choice = await ctx.elicit(_FORMAT_QUESTION, QuestionExportChoice)
    except McpError:
        return None
    if choice.action in ("cancel", "decline"):
        return "cancel"
    return next((key for key, label in _EXPORT_FORMATS.items() if choice.data.output == label), None)


@_guard
def _extract_questions(page_url, work_id, quiz, output, start, limit, filename=""):
    client = get_client()
    client.ensure_login()
    if quiz:
        source = work.fetch_quiz_questions(client, quiz.course_id, quiz.class_id, quiz.cpi,
                                           quiz.knowledge_id, quiz.jobid, with_content=True)
    else:
        source = work.fetch_homework(client, work_id, page_url, with_content=True)
    questions = source["questions"]
    if start > len(questions):
        return {"error": f"起始题号超出范围，本页共有 {len(questions)} 题"}
    count = limit if limit is not None else (20 if output == "text" else len(questions))
    selected = [{**question, "number": index}
                for index, question in enumerate(questions[start - 1:start - 1 + count], start)]
    last = selected[-1]["number"]
    title = source.get("name") or "学习通题目"
    summary = {"format": output, "title": title, "total": len(questions),
               "count": len(selected), "from": start, "to": last}
    summary.update({key: source[key] for key in ("work_id", "jobid") if source.get(key)})
    summary.update({key: source[key] for key in ("read_only", "message") if key in source})
    if last < len(questions):
        summary["next_start"] = last + 1

    if output != "text":
        assets = QuestionImages(client, count=80, budget=32 * 1024 * 1024)
        if output == "md":
            path, missing, status, issues = question_markdown.write_markdown(title, selected, assets, filename)
            summary.update(review_status=status, issues=issues, export_id=path.parent.name,
                           next_tool="review_question_markdown", cursor=0)
            mime = "text/markdown"
        elif output == "html":
            from .question_html import write_html as writer
            path, missing = writer(title, selected, assets, filename)
            mime = "text/html"
        else:
            from .question_pdf import write_pdf as writer
            path, missing = writer(title, selected, assets, filename)
            mime = "application/pdf"
        uri = f"questions-{output}://export/{path.parent.name}"
        summary[f"{output}_path"] = str(path)
        summary["unavailable_images"] = missing
        return CallToolResult(content=[
            _question_json(summary),
            ResourceLink(type="resource_link", name=path.name, uri=uri,
                         mimeType=mime, title=title),
        ])

    assets = QuestionImages(client, count=12, budget=8 * 1024 * 1024)
    compact = []
    images = []
    attached = {}
    for question in selected:
        item = {key: question[key] for key in ("number", "id", "type_name")}
        if question["blank_count"]:
            item["blanks"] = question["blank_count"]
        stem, *options = number_parts(question)
        item["stem"] = parts_as_text(stem)
        if options:
            item["options"] = [parts_as_text(parts) for parts in options]
        missing = []
        for parts in [stem, *options]:
            for number, info in numbered_images(parts):
                url = info["url"]
                if url in attached:
                    item.setdefault("image_refs", {})[number] = attached[url]
                    continue
                data = assets.get(url)
                if data:
                    attached[url] = {"number": question["number"], "image": number}
                    label = f"第 {question['number']} 题 · 图 {number}"
                    if info["alt"]:
                        label += f" · {info['alt']}"
                    images.extend((TextContent(type="text", text=label),
                                   ImageContent(type="image", mimeType="image/png",
                                                data=base64.b64encode(data).decode("ascii"))))
                else:
                    missing.append({"image": number, "alt": info["alt"]})
        if missing:
            item["unavailable_images"] = missing
        compact.append(item)
    summary["questions"] = compact
    return CallToolResult(content=[_question_json(summary), *images])


def _question_json(result: dict) -> TextContent:
    return TextContent(type="text", text=json.dumps(result, ensure_ascii=False, separators=(",", ":")))


def _question_error(message: str) -> CallToolResult:
    return CallToolResult(content=[_question_json({"error": message})], isError=True)


@mcp.resource("questions-pdf://export/{export_id}", mime_type="application/pdf")
def read_questions_pdf(export_id: str) -> bytes:
    """读取 extract_questions 生成的 PDF。"""
    from .question_pdf import EXPORT_DIR

    return find_export(EXPORT_DIR, export_id, "pdf").read_bytes()


@mcp.resource("questions-html://export/{export_id}", mime_type="text/html")
def read_questions_html(export_id: str) -> str:
    """读取已导出的离线题目网页。"""
    from .question_html import EXPORT_DIR

    return find_export(EXPORT_DIR, export_id, "html").read_text(encoding="utf-8")


@mcp.resource("questions-md://export/{export_id}", mime_type="text/markdown")
def read_questions_md(export_id: str) -> str:
    return find_export(question_markdown.EXPORT_DIR, export_id, "md").read_text(encoding="utf-8")


@mcp.tool()
def review_question_markdown(export_id: str, cursor: int = 0,
                             verdict: Literal["read", "matched", "mismatch", "unreadable"] = "read") -> CallToolResult:
    """读取某次导出的原选项和实际 Markdown。需能看图的 AI 逐批核对。
    首次传 read。按回包 cursor 汇报刚看过的一批；matched 会返回下一批或最终状态。
    看不清、原图太小或无法判断时传 unreadable。"""
    return question_markdown.review(export_id, cursor, verdict)


@mcp.tool()
@_guard
def get_todos(due_from: str = "", due_to: str = "", cursor: str = "") -> dict:
    """汇总在读课程的作业、收件箱和章节测验。日期用 YYYY-MM-DD，缺截止时间者标为未知。
    将 next 原样传给 cursor 继续，直到 complete。每次 items 是当前合并后的完整清单；
    使用最后一份结果，分别列出待完成、待确认及截止时间未知项，并说明读取警告。"""
    client = get_client()
    client.ensure_login()
    return todos.list_todos(client, due_from=due_from, due_to=due_to, cursor=cursor)


@mcp.tool()
@_guard
def get_homeworks(course_id: str, class_id: str, cpi: str) -> Any:
    """获取课程的作业列表（work_id/title/状态/截止时间）。"""
    client = get_client()
    client.ensure_login()
    return work.list_homeworks(client, course_id, class_id, cpi)


@mcp.tool()
@_guard
def get_homework(work_id: str, detail_url: str = "") -> dict:
    """获取一次作业的题目列表（题干/选项/题型）；题目图片会作为图像内容附加。
    题型代码：{}。拿到题目后在对话中作答，再用 save_homework 暂存，
    最后在学习通 App/网页中人工核对并提交。""".format(
        QUESTION_TYPE_NAMES)
    client = get_client()
    client.ensure_login()
    return _with_question_images(client, work.fetch_homework(client, work_id, detail_url))


@mcp.tool()
@_guard
def save_homework(work_id: str, answers: dict[str, str | list[str]]) -> dict:
    """仅暂存作业/测验答案（answers 形如 {"题目id": "答案"}：
    单选 "A"，多选 "ABD"，判断 "true"/"false"，简答/论述给纯文本。
    多空按顺序传字符串列表，如 ["|x|", "乙"]，兼容旧写法 "甲|乙"。
    status=true 表示回读一致。verification.items 给出题号和空号，matched 一致、empty 为空、
    different 不一致、unverifiable 无法核对。请用户在学习通核对并手动提交。先读取题目再暂存。"""
    client = get_client()
    client.ensure_login()
    return work.save_homework(client, work_id, answers)


@mcp.tool()
def diagnose_homework(work_id: str = "", question_number: int = 1, detail_url: str = "") -> dict:
    """检查某道题的图片、编辑器和最近暂存回读结果，生成可转发的问题报告。
    question_number 为从 1 开始的题号。传已读取的 work_id（章节测验用 jobid）
    或作业详情链接 detail_url。只读检查，直接把 report 的文字给用户。"""
    return work.diagnose_homework(get_client, work_id, question_number, detail_url)


@mcp.tool()
@_guard
def get_quizzes(course_id: str, class_id: str, cpi: str,
                max_chapters: int = 5, rescan: bool = False) -> Any:
    """列出课程的章节测验（隐藏在章节任务点里的作业/小测）。
    增量扫描：每次调用扫 max_chapters 个章节（默认 5，防止客户端超时），
    标题带"测验/测试/练习"的章节优先。若需扫完整门课，请重复调用本工具
    直到返回的列表长度不再增加。"""
    client = get_client()
    client.ensure_login()
    return work.list_quizzes(client, course_id, class_id, cpi, max_chapters, rescan)


@mcp.tool()
@_guard
def get_quiz_questions(course_id: str, class_id: str, cpi: str,
                       knowledge_id: str, jobid: str) -> dict:
    """查看一次章节测验的题目（题干/选项/题型，只读）。
    knowledge_id/jobid 来自 get_quizzes。
    重要流程：拿到题目后由你在对话中作答，然后调用 save_homework 暂存。
    本系统不支持自动提交——暂存后提醒用户在学习通里人工核对并手动提交。"""
    client = get_client()
    client.ensure_login()
    result = work.fetch_quiz_questions(client, course_id, class_id, cpi,
                                       knowledge_id, jobid)
    return _with_question_images(client, result)


@mcp.tool()
@_guard
def get_homework_score(course_id: str, class_id: str, cpi: str, work_id: str,
                       work_answer_id: str = "") -> dict:
    """查看已批阅作业的得分与正确答案。"""
    client = get_client()
    client.ensure_login()
    return work.get_homework_score(client, course_id, class_id, cpi,
                                   work_id, work_answer_id)


@mcp.tool()
@_guard
def export_mistakes(course_id: str, class_id: str, cpi: str, work_id: str,
                    work_answer_id: str = "") -> dict:
    """把一份已批阅作业中明确判错的题导出为本地 Markdown，含题图、本人和参考答案。
    返回 markdown_path 和批阅分类计数。作业列表提供的 answer_id 可作为 work_answer_id。"""
    client = get_client()
    client.ensure_login()
    return work.get_homework_score(client, course_id, class_id, cpi, work_id,
                                   work_answer_id, for_notebook=True)


# ---- 资料 ----

@mcp.tool()
@_guard
def get_materials(course_id: str, class_id: str, cpi: str,
                  max_chapters: int = 30) -> Any:
    """列出章节附件（PPT/PDF/文档/视频）的下载直链。"""
    client = get_client()
    client.ensure_login()
    return materials.list_materials(client, course_id, class_id, cpi, max_chapters)


# ---- 收件箱 ----

@mcp.tool()
@_guard
def get_inbox_folders() -> list[dict]:
    """收件箱文件夹列表（用户自建文件夹，含每夹通知数/未读数）。"""
    client = get_client()
    client.ensure_login()
    return notice.list_folders(client)


@mcp.tool()
@_guard
def get_inbox_notices(folder_name: str = "", keyword: str = "", limit: int = 50,
                      unread_only: bool = False) -> list[dict]:
    """拉取收件箱通知并归一化。老师的作业/测验通知会解析为结构化条目：
    {type: work/exam, title 作业名, course_id, class_id, homework_id,
    publish_time, url 直达链接, is_read}；普通通知返回 sender + content 正文。
    folder_name 传文件夹名（如"大二"，来自 get_inbox_folders），留空查默认收件箱；
    keyword 按标题搜索。适合让 AI 汇总"未完成的作业"。"""
    client = get_client()
    client.ensure_login()
    folder_uuid = ""
    if folder_name:
        folders = notice.list_folders(client)
        match = next((f for f in folders if f["name"] == folder_name), None)
        if match is None:
            return {"error": f"没有叫 {folder_name!r} 的文件夹，现有: "
                             f"{[f['name'] for f in folders]}"}
        folder_uuid = match["uuid"]
    return notice.list_notices(client, folder_uuid=folder_uuid, keyword=keyword,
                               limit=limit, unread_only=unread_only)


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
