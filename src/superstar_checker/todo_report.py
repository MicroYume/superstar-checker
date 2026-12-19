"""根据核实的作业状态生成可直接展示的中文待办报表。"""

import re
from collections import Counter
from html import escape


def _cell(value):
    text = " ".join(str(value or "").split())
    return re.sub(r"([\\|`*_\[\]~])", r"\\\1", escape(text, quote=False))


def _classify(item, deadline, checked):
    title = item["title"]
    raw = item.get("platform_status", "").strip()
    description = title + " " + raw
    required = re.search(r"(?<!非)必做|(?<!非)必交|必须(?:上交|提交)|(?<!不)需要提交", description)
    if not required and re.search(r"(?:无[需须]|不[需用])(?:要)?(?:提交|上交|操作)|仅供参考", description):
        return "special", "无需操作"
    if item.get("reason") and item["status"] == "待确认":
        detail = (raw + "，" if raw else "") + item["reason"]
        return "special", f"待确认（{detail}）"
    if item["status"] == "已关闭":
        return "special", raw or "已关闭"
    if re.search("待批阅|待批改|待审核", raw):
        return "special", raw
    if item["status"] == "已完成":
        return "special", raw or "已完成"
    if "已关闭" in raw:
        return "special", raw
    expired = re.search(r"已(?:过期|截止|逾期)", raw) or (
        deadline.at and (deadline.at.date() < checked.date() if deadline.kind == "date" else deadline.at < checked))
    if expired and re.search(r"(?:不可|不允许|无法|不能|禁止)补(?:交|做)", raw):
        return "special", "已过期，无法补交"
    state = raw or ("待确认（未取得提交状态）" if item["status"] == "待确认" else item["status"])
    if raw in ("未交", "未提交", "未做", "待完成"):
        state = f"未完成（{raw}）" if raw != "未完成" else raw
    if re.search(r"已过期|已截止", raw) and not re.search(r"可补(?:交|做)|允许补(?:交|做)", raw):
        state += "（补交资格待确认）"
    if not required and re.search(r"(?<!非)选做|非必做|选修练习|自愿参加|非强制|长期开放|(?<!不)可重复练习|低优先级", description):
        return "optional", state
    if item["status"] == "待确认" and not re.search(r"可补(?:做|交)|允许补(?:做|交)", raw):
        if raw and "待确认" not in state:
            state += "（提交状态待确认）"
        return "special", state
    return "core", state


def prepare_rows(items, deadlines, checked, start, end):
    rows = []
    for key, item in items.items():
        deadline = deadlines[key]
        if deadline.at:
            day = deadline.at.date()
            if start and day < start or end and day > end:
                continue
        group, state = _classify(item, deadline, checked)
        sources = "、".join(item["sources"])
        kind = "章节测验" if "章节测验" in item["sources"] else "作业"
        if "exam_id" in item:
            kind = "考试"
            sources = "考试 · " + sources
        rows.append({"key": key, "item": item, "deadline": deadline, "group": group, "state": state,
                     "source": f"{item['course'] or '课程待确认'} / {sources}", "type": kind})
    return sorted(rows, key=lambda r: (r["deadline"].sort_key(), r["source"], r["item"]["title"]))


def snapshot(rows):
    # 缺少稳定编号的通知仍在报表中展示，扫描顺序不能用来判定新增。
    return {r["key"]: r["state"] for r in rows if len(r["key"]) == 3 or r["key"][3][0] == "通知"}


def summary_state(row):
    # 平台可能把参考资料也标成未交，摘要按最终分组统计。
    if row["group"] == "core":
        return "核心待办"
    if row["group"] == "optional":
        return "可选或长期"
    if row["state"] == "无需操作":
        return "无需操作"
    if row["item"]["status"] == "已完成":
        return "已完成"
    if (row["item"]["status"] == "已关闭" or "已关闭" in row["item"].get("platform_status", "")
            or row["state"] == "已过期，无法补交"):
        return "已关闭"
    return "待确认"


def render(rows, checked, previous, warnings, unclassified=()):
    summary = Counter(r["group"] for r in rows)
    states = snapshot(rows)
    added = states.keys() - previous.keys() if previous is not None else set()
    counts = f"核心 {summary['core']} 项，可选或长期 {summary['optional']} 项，核验说明 {summary['special']} 项"
    if any(r["type"] == "考试" for r in rows):
        for kind in ("作业", "章节测验", "考试"):
            group = Counter(summary_state(r) for r in rows if r["type"] == kind)
            if group:
                order = ("核心待办", "可选或长期", "已完成", "已关闭", "无需操作", "待确认")
                breakdown = "，".join(f"{state} {group[state]}" for state in order if group[state])
                counts += f"。{kind} {sum(group.values())} 项（{breakdown}）"
    if unclassified:
        counts += f"。另有 {len(unclassified)} 条通知类型不明"
    if warnings:
        change = "本次读取不全，未比较变动"
        added = set()
    elif previous is None:
        change = "本次没有可比的上次记录"
    else:
        changed = sum(states[k] != previous[k] for k in states.keys() & previous.keys())
        missing = len(previous.keys() - states.keys())
        change = f"新增 {len(added)} 项，状态变化 {changed} 项"
        if missing:
            change += f"，本次未列出 {missing} 项"
    lines = [f"**本次核验时间** {checked:%Y年%m月%d日 %H:%M}（北京时间）｜**核心变动** {change}。{counts}。",
             "", "### 1. 待完成核心任务", "",
             "| 序号 | 所属分类/来源 | 任务名称 | 类型 | 截止时间（日期 / 剩余） | 当前状态与说明 |",
             "| --- | --- | --- | --- | --- | --- |"]
    if not summary["core"]:
        lines.append("| — | — | 本次未查到明确待完成的核心任务 | — | — | — |")
    optional, special = [], {}
    number = 0
    for r in rows:
        source = _cell(r["source"])
        title = _cell(r["item"]["title"] or "未命名任务") + (" 🆕" if r["key"] in added else "")
        time_text = r["deadline"].display(checked)
        state = _cell(r["state"])
        if r["group"] == "core":
            number += 1
            lines.append(f"| {number} | {source} | {title} | {r['type']} | {time_text} | {state} |")
        elif r["group"] == "optional":
            optional.append(f"- {title}（{source}） · {state} · {time_text}")
            rules = re.findall(r"限时\s*\d+\s*(?:分钟|小时)|(?:最多|限做|可尝试|可重做|限)\s*\d+\s*次|不限次数|可重复练习",
                               " ".join((r["item"]["title"], r["item"].get("platform_status", ""),
                                         r["item"]["deadline"])))
            optional.append("  - 规则限制：" + ("，".join(dict.fromkeys(rules)) if rules else "平台未提供次数或限时"))
        else:
            special.setdefault((state, source, time_text), []).append(title)
    notes = [f"- {state} · {source} · {time_text}：{'、'.join(titles)}" for (state, source, time_text), titles in special.items()]
    lines += ["", "### 2. 低优先级 / 长期 / 可选任务", "", *(optional or ["无。"]),
              "", "### 3. 核验闭环与特殊项说明", "", *(notes or ([] if unclassified else ["无。"]))]
    for msg in unclassified:
        lines.append(f"- 类型待确认 · {_cell(msg['title'])}（{_cell(msg['reason'])}）")
    lines.extend(f"- 读取提示：{_cell(warning)}" for warning in warnings)
    return "\n".join(lines)
