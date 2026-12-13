"""学习通期限按北京时间读取。倒计时锚定在该行实际读取的分钟。"""

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone


CHINA = timezone(timedelta(hours=8))
_DATE = re.compile(r"(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})日?(?:[ T]*(\d{1,2})[:：](\d{2})(?::\d{2})?)?")
_DURATION = re.compile(r"(?:剩余(?:时间)?|还剩|倒计时)\s*[:：]?\s*"
                       r"(?:(\d+)\s*天\s*)?(?:(\d+)\s*(?:个?小时|时)\s*)?(?:(\d+)\s*分(?:钟)?)?")


def now():
    return datetime.now(CHINA).replace(second=0, microsecond=0)


@dataclass(frozen=True)
class Deadline:
    kind: str
    at: datetime | None = None

    def sort_key(self):
        return (self.at is None, self.kind == "unset", self.at)

    def display(self, checked):
        if self.at is None:
            return "未设置截止时间" if self.kind == "unset" else "截止时间未提供（待确认）"
        if self.kind == "date":
            days = (self.at.date() - checked.date()).days
            when = "今天截止" if days == 0 else (f"剩余 {days} 天，按日期计" if days > 0 else f"已过 {-days} 个日历日")
            text = f"{self.at:%Y年%m月%d日}（{when}，具体时刻未提供）"
            return f"**{text}**" if 0 <= days <= 2 else text
        minutes = int((self.at - checked).total_seconds() // 60)
        hours, mins = divmod(abs(minutes), 60)
        days, hours = divmod(hours, 24)
        duration = (f"{days} 天" + (f" {hours} 小时" if hours else "")) if days else f"{hours} 小时 {mins} 分钟"
        relative = "现在截止" if minutes == 0 else ("剩余 " if minutes > 0 else "已逾期 ") + duration
        text = f"{self.at:%Y年%m月%d日 %H:%M}（{relative}）"
        if self.kind == "estimated":
            text += "〔按倒计时推算〕"
        return f"**{text}**" if 0 <= minutes < 72 * 60 else text


def parse_deadline(raw, observed):
    raw = (raw or "").strip()
    dates = list(_DATE.finditer(raw))
    due = None
    if dates:
        match = dates[-1]
        prefix = raw[:match.start()]
        if not re.search(r"(?:开始|发布|开放)(?:时间|日期)?\s*[:：]?\s*$", prefix):
            try:
                at = datetime(*(int(v or 0) for v in match.groups()), tzinfo=CHINA)
                due = Deadline("absolute" if match[4] is not None else "date", at)
            except ValueError:
                pass
    if due and due.kind == "absolute":
        return due
    countdown = _DURATION.search(raw)
    if not countdown and re.fullmatch(r"(?:\d+\s*(?:天|个?小时|时|分钟?)\s*)+", raw):
        countdown = _DURATION.fullmatch("剩余" + raw)
    if countdown and any(countdown.groups()):
        try:
            days, hours, minutes = (int(v or 0) for v in countdown.groups())
            at = observed + timedelta(days=days, hours=hours, minutes=minutes)
            if not due or at.date() == due.at.date():
                return Deadline("estimated", at)
        except (ValueError, OverflowError):
            pass
    if due:
        return due
    if re.search(r"未设(?:置)?截止|无截止(?:时间|日期|期限)?|不限期|无期限|截止(?:时间|日期)?\s*[:：]?\s*未设置", raw):
        return Deadline("unset")
    return Deadline("unknown")
