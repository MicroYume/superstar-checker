"""从重新打开的作答页核对草稿。只采信题目下可以读取值的答案控件。"""

import json
import re
from hashlib import sha256

from bs4 import BeautifulSoup, NavigableString

from .answer_media import formula_object, formula_source, split_media


def _plain(value):
    # 富文本的段落和换行有不同写法。图片等无法按纯文本比较。
    fragment = value if isinstance(value, BeautifulSoup) else BeautifulSoup(value, "html.parser")
    if fragment.find(["img", "math", "svg", "iframe", "object", "script"]):
        return None
    for tag in fragment.find_all(["br", "p", "div"]):
        tag.append(" ")
    return " ".join(fragment.get_text().replace("\u200b", "").split())


def read_field(block, name):
    values = []
    choices = []
    has_choice = False
    for tag in block.find_all(["input", "textarea", "script", "div"]):
        if name not in (tag.get("name"), tag.get("id")):
            continue
        if tag.name == "textarea":
            value = tag.decode_contents() if tag.find(True) else tag.get_text()
        elif tag.name == "input":
            if tag.get("type", "").lower() in ("radio", "checkbox"):
                has_choice = True
                if tag.has_attr("checked"):
                    choices.append(tag.get("value", ""))
                continue
            value = tag.get("value")
        elif tag.name == "script" and tag.get("type") == "text/plain":
            value = str(tag.string or "")
        elif tag.name == "div" and tag.get("contenteditable") == "true":
            value = tag.decode_contents()
        else:
            continue
        if value is not None:
            values.append(value)
    if has_choice:
        values.append("".join(choices))
    if values and all(value == values[0] for value in values):
        return values[0]
    return None


def _compare(expected, observed, qtype):
    if observed is None or expected is None:
        return "unverifiable"
    if qtype in ("0", "1"):
        def choice(value):
            return "".join(sorted(re.sub(r"[\s,，;；]+", "", value).upper()))
        expected, observed = choice(expected), choice(observed)
    elif qtype == "3":
        expected, observed = expected.lower(), observed.lower()
    if observed == expected:
        return "matched"
    return "empty" if not observed else "different"


def _question_blocks(html):
    soup = html if isinstance(html, BeautifulSoup) else BeautifulSoup(html, "html.parser")
    blocks = {}
    for block in soup.select("div.singleQuesId, div.questionLi"):
        qid = block.get("data")
        blocks[qid] = block if qid not in blocks else None
    return blocks


def draft_fingerprint(html, questions, answer_fields):
    """预览和上传之间若有其他端改动，整份暂存前停止。不缓存答案原文。"""
    blocks = _question_blocks(html)
    digest = sha256()
    for q in questions:
        qid = q["id"]
        block = blocks.get(qid)
        for name in answer_fields.get(qid) or ["answer" + qid]:
            value = read_field(block, name) if block is not None else None
            digest.update(json.dumps([qid, name, value]).encode())
    return digest.digest()


def _merged_values(value, count):
    if value is None:
        return [None] * count
    actual = BeautifulSoup(value, "html.parser").find_all("p")
    if len(actual) == count:
        return [str(p) for p in actual]
    return ["" if not value.strip() else None] * count


def current_editor_states(html, qid, fields, declared):
    block = _question_blocks(html).get(qid)
    if fields:
        values = [read_field(block, name) if block is not None else None for name in fields]
    else:
        value = read_field(block, f"answer{qid}") if block is not None else None
        values = _merged_values(value, declared) if declared > 1 else [value]
    for value in values:
        text = _plain(value) if value is not None else None
        yield "无法读取" if text is None else ("已有内容" if text else "为空")


def _rich_body(fragment):
    """附件已剥离；核对 TeX 源码、图像对象以及在各段文字中的位置。"""
    if fragment is None:
        return None, None
    formulas = []
    if fragment.find("img"):
        for node in fragment.find_all(["p", "div", "br"]):
            node.insert_after("\n")
        before = []
        for node in fragment.descendants:
            if type(node) is NavigableString:
                before.append(str(node))
            elif node.name == "img":
                prefix = "".join(before).replace("\u200b", "")
                # 允许编辑器规范化空格和段落标签，保留行内/换行关系。
                position = re.sub(r"\s+", lambda m: "\n" if "\n" in m[0] else " ", prefix)
                formulas.append((position.strip(" "), formula_source(node), formula_object(node["src"])))
                before = []
        for node in fragment.find_all("img"):
            node.extract()
    return _plain(fragment), formulas


def _verify_media(expected, observed, media):
    body, _ = split_media(expected, keep_formulas=True)
    actual, items = split_media(observed, keep_formulas=True)
    want_text, want = _rich_body(body)
    got_text, got = _rich_body(actual)
    text = _compare(want_text, got_text, "")
    files = _compare(media, items, "")
    row = {"text_status": text}
    statuses = [text, files]
    if media or items:
        row["attachments"] = {"status": files, "expected": len(media),
                              "observed": len(items) if items is not None else None}
    if want or got:
        formulas = _compare(want, got, "")
        statuses.append(formulas)
        row["formulas"] = {"status": formulas, "expected": len(want or []),
                           "observed": len(got) if got is not None else None}
    row["status"] = next(s for s in ("different", "empty", "unverifiable", "matched") if s in statuses)
    return row


def verify_draft(html, questions, answer_fields, payload, media=None):
    blocks = _question_blocks(html)
    details = []
    counts = dict.fromkeys(("matched", "empty", "different", "unverifiable"), 0)
    for number, question in enumerate(questions, 1):
        qid = question["id"]
        block = blocks.get(qid)
        editors = answer_fields.get(qid, [])
        fields = editors or [f"answer{qid}"]
        for index, field in enumerate(fields, 1):
            value = read_field(block, field) if block is not None else None
            expected = payload[field]
            if media and qid in media:
                row = {"question": number, "id": qid, **_verify_media(expected, value, media[qid])}
                counts[row["status"]] += 1
                details.append(row)
                continue
            qtype = "" if editors else question["type"]
            pairs = [(expected, value)]
            if qtype == "4" and not question.get("rich_answer"):
                # 旧版表单把多个空按段落合在一个 answer 字段。
                paragraphs = BeautifulSoup(expected, "html.parser").find_all("p")
                if len(paragraphs) > 1:
                    # 少段时空的位置不明确，不猜测后面各空的答案。
                    pairs = list(zip(map(str, paragraphs), _merged_values(value, len(paragraphs))))
            for offset, (want, got) in enumerate(pairs):
                status = _compare(_plain(want), _plain(got) if got is not None else None, qtype)
                row = {"question": number, "id": qid, "status": status}
                if editors or len(pairs) > 1:
                    row["blank"] = index + offset
                counts[status] += 1
                details.append(row)
    outcome = "matched"
    if counts["empty"] or counts["different"]:
        outcome = "mismatch"
    elif counts["unverifiable"] or not details:
        outcome = "unverifiable"
    return {"status": outcome, "counts": counts, "items": details}
