"""固定核验分钟，覆盖跨日倒计时、分组及分页完成后的报表。"""

import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from superstar_checker import todo_time, todos


CHECKED = datetime(2026, 12, 6, 10, 15, tzinfo=todo_time.CHINA)


class DeadlineTests(unittest.TestCase):
    def test_relative_time_and_warning_boundaries(self):
        cases = [
            ("剩余 23 小时 59 分钟", "**2026年12月07日 10:14（剩余 23 小时 59 分钟）〔按倒计时推算〕**"),
            ("剩余24小时", "**2026年12月07日 10:15（剩余 1 天）〔按倒计时推算〕**"),
            ("剩余时间：71小时59分", "**2026年12月09日 10:14（剩余 2 天 23 小时）〔按倒计时推算〕**"),
            ("剩余72小时", "2026年12月09日 10:15（剩余 3 天）〔按倒计时推算〕"),
            ("剩余146小时", "2026年12月12日 12:15（剩余 6 天 2 小时）〔按倒计时推算〕"),
            ("146小时", "2026年12月12日 12:15（剩余 6 天 2 小时）〔按倒计时推算〕"),
            ("12月安排：2026-12-05 09:10 至 2026-12-06 10:10", "2026年12月06日 10:10（已逾期 0 小时 5 分钟）"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(todo_time.parse_deadline(raw, CHECKED).display(CHECKED), expected)

    def test_no_invented_time(self):
        for raw in ("", "发布时间：2026年12月05日", "截止日期待定"):
            self.assertEqual(todo_time.parse_deadline(raw, CHECKED).kind, "unknown")
        self.assertEqual(todo_time.parse_deadline("未设置截止时间", CHECKED).kind, "unset")
        self.assertEqual(todo_time.parse_deadline("截止时间：未设置", CHECKED).kind, "unset")
        self.assertEqual(todo_time.parse_deadline("截止 2026-12-09", CHECKED).kind, "date")


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.clock = patch.object(todo_time, "now", return_value=CHECKED).start()
        self.addCleanup(patch.stopall)
        todos.clear_scans()
        self.addCleanup(todos.clear_scans)
        self.client = SimpleNamespace(uid="fixture")
        self.course = {"course_id": "one", "class_id": "class", "name": "合成课"}

    def scan(self, rows, scope="inbox", end=""):
        scan = todos.TodoScan(self.client, "", end, scope)
        for title, raw, time in rows:
            scan._add(self.course, title, "作业栏", title, state=todos._status(raw),
                      deadline=time, platform_status=raw)
        return scan

    def test_final_report_groups_and_sorting(self):
        scan = self.scan([("稍后", "未交", "剩余146小时"), ("最早|测验", "已暂存", "剩余1小时"),
                          ("无期限", "未做", "未设置截止时间"), ("选做练习，限时 20 分钟，限 2 次", "未做", ""),
                          ("参考课件（无须提交）", "未交", ""), ("报告", "待批阅", ""),
                          ("失效作业", "已过期，无法补交", ""), ("提交状态未知", "", "")])
        self.assertNotIn("report_markdown", scan.result("next"))
        self.clock.return_value = CHECKED + timedelta(minutes=5)
        md = scan.result(None)["report_markdown"]
        self.assertIn("2026年12月06日 10:20", md.splitlines()[0])
        self.assertNotIn("🆕", md)
        primary, tail = md.split("### 2.")
        optional, special = tail.split("### 3.")
        self.assertIn("2026年12月06日 11:15（剩余 0 小时 55 分钟）", primary)
        self.assertLess(primary.index(r"最早\|测验"), primary.index("稍后"))
        self.assertLess(primary.index("稍后"), primary.index("无期限"))
        self.assertIn("规则限制", optional)
        self.assertIn("限 2 次", optional)
        for title in ("参考课件", "报告", "失效作业", "提交状态未知"):
            self.assertIn(title, special)

    def test_scope_baseline_warning_and_replay(self):
        base = [("甲", "未交", "剩余1小时")]
        scan = self.scan(base)
        first = scan.result(None)
        partial = self.scan(base + [("乙", "未做", "")])
        partial.warnings.add("合成读取失败")
        self.assertNotIn("🆕", partial.result(None)["report_markdown"])
        second = self.scan(base + [("乙", "未做", "")]).result(None)["report_markdown"]
        self.assertIn("乙 🆕", second)
        for distinct in (self.scan(base, scope="all"), self.scan(base, end="2026-12-20")):
            self.assertNotIn("🆕", distinct.result(None)["report_markdown"])
        self.assertEqual(first, scan.result(None))

    def test_date_filter_uses_countdown(self):
        scan = self.scan([("甲", "未交", "剩余25小时"), ("乙", "未交", "未设置截止时间")], end="2026-12-06")
        self.assertEqual([i["title"] for i in scan.result(None)["items"]], ["乙"])

    def test_no_premature_closure_or_false_mandatory_task(self):
        scan = self.scan([("待交任务", "未交，截止后不可补交", "剩余 1 天"),
                          ("不需要提交作业", "未交", ""), ("非必做（选做）", "未交", "")])
        core, tail = scan.result(None)["report_markdown"].split("### 2.")
        optional, special = tail.split("### 3.")
        self.assertIn("待交任务", core)
        self.assertIn("非必做", optional)
        self.assertIn("无需操作", special)

    def test_unidentifiable_notice_cannot_be_marked_new(self):
        for titles in (["旧通知"], ["另一通知", "旧通知"]):
            scan = self.scan([])
            for title in titles:
                scan._add(self.course, None, "收件箱", title)
            report = scan.result(None)["report_markdown"]
            self.assertIn("旧通知", report)
            self.assertNotIn("🆕", report)
