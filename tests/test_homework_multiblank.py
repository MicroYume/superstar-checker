"""Offline regression case for rich questions and per-blank answer submission."""

import unittest
from types import SimpleNamespace

from superstar_checker.decode import parse_work_page
from superstar_checker import work
from superstar_checker.draft_check import verify_draft


QUESTION_ID = "10001"  # 合成题目编号
EDITOR_1 = f"answerEditor{QUESTION_ID}1"
EDITOR_2 = f"answerEditor{QUESTION_ID}2"
IMAGE_URL = "https://example.invalid/question-diagram.png"

HTML = f"""
<form action="/addStudentWorkNewWeb" method="post">
  <input type="hidden" name="answerwqbid" value="">
  <div class="singleQuesId" id="question{QUESTION_ID}" data="{QUESTION_ID}">
    <div class="TiMu" data="2,0">Fill two blanks</div>
    <div class="Zy_TItle">Two blank answer editors</div>
    <input type="hidden" id="answer{QUESTION_ID}" name="answer{QUESTION_ID}" value="">
    <input type="hidden" id="answertype{QUESTION_ID}"
           name="answertype{QUESTION_ID}" value="2">
    <input type="hidden" id="tiankongsize{QUESTION_ID}"
           name="tiankongsize{QUESTION_ID}" value="2">
    <textarea id="{EDITOR_1}" name="{EDITOR_1}"></textarea>
    <textarea id="{EDITOR_2}" name="{EDITOR_2}"></textarea>
  </div>
</form>
"""

IMAGE_HTML = f"""
<form>
  <div class="singleQuesId" data="{QUESTION_ID}">
    <div class="TiMu" data="0,0">Multiple choice</div>
    <div class="Zy_TItle">Identify this <img src="{IMAGE_URL}" alt="diagram"></div>
  </div>
</form>
"""


class CaptureClient:
    def __init__(self):
        self.data = None
        self.page = HTML
        self.reads = 0
        self.accept = True
        self.json_response = True

    def request(self, method, url, **kwargs):
        self.data = kwargs["data"]
        return SimpleNamespace(
            status_code=200,
            text='{"status":true}',
            json=self.response_json,
        )

    def response_json(self):
        if not self.json_response:
            raise ValueError("not JSON")
        return {"status": self.accept}

    def follow(self, url, **kwargs):
        self.reads += 1
        return SimpleNamespace(status_code=200, text=self.page, url=url)


class HomeworkMultiblankTests(unittest.TestCase):
    def setUp(self):
        self.parsed = parse_work_page(HTML)
        self.client = CaptureClient()
        self.old_cache = work._WORK_CACHE.copy()
        work._WORK_CACHE.clear()
        work._WORK_CACHE[QUESTION_ID] = {
            "action": self.parsed["action"],
            "hidden": self.parsed["hidden"],
            "questions": self.parsed["questions"],
            "answer_fields": self.parsed["answer_fields"],
            "page_url": "https://mooc1.chaoxing.com/mooc2/work/example",
        }

    def tearDown(self):
        work._WORK_CACHE.clear()
        work._WORK_CACHE.update(self.old_cache)

    def test_question_keeps_image_reference(self):
        question = parse_work_page(IMAGE_HTML)["questions"][0]
        self.assertIn(IMAGE_URL, str(question))

    def test_question_reports_editor_count(self):
        question = self.parsed["questions"][0]
        self.assertEqual(question["blank_count"], 2)
        self.assertEqual(question["type_name"], "填空")

    def test_pipe_delimited_answer_is_sent_to_each_editor(self):
        work.save_homework(self.client, QUESTION_ID,
                           {QUESTION_ID: "first|second"})
        self.assertEqual(self.client.data.get(EDITOR_1), "<p>first</p>")
        self.assertEqual(self.client.data.get(EDITOR_2), "<p>second</p>")

    def test_wrong_blank_count_is_rejected_before_request(self):
        with self.assertRaisesRegex(Exception, "2 个空"):
            work.save_homework(self.client, QUESTION_ID,
                               {QUESTION_ID: "only-one"})
        self.assertIsNone(self.client.data)

    def test_accepted_partial_draft_reports_second_blank(self):
        self.client.page = HTML.replace(f'name="{EDITOR_1}"></textarea>',
                                        f'name="{EDITOR_1}">&lt;p&gt;电压&lt;/p&gt;</textarea>')
        result = work.save_homework(self.client, QUESTION_ID, {QUESTION_ID: "电压|电流"})
        self.assertTrue(result["platform_accepted"])
        self.assertFalse(result["status"])
        self.assertEqual(self.client.reads, 1)
        self.assertEqual(self.client.data["pyFlag"], "1")
        rows = result["verification"]["items"]
        self.assertEqual([(r["question"], r["blank"], r["status"]) for r in rows],
                         [(1, 1, "matched"), (1, 2, "empty")])

    def test_non_json_needs_actual_matching_answers(self):
        self.client.json_response = False
        self.client.page = HTML.replace('></textarea>', '>&lt;p&gt;甲&lt;/p&gt;</textarea>')
        result = work.save_homework(self.client, QUESTION_ID, {QUESTION_ID: "甲|甲"})
        self.assertTrue(result["status"])
        self.assertIsNone(result["platform_accepted"])
        self.assertEqual(result["verification"]["counts"]["matched"], 2)
        self.client.page = "<html>会话已过期</html>"
        result = work.save_homework(self.client, QUESTION_ID, {QUESTION_ID: "甲|甲"})
        self.assertFalse(result["status"])

    def test_invalid_or_absent_choice_does_not_verify(self):
        work._WORK_CACHE[QUESTION_ID]["questions"] = [{"id": "q", "type": "0"}]
        with self.assertRaises(work.ChaoxingError):
            work.save_homework(self.client, QUESTION_ID, {"q": "１"})
        self.assertIsNone(self.client.data)
        page = '<div class="singleQuesId" data="q"><input type="radio" name="answerq" value="A"></div>'
        check = verify_draft(page, [{"id": "q", "type": "0"}], {}, {"answerq": "A"})
        self.assertEqual(check["items"][0]["status"], "empty")

    def test_missing_editor_is_unverifiable_and_rejected_post_skips_read(self):
        self.client.page = "<iframe></iframe>"
        result = work.save_homework(self.client, QUESTION_ID, {QUESTION_ID: "a|b"})
        self.assertEqual(result["verification"]["counts"]["unverifiable"], 2)
        self.client.accept = False
        result = work.save_homework(self.client, QUESTION_ID, {QUESTION_ID: "a|b"})
        self.assertEqual(result["verification"]["status"], "not_attempted")
        self.assertEqual(self.client.reads, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
