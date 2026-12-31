"""creator_import 合成数据测试：只验证渲染文本，不接触平台。"""

import unittest

from superstar_checker.creator_import import render_import
from superstar_checker.practice import PracticeQuestion, PracticeQuiz


def quiz_of(*questions):
    return PracticeQuiz(title="测试卷", questions=list(questions))


class RenderImportTests(unittest.TestCase):
    def test_single_choice_matches_import_layout(self):
        quiz = quiz_of(PracticeQuestion(
            type="单选", stem="中国五代十国时期编纂的词集是哪部？",
            choices=["《花间集》", "《诗经》", "《楚辞》"],
            answer="A", explanation="《花间集》成书于五代十国时期。"))
        text = render_import(quiz)
        lines = text.splitlines()
        self.assertEqual(lines[0], "1.【单选题】中国五代十国时期编纂的词集是哪部？")
        self.assertEqual(lines[1], "A.《花间集》")
        self.assertEqual(lines[2], "B.《诗经》")
        self.assertEqual(lines[3], "C.《楚辞》")
        self.assertEqual(lines[4], "答案：A")
        self.assertEqual(lines[5], "答案解析：《花间集》成书于五代十国时期。")

    def test_multiple_choice_and_blank_line_between_questions(self):
        quiz = quiz_of(
            PracticeQuestion(type="单选", stem="第一题题干",
                             choices=["甲", "乙"], answer="B", explanation="解析一"),
            PracticeQuestion(type="多选", stem="第二题题干",
                             choices=["甲", "乙", "丙"], answer="AC",
                             explanation="解析二"))
        text = render_import(quiz)
        self.assertIn("1.【单选题】第一题题干\nA.甲\nB.乙\n答案：B\n答案解析：解析一\n\n2.【多选题】第二题题干", text)
        self.assertEqual(text.splitlines()[-1], "答案解析：解析二")
        self.assertTrue(text.endswith("\n"))

    def test_judgement_uses_dui_cuo(self):
        quiz = quiz_of(
            PracticeQuestion(type="判断", stem="多音节是汉语的特性。",
                             answer="true", explanation="对"),
            PracticeQuestion(type="判断", stem="水在常温下是固体。",
                             answer="false", explanation="错"))
        text = render_import(quiz)
        self.assertIn("答案：对", text)
        self.assertIn("答案：错", text)

    def test_fill_blank_answers_joined_by_fullwidth_semicolon(self):
        quiz = quiz_of(PracticeQuestion(
            type="填空", stem="四季分别是___、___。",
            answer=["春", "夏"], explanation="按季节顺序填写。"))
        text = render_import(quiz)
        self.assertIn("四季分别是___、___。", text)
        self.assertIn("答案：春；夏", text)

    def test_short_answer(self):
        quiz = quiz_of(PracticeQuestion(
            type="简答", stem="网页的相关名词有哪些？",
            answer="Internet、WWW、URL。", explanation="列举常见名词即可。"))
        text = render_import(quiz)
        self.assertEqual(text.splitlines()[0], "1.【简答题】网页的相关名词有哪些？")
        self.assertIn("答案：Internet、WWW、URL。", text)

    def test_prefixes_and_decimal_numbers(self):
        for stem, choices in [("【名词解释】电压", ["甲", "乙"]), ("1.电压", ["甲", "乙"]),
                              ("电压", ["A.甲", "B.乙"])]:
            with self.subTest(stem=stem), self.assertRaisesRegex(ValueError, "第 1 题"):
                render_import(quiz_of(PracticeQuestion(type="单选", stem=stem, choices=choices,
                                                      answer="A", explanation="解析")))
        quiz = quiz_of(PracticeQuestion(type="判断", stem="1.5 V 小于 2 V。", answer="true", explanation="解析"))
        self.assertIn("1.5 V", render_import(quiz))

    def test_limit_counts_encoded_bytes_across_whole_quiz(self):
        choices = [letter + "字" * 1999 for letter in "ABCDEFGH"]
        quiz = quiz_of(*(PracticeQuestion(type="单选", stem=f"题干{i}", choices=choices,
                                         answer="A", explanation="解析") for i in range(50)))
        with self.assertRaisesRegex(ValueError, "2 MiB"):
            render_import(quiz)

    def test_multiline_stem_raises(self):
        quiz = quiz_of(PracticeQuestion(
            type="单选", stem="第一行\n第二行", choices=["甲", "乙"],
            answer="A", explanation="解析"))
        with self.assertRaisesRegex(ValueError, "题干含换行"):
            render_import(quiz)

    def test_multiline_choice_raises(self):
        quiz = quiz_of(PracticeQuestion(
            type="单选", stem="题干", choices=["甲\n乙", "丙"],
            answer="A", explanation="解析"))
        with self.assertRaisesRegex(ValueError, "选项 A含换行"):
            render_import(quiz)

    def test_multiline_explanation_raises(self):
        quiz = quiz_of(PracticeQuestion(
            type="判断", stem="题干", answer="true", explanation="第一\n第二"))
        with self.assertRaisesRegex(ValueError, "解析含换行"):
            render_import(quiz)

    def test_multiline_fill_answer_raises(self):
        quiz = quiz_of(PracticeQuestion(
            type="填空", stem="___、___", answer=["甲\n乙", "丙"], explanation="解析"))
        with self.assertRaisesRegex(ValueError, "填空答案第 1 空含换行"):
            render_import(quiz)


if __name__ == "__main__":
    unittest.main()
