"""学习通视频时间轴中的互动题。查询只读，显式作答每次只处理一题。"""

import math
import threading
from dataclasses import dataclass

from bs4 import BeautifulSoup

from . import study
from .client import CaptchaRequired, ChaoxingError, SessionExpired
from .decode import attachment_kind
from .question_content import read_parts
from .question_export import number_parts, numbered_images, parts_as_text
from .video_quiz_state import Question, grade, remember

_API = study.MOOC1 + "/mooc-ans/"
_SUBMIT_LOCK = threading.Lock()


@dataclass(frozen=True)
class Video:
    uid: str
    course_id: str
    class_id: str
    cpi: str
    knowledge_id: str
    mid: str
    object_id: str
    name: str
    passed: bool | None

    @property
    def scope(self):
        return (self.uid, self.course_id, self.class_id, self.cpi,
                self.knowledge_id, self.mid, self.object_id)

    @property
    def playback(self):
        return {True: "已通过", False: "未通过", None: "未确认通过"}[self.passed]

    def info(self, score):
        return {"knowledge_id": self.knowledge_id, "video_id": self.mid,
                "name": self.name, "video_passed": self.passed, "score": score}


def _video(uid, course_id, class_id, cpi, knowledge_id, att, defaults):
    ids = tuple(map(str, (uid, course_id, class_id, cpi, knowledge_id)))
    for key, value in zip(("userid", "courseid", "clazzId", "cpi", "knowledgeid"), ids):
        if defaults.get(key) is not None and str(defaults[key]) != value:
            raise ChaoxingError("视频与账号或章节不匹配，请重新读取课程")
    if not uid or not att.get("mid"):
        raise ChaoxingError("缺少账号或视频标识，无法核对互动题")
    passed = {"true": True, "false": False}.get(str(att.get("isPassed")).lower())
    return Video(*ids, str(att["mid"]), str(att.get("objectId") or ""),
                 study._attachment_name(att), passed)


def _resolve(client, course_id, class_id, cpi, knowledge_id, video_id):
    client.ensure_login()
    uid = client.uid
    args = course_id, class_id, cpi, knowledge_id
    attachments, defaults = study.fetch_card_attachments(client, *args)
    matches = [a for a in attachments if attachment_kind(a) in ("video", "media")
               and str(a.get("mid")) == str(video_id)]
    if len(matches) != 1:
        raise ChaoxingError("本章节未找到唯一匹配的视频，请重新扫描")
    return _video(uid, *args, matches[0], defaults)


def _request(client, video, route, params):
    # 平台用 GET 作答。固定主机和路径，不跟随跳转或重试，错误中不带 URL。
    try:
        resp = client.request("GET", _API + route, params=params, expected_uid=video.uid,
                              headers={"Referer": study.PLAYER_REFERER,
                                       "X-Requested-With": "XMLHttpRequest"},
                              max_bytes=4 * 1024 * 1024)
    except (CaptchaRequired, SessionExpired):
        raise
    except ChaoxingError:
        raise ChaoxingError("视频互动题请求失败，请重新读取") from None
    if resp.status_code == 403:
        raise CaptchaRequired()
    if resp.status_code in (301, 302, 401):
        raise SessionExpired()
    if resp.status_code != 200:
        raise ChaoxingError(f"视频互动题接口返回 HTTP {resp.status_code}")
    try:
        return resp.json()
    except ValueError:
        raise ChaoxingError("视频互动题接口未返回有效数据") from None


def _count(value):
    if type(value) is int or (isinstance(value, str) and value.isdecimal() and len(value) < 10):
        return int(value)
    return None


def _question(row):
    if not isinstance(row, dict) or not row.get("resourceId"):
        raise ChaoxingError("互动题缺少题号")
    options = row.get("options")
    start = row.get("startTime")
    if (not isinstance(options, list) or any(not isinstance(o, dict) for o in options)
            or type(start) not in (float, int) or not math.isfinite(start) or start < 0):
        raise ChaoxingError("互动题选项或弹出时间异常")
    answer = row.get("answerContent")
    return Question(str(row["resourceId"]), str(row.get("questionType") or ""), start,
                    str(row.get("description") or ""),
                    tuple((str(o.get("name") or "").strip(), str(o.get("description") or ""))
                          for o in options), answer.strip() if isinstance(answer, str) else None,
                    _count(row.get("interactiveQuestionCount")), str(row.get("memberinfo") or ""))


def _timeline(client, video):
    groups = _request(client, video, "richvideo/initdatawithviewerV2", {
        "mid": video.mid, "courseid": video.course_id, "classid": video.class_id, "cpi": video.cpi})
    if not isinstance(groups, list):
        raise ChaoxingError("互动题时间轴读取失败")
    by_id = {}
    for group in groups:
        if not isinstance(group, dict) or not group.get("style"):
            raise ChaoxingError("时间轴分组格式异常")
        if group["style"] != "InteractiveQuiz":
            continue
        if not isinstance(group.get("datas"), list) or not group["datas"]:
            raise ChaoxingError("互动题分组数据缺失")
        for row in group["datas"]:
            q = _question(row)
            if q.id in by_id and q != by_id[q.id]:
                raise ChaoxingError("同一题号有多条不同记录，需核对")
            by_id[q.id] = q
    return sorted(by_id.values(), key=lambda q: q.start)


def _params(video, question):
    return {"classid": video.class_id, "cpi": video.cpi, "eventid": question.id,
            "memberinfo": question.member}


def _read(client, video):
    questions = _timeline(client, video)
    if not questions:
        return questions, 0
    sample = next((q for q in questions if q.member), None)
    if sample:
        try:
            body = _request(client, video, "question/quiz-rightcount", _params(video, sample))
            if isinstance(body, dict) and body.get("status") is True:
                return questions, _count(body.get("rightAnswerCount"))
        except (CaptchaRequired, SessionExpired):
            raise
        except ChaoxingError:
            pass  # 累计成绩不可读时保留已读出的题目和云端答案。
    return questions, None


def _parts(html):
    return read_parts(BeautifulSoup(html, "html.parser"), study.PLAYER_REFERER,
                      lambda text: " ".join(text.split()), rich_math=True, keep_missing_images=True)


def _display(q, verdict):
    sections = list(number_parts({"stem": _parts(q.description),
                                  "choices": [_parts(text) for _, text in q.options]}))
    return {"id": q.id, "start_seconds": q.start, "type": q.kind,
            "stem": parts_as_text(sections[0]),
            "options": [{"name": key, "text": parts_as_text(parts)}
                        for (key, _), parts in zip(q.options, sections[1:])],
            "images": [{"number": n, **img} for section in sections
                       for n, img in numbered_images(section)],
            "saved_answer": q.answer, "status": verdict[0], "evidence": verdict[1]}


def questions(client, course_id, class_id, cpi, knowledge_id, video_id):
    video = _resolve(client, course_id, class_id, cpi, knowledge_id, video_id)
    rows, count = _read(client, video)
    score, verdicts = grade(video.scope, rows, count)
    return {**video.info(score), "read_only": True,
            "message": f"{video.name} · 互动题答对 {count if count is not None else '?'}/{len(rows)}，"
                       f"视频任务点{video.playback}。",
            "questions": [_display(q, verdicts[q.id]) for q in rows]}


def inspect_video(client, uid, course_id, class_id, cpi, knowledge_id, att, defaults):
    """扫描和学习进度共用只读摘要，单个视频失败时保留待确认信息。"""
    try:
        video = _video(uid, course_id, class_id, cpi, knowledge_id, att, defaults)
        rows, count = _read(client, video)
        score, _ = grade(video.scope, rows, count)
        return video.info(score)
    except (CaptchaRequired, SessionExpired):
        raise
    except ChaoxingError as exc:
        return {"knowledge_id": str(knowledge_id), "video_id": str(att.get("mid") or ""),
                "name": study._attachment_name(att), "video_passed": None,
                "score": {"state": "unknown", "detail": str(exc)}}


def scan(client, course_id, class_id, cpi, cursor=0, max_chapters=3):
    if cursor < 0 or not 1 <= max_chapters <= 10:
        raise ChaoxingError("cursor 不能为负，max_chapters 需在 1 到 10 之间")
    client.ensure_login()
    uid = client.uid
    course = course_id, class_id, cpi
    chapters = study.fetch_chapters(client, *course)
    if cursor > len(chapters):
        raise ChaoxingError("章节位置超出课程范围，请从头扫描")
    end = min(cursor + max_chapters, len(chapters))
    videos, errors = [], []
    checked = 0
    for chapter in chapters[cursor:end]:
        kid = chapter["knowledge_id"]
        try:
            attachments, defaults = study.fetch_card_attachments(client, *course, kid)
        except (CaptchaRequired, SessionExpired):
            raise
        except ChaoxingError:
            errors.append({"knowledge_id": kid, "chapter": chapter["title"], "detail": "章节读取失败"})
            continue
        for att in attachments:
            if attachment_kind(att) not in ("video", "media"):
                continue
            checked += 1
            info = inspect_video(client, uid, *course, kid, att, defaults)
            if info["score"]["state"] != "none":
                videos.append({"chapter": chapter["title"], **info})
    return {"chapters_total": len(chapters), "chapters_checked": end - cursor,
            "videos_checked": checked, "videos": videos, "errors": errors,
            "complete": end == len(chapters), "next": end if end < len(chapters) else None}


def _choose(q, status, answer, recheck):
    if recheck and answer:
        raise ChaoxingError("复核仅使用云端原答案，请勿同时传入新答案")
    if status == "correct":
        return None, "该题已正确，已跳过"
    saved = q.saved()
    if saved is None:
        raise ChaoxingError("无法核对已有答案，请在学习通检查")
    if recheck:
        if not saved:
            raise ChaoxingError("本题没有可复核的原答案")
        if status != "unknown":
            return None, "该题已有判定，已跳过"
        return q.answer, ""
    normalized = q.normalize(answer)
    if normalized == saved:
        return None, "相同答案已经保存，已跳过"
    if saved and status == "unknown":
        raise ChaoxingError("原答案对错待确认，请先核对该题，避免覆盖正确答案")
    return normalized, ""


def _judgment(value):
    if type(value) is bool:
        return value
    return {"true": True, "false": False, "1": True, "0": False}.get(str(value).lower())


def submit(client, course_id, class_id, cpi, knowledge_id, video_id, question_id,
           answer="", recheck=False):
    """每次重新读取并串行处理，防止同一进程内两个请求同时重交。"""
    with _SUBMIT_LOCK:
        video = _resolve(client, course_id, class_id, cpi, knowledge_id, video_id)
        rows, count = _read(client, video)
        score, verdicts = grade(video.scope, rows, count)
        q = next((q for q in rows if q.id == str(question_id)), None)
        if not q:
            raise ChaoxingError("该题号不在指定视频中，请重新读取")
        value, detail = _choose(q, verdicts[q.id][0], answer, recheck)
        if value is None:
            return {"action": "skipped", "question_id": q.id, "detail": detail,
                    "status": verdicts[q.id][0], "score": score}
        if not video.object_id or not q.member:
            raise ChaoxingError("互动题缺少作答参数，请重新读取")
        client.ensure_login()
        if str(client.uid) != video.uid:
            raise ChaoxingError("账号已切换，请重新读取题目")
        return _send_and_verify(client, video, q, value, recheck)


def _send_and_verify(client, video, q, value, recheck):
    result = {"action": "recheck" if recheck else "submit", "question_id": q.id,
              "status": "unknown", "verified": False, "is_right": None}
    params = {**_params(video, q), "objectid": video.object_id, "answerContent": value}
    try:
        body = _request(client, video, "question/quiz-validation", params)
    except ChaoxingError:
        return {**result, "detail": "作答结果未知，请重新读题核实，勿自动重发"}
    if not isinstance(body, dict) or body.get("status") is not True:
        return {**result, "detail": "平台未确认接受作答，请重新读题，勿自动重发"}
    right = _judgment(body.get("isRight"))
    result["is_right"] = right
    try:
        rows, count = _read(client, video)
    except ChaoxingError:
        return {**result, "detail": "平台已处理，回读失败，请稍后查看，勿自动重发"}
    fresh = next((item for item in rows if item.id == q.id), None)
    if not fresh or fresh.fingerprint(fresh.saved()) != q.fingerprint(q.normalize(value)):
        return {**result, "detail": "题目或保存答案与本次作答不一致，请重新读题，勿自动重发"}
    result.update(verified=True, saved_answer=fresh.answer)
    answered = sum(bool(item.answer) for item in rows)
    if right is not None and count is not None and not 0 <= count - int(right) <= answered - 1:
        # 累计成绩可能尚未刷新，不能沿用满分推断或把矛盾的记录写入本地。
        score, _ = grade(video.scope, rows, None)
        score.update(right=count, detail="逐题判定与累计成绩矛盾，请稍后重新读取")
        return {**result, "score": score, "detail": score["detail"]}
    if right is not None:
        result["recorded"] = remember(video.scope, fresh, right)
    score, _ = grade(video.scope, rows, count)
    result["score"] = score
    if right is None:
        result["detail"] = "已核实答案，平台未返回逐题判定"
    elif score["state"] == "unknown":
        result["detail"] = score["detail"]
    else:
        result["status"] = "correct" if right else "incorrect"
    return result
