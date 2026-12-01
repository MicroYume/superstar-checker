"""Offline regression case for rich questions and per-blank answer submission."""

import unittest
from types import SimpleNamespace

from superstar_checker.decode import parse_work_page
from superstar_checker import work


QUESTION_ID = "215299875"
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

    def request(self, method, url, **kwargs):
        self.data = kwargs["data"]
        return SimpleNamespace(
            status_code=200,
            text='{"status":true}',
            json=lambda: {"status": True},
        )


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


if __name__ == "__main__":
    unittest.main(verbosity=2)
