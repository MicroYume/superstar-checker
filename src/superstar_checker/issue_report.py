"""生成可直接转发的单题报告。只把固定标签、位置及计数写到输出。"""

from . import __version__
from .client import CaptchaRequired, ChaoxingError, SessionExpired
from .decode import parse_work_page
from .draft_check import current_editor_states
from .question_export import QuestionImages, number_parts, numbered_images
from .work import _allowed_question_url, _PAGE_LIMIT, same_draft


def _image_summary(client, question):
    images = QuestionImages(client, count=12, budget=8 * 1024 * 1024)
    results = []
    total = 0
    for area, parts in enumerate(number_parts(question)):
        for index, ref in numbered_images(parts):
            total += 1
            if total > 12:
                continue
            url = ref["url"]
            if not url:
                status = "缺少图片地址"
            elif url not in images.assets and (len(images.assets) >= images.count or images.remaining <= 0):
                status = "达到本次检查上限，未检查"
            else:
                status = "可读取" if images.get(url) else "无法读取"
            where = f"选项 {area}" if area else "题干"
            results.append(f"{where}图 {index} {status}")
    if total > 12:
        results.append(f"另有 {total - 12} 处配图超出单题检查上限。")
    return [f"题干和选项共识别到 {total} 处配图。", *results]


def _save_summary(attempt, question_id):
    if not attempt or question_id not in attempt["sent"]:
        return ["本次会话没有这道题的暂存记录。"]
    receipt = {"accepted": "平台已接受", "rejected": "平台未接受", "unknown": "平台回执未知"}
    labels = {"matched": "一致", "empty": "为空", "different": "不一致", "unverifiable": "无法核对"}
    sent = attempt["sent"][question_id]
    lines = [f"最近一次暂存请求包含本题的 {sent} 个答案，{receipt[attempt['receipt']]}。"]
    rows = attempt["items"].get(question_id, [])
    if not rows:
        lines.append("本次暂存没有回读结果。")
    for blank, status in rows:
        field = f"第 {blank} 空" if blank else "本题答案"
        lines.append(f"暂存后回读时，{field}{labels[status]}。")
    return lines


def question_report(client, url, number, candidates):
    header = f"Superstar Checker {__version__} · 单题问题报告"

    def report(*lines):
        return {"report": "\n".join((header, *lines))}

    if number < 1:
        return {"error": "题号从 1 开始。"}
    if not url:
        return {"error": "请先列出作业、读取章节测验，或提供作业详情链接。"}
    try:
        response = client.follow(url, allow_url=_allowed_question_url, max_bytes=_PAGE_LIMIT,
                                 headers={"Cache-Control": "no-cache"})
    except SessionExpired:
        return report("作答页跳转到了登录页，请重新登录后检查。")
    except CaptchaRequired:
        return report("平台要求验证，未能读取作答页。")
    except ChaoxingError:
        return report("无法读取作答页，请核对链接或稍后重试。")
    if response.status_code != 200:
        return report(f"作答页返回 HTTP {response.status_code}。")
    page_url = str(response.url)
    parsed = parse_work_page(response.text, page_url, with_content=True, keep_missing_images=True)
    questions = parsed["questions"]
    if not questions:
        return report("作答页已打开，未识别到题目。")
    if number > len(questions):
        return {"error": f"本页识别到 {len(questions)} 题，请选择范围内的题号。"}
    question = questions[number - 1]
    qid = question["id"]
    editors = parsed["answer_fields"].get(qid, [])
    label = question["type_name"]
    if label.startswith("未知("):
        label = "未知题型"
    lines = [f"第 {number} 题（{label}）。"]
    if "latex" in question.get("answer_formats", []):
        lines.append(f"作答编辑器支持 TeX，当前答案有 {question.get('formula_count', 0)} 处行内公式。")
    if question.get("attachment_count"):
        lines.append(f"当前答案中有 {question['attachment_count']} 个图片或附件。")
    if question.get("attachment_warning"):
        lines.append(question["attachment_warning"])
    if editors or (question["type"] == "4" and not question.get("rich_answer")) or question.get("declared_blanks"):
        if question.get("declared_blanks"):
            lines.append(f"页面声明 {question['declared_blanks']} 个空。")
        lines.append(f"识别到 {len(editors)} 个独立填空编辑器。")
        declared = question.get("declared_blanks", 0)
        states = current_editor_states(response.text, qid, editors, declared)
        if editors or declared:
            lines.append("当前页面上，" + "，".join(
                f"第 {i} 空{value}" for i, value in enumerate(states, 1)) + "。")
        else:
            lines.append(f"当前合并答案字段{next(states)}，页面未标明空数。")
    lines.extend(_image_summary(client, question))
    attempt = None
    matching = [s for s in candidates if same_draft(s, parsed["hidden"], page_url)]
    if len(matching) == 1 and qid and sum(q["id"] == qid for q in questions) == 1:
        attempt = matching[0].get("history", {}).get("last_draft")
    lines.extend(_save_summary(attempt, qid))
    return report(*lines)
