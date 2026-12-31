# -*- coding: utf-8 -*-
"""错题重练：HTML 结构与脚本结构检查（纯 Python，无 jsdom/node 依赖）。"""

import unittest

from bs4 import BeautifulSoup

from superstar_checker.practice import PracticeQuiz
from superstar_checker.practice_html import render_quiz


QUESTIONS = [
    {"type": "单选", "stem": "第一题", "choices": ["甲", "乙"], "answer": "A", "explanation": "选甲。"},
    {"type": "多选", "stem": "第二题", "choices": ["甲", "乙"], "answer": "AB", "explanation": "全选。"},
    {"type": "判断", "stem": "第三题", "answer": "false", "explanation": "错误。"},
    {"type": "填空", "stem": "第四题 ___", "answer": ["四"], "explanation": "填四。"},
    {"type": "简答", "stem": "第五题", "answer": "参考答案", "explanation": "自行核对。"},
]


class PracticeRetryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        quiz = PracticeQuiz(title="重练测试", questions=QUESTIONS)
        cls.soup = BeautifulSoup(render_quiz(quiz), "html.parser")
        cls.script = cls.soup.script.string
        cls.style = cls.soup.select_one("style").string

    def test_csp_and_structure_unchanged(self):
        self.assertEqual(len(self.soup.select("script")), 1)
        self.assertNotIn("src", self.soup.script.attrs)
        csp = self.soup.select_one('meta[http-equiv="Content-Security-Policy"]')["content"]
        self.assertIn(f"script-src 'nonce-{self.soup.script['nonce']}'", csp)
        self.assertIn("default-src 'none'", csp)
        self.assertEqual(len(self.soup.select("article")), 5)
        self.assertEqual([x["data-key"] for x in self.soup.select("article")], ["A", "AB", "B", "", ""])

    def test_no_network_or_persistence(self):
        for bad in ("fetch(", "XMLHttpRequest", "localStorage", "sessionStorage",
                    "indexedDB", "document.cookie", "sendBeacon", "WebSocket", "EventSource"):
            self.assertNotIn(bad, self.script)

    def test_manual_mark_only_on_subjective_cards(self):
        manual = self.soup.select("article[data-manual]")
        self.assertEqual(len(manual), 2)
        for card in manual:
            self.assertIsNotNone(card.select_one("button.mark[hidden]"))
            self.assertIsNone(card.select_one("aside button"))
        for card in self.soup.select("article"):
            has_manual = card.get("data-manual") is not None
            has_mark = card.select_one("button.mark") is not None
            self.assertEqual(has_manual, has_mark,
                             f"article data-key={card.get('data-key')!r} 标记与按钮应同时存在")

    def test_retry_buttons_hidden_by_default(self):
        self.assertIsNotNone(self.soup.select_one("#retry[hidden]"))
        self.assertIsNotNone(self.soup.select_one("#show-all[hidden]"))
        self.assertIsNone(self.soup.select_one("#grade[hidden]"))

    def test_prepare_clears_retry_each_round(self):
        # 每轮开始清除上一轮标记，避免主观题永久重练
        prepare = self.script[self.script.index("function prepare()"):self.script.index("function grade()")]
        self.assertIn("cards.forEach(c=>delete c.dataset.retry);", prepare)

    def test_subjective_blank_auto_joins_retry(self):
        # 主观题漏答自动加入重练
        grade = self.script[self.script.index("function grade()"):self.script.index("function startRetry()")]
        self.assertIn("const done = [...card.querySelectorAll('textarea,input')].every(x=>x.value.trim());", grade)
        self.assertIn("if (done) delete card.dataset.retry; else card.dataset.retry = 'true';", grade)

    def test_manual_mark_toggle_and_button_hidden_when_none(self):
        self.assertIn("if (card.dataset.retry) { delete card.dataset.retry; button.textContent = '加入重练'; }",
                      self.script)
        self.assertIn("else { card.dataset.retry = 'true'; button.textContent = '已加入重练'; }", self.script)
        self.assertIn("retry.hidden = !round.some(c=>c.dataset.retry);", self.script)

    def test_round_count_displayed(self):
        self.assertIn("全卷共 5 题", self.soup.header.get_text())
        self.assertIn("本轮 ${round.length} 题", self.script)

    def test_mobile_actions_css(self):
        self.assertIn("flex-wrap:wrap;justify-content:flex-end", self.style)
        self.assertIn("@media(max-width:600px){footer>div{flex-wrap:wrap}.actions{width:100%;justify-content:flex-end}}",
                      self.style)

    def test_original_flow_preserved(self):
        for phrase in ("正确", "答错了", "未作答", "请对照参考答案自评", "核对答案", "重新练习"):
            self.assertIn(phrase, self.script)
        self.assertEqual(self.soup.select_one("progress")["max"], "5")
        self.assertIn("AI 练习卷", self.soup.select_one("small").text)
        self.assertIn("参考答案：", self.soup.select_one("aside").text)
        self.assertIn("解析：", self.soup.select_one("aside").text)


if __name__ == "__main__":
    unittest.main()
