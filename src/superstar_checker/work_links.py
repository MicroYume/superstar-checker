"""把作业通知解析到对应班级的作业栏。共用的考试入口只解析，不请求。"""

from urllib.parse import parse_qs, urljoin, urlsplit

from . import notice, work
from .client import ChaoxingError

_HINT = "请用 get_courses 找到班级，再从 get_homeworks 复制对应作业的 detail_url。"


def check_identity(expected, *urls, hidden=None):
    """校对已知的作业、课程、班级编号，包括跳转后的查询参数和表单。"""
    values = [{str(v)} if v else set() for v in expected]
    try:
        sources = [parse_qs(urlsplit(url).query, max_num_fields=256) for url in urls]
    except ValueError as exc:
        raise ChaoxingError("作业链接格式异常。" + _HINT) from exc
    sources.append({k: [v] for k, v in (hidden or {}).items() if v})
    keys = {"workid": 0, "courseid": 1, "classid": 2, "clazzid": 2}
    for source in sources:
        for key, entries in source.items():
            if key.lower() in keys:
                values[keys[key.lower()]].update(map(str, entries))
    if any(len(group) > 1 for group in values):
        raise ChaoxingError("作业号、课程或班级与链接或页面不一致。" + _HINT)
    return tuple(next(iter(group), "") for group in values)


def _find_detail(client, wid, cid, clazz, cpi):
    cached = [row for (c, k, p, w), row in list(work._LIST_ROWS.items())
              if (c, k, w) == (cid, clazz, wid) and (not cpi or cpi == p)]
    if len(cached) == 1:
        return cached[0]["detail_url"]
    if not cpi:
        matches = {str(c["cpi"]) for c in work.list_courses(client)
                   if (str(c["course_id"]), str(c["class_id"])) == (cid, clazz) and c.get("cpi")}
        if len(matches) != 1:
            raise ChaoxingError("课程列表里找不到通知对应的唯一班级。" + _HINT)
        cpi = matches.pop()
    seen = set()
    for page in range(1, 11):
        rows = work.list_homeworks(client, cid, clazz, cpi, page=page)
        for row in rows:
            if str(row["work_id"]) == wid and row.get("detail_url"):
                return row["detail_url"]
        ids = {row["work_id"] for row in rows}
        if not ids - seen:
            break
        seen.update(ids)
    raise ChaoxingError("在该班作业栏前 10 页内未找到对应作业，可能已撤回或不可见。" + _HINT)


def resolve(client, work_id, detail_url="", *, course_id="", class_id="", cpi=""):
    wid, cid, clazz = str(work_id), str(course_id), str(class_id)
    if bool(cid) != bool(clazz) or (cpi and not cid):
        raise ChaoxingError("请同时提供 course_id 和 class_id，cpi 可省略。")
    if not detail_url and not cid:
        previous = work._WORK_CACHE.get(wid, {})
        previous_pair = previous.get("course_key")
        classes = set(work._NOTICE_CLASSES.get(wid, ()))
        if previous_pair and all(previous_pair):
            classes.add(previous_pair)
        classes.update(k[:2] for k in list(work._LIST_ROWS) if k[-1] == wid)
        if len(classes) > 1:
            raise ChaoxingError("多个班级有相同作业号，请指定 course_id 和 class_id 或传 detail_url。")
        if classes:
            cid, clazz = classes.pop()
        detail_url = work._LIST_CACHE.get(wid, "")
        if not detail_url and (not cid or previous_pair == (cid, clazz)):
            detail_url = previous.get("source_url", "")
    if detail_url:
        try:
            url = urljoin(work.MOOC1, detail_url)
        except ValueError as exc:
            raise ChaoxingError("作业链接格式异常。" + _HINT) from exc
        if not work.is_chaoxing_url(url):
            raise ChaoxingError("仅支持学习通 HTTPS 作业链接。" + _HINT)
        if urlsplit(url).path.rstrip("/").lower() != "/examapi/intoexamorwork":
            if not work._allowed_question_url(url):
                raise ChaoxingError("不能从考试页面读取作业。" + _HINT)
            return url, check_identity((wid, cid, clazz), url)
        kind, course, group, task = notice._task_fields({"url": url})
        if kind != "work" or not all((course, group, task)):
            raise ChaoxingError("通知须明确标为 work 且含课程、班级、作业编号。" + _HINT)
        if (wid and wid != task) or (cid and (cid, clazz) != (course, group)):
            raise ChaoxingError("通知与指定的作业号或班级不一致。" + _HINT)
        wid, cid, clazz = check_identity((task, course, group), url)
    if not (wid and cid and clazz):
        raise ChaoxingError("缺少作业来源。请先查 get_inbox_notices，或传 work_id、course_id 和 class_id。" + _HINT)
    url = urljoin(work.MOOC1, _find_detail(client, wid, cid, clazz, str(cpi)))
    if not work._allowed_question_url(url):
        raise ChaoxingError("该班作业栏没有可读取的作业详情链接。" + _HINT)
    return url, check_identity((wid, cid, clazz), url)
