"""creator_courses 合成数据测试：只验证解析逻辑，不接触真实平台。"""

import unittest
from unittest.mock import Mock, patch

from superstar_checker.client import ChaoxingError
from superstar_checker.creator_courses import list_created_courses, parse_created_courses


def teacher_body(course_id=900, name="模拟教学课程", cpi=901, clazz=None, has_more=False,
                dtype="Course", roletype=1):
    """构造一个标准教师频道响应。"""
    if clazz is None:
        clazz = [{"clazzId": 902, "clazzName": "默认班级", "clazzStudentCount": 0, "state": 0}]
    content = {
        "dtype": dtype,
        "roletype": roletype,
        "id": course_id,
        "name": name,
        "cpi": cpi,
        "isFiled": 0,
        "coursestate": 0,
        "person": {"data": [{"userid": "demo"}]},
        "clazz": clazz,
    }
    return {"result": 1, "hasMore": has_more, "channelList": [{"cataName": "课程", "cataid": "100000002", "content": content}]}


class ParseCreatedCoursesTests(unittest.TestCase):
    def test_basic_teacher_course(self):
        result = parse_created_courses(teacher_body())
        self.assertEqual(result["count"], 1)
        self.assertTrue(result["complete"])
        course = result["courses"][0]
        self.assertEqual(course["course_id"], "900")
        self.assertEqual(course["name"], "模拟教学课程")
        self.assertEqual(len(course["classes"]), 1)
        cls = course["classes"][0]
        self.assertEqual(cls["class_id"], "902")
        self.assertEqual(cls["name"], "默认班级")
        self.assertEqual(cls["student_count"], 0)

    def test_student_identity_requires_active_matching_course_and_class(self):
        for course, group, retired, more, expected in [(900, 902, 0, False, True), (901, 902, 0, False, False),
                (900, 903, 0, False, False), (900, 902, 1, False, False), (900, 903, 0, True, None)]:
            with self.subTest(course=course, group=group, retired=retired, more=more):
                body = teacher_body(has_more=more)
                body["channelList"].append({"content": {"id": group, "roletype": "3", "isretire": retired,
                    "course": {"data": [{"id": str(course), "name": "模拟教学课程"}]}}})
                cls = parse_created_courses(body)["courses"][0]["classes"][0]
                self.assertIs(cls["listed_as_student"], expected)

    def test_roletype_string_one_accepted(self):
        result = parse_created_courses(teacher_body(roletype="1"))
        self.assertEqual(result["count"], 1)

    def test_missing_dtype_skipped(self):
        body = teacher_body()
        del body["channelList"][0]["content"]["dtype"]
        result = parse_created_courses(body)
        self.assertEqual(result["count"], 0)

    def test_wrong_dtype_skipped(self):
        result = parse_created_courses(teacher_body(dtype="Other"))
        self.assertEqual(result["count"], 0)

    def test_student_role_skipped(self):
        body = teacher_body()
        body["channelList"].append({"content": {"id": 1, "cpi": 2, "roletype": 3,
                                                "course": {"data": [{"id": 3, "name": "学生课程"}]}}})
        result = parse_created_courses(body)
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["courses"][0]["course_id"], "900")

    def test_has_more_false_string_is_complete(self):
        result = parse_created_courses(teacher_body(has_more="false"))
        self.assertTrue(result["complete"])

    def test_invalid_pagination_or_class_structure_is_incomplete(self):
        for flag in ("", [], {}, "unknown"):
            with self.subTest(flag=flag):
                self.assertFalse(parse_created_courses(teacher_body(has_more=flag))["complete"])
        self.assertFalse(parse_created_courses(teacher_body(clazz=[None]))["complete"])

    def test_invalid_roles_do_not_select_a_teacher(self):
        for role in (True, [], {}, None, 1.5):
            with self.subTest(role=role):
                self.assertEqual(parse_created_courses(teacher_body(roletype=role))["count"], 0)

    def test_has_more_true_is_incomplete(self):
        result = parse_created_courses(teacher_body(has_more=True))
        self.assertFalse(result["complete"])

    def test_missing_has_more_is_incomplete(self):
        body = teacher_body()
        del body["hasMore"]
        result = parse_created_courses(body)
        self.assertFalse(result["complete"])

    def test_broken_teacher_record_marks_incomplete(self):
        body = teacher_body()
        del body["channelList"][0]["content"]["id"]
        result = parse_created_courses(body)
        self.assertFalse(result["complete"])
        self.assertEqual(result["count"], 0)

    def test_duplicate_course_merges_classes(self):
        body = teacher_body(course_id=900, clazz=[{"clazzId": 902, "clazzName": "A", "clazzStudentCount": 10}])
        body["channelList"].append({"content": {
            "dtype": "Course", "roletype": 1, "id": 900, "name": "模拟教学课程",
            "cpi": 901, "isFiled": 0, "coursestate": 0,
            "person": {"data": []},
            "clazz": [{"clazzId": 903, "clazzName": "B", "clazzStudentCount": 20}],
        }})
        result = parse_created_courses(body)
        self.assertEqual(result["count"], 1)
        ids = {c["class_id"] for c in result["courses"][0]["classes"]}
        self.assertEqual(ids, {"902", "903"})

    def test_duplicate_class_id_deduped(self):
        clazz = [
            {"clazzId": 902, "clazzName": "班级A", "clazzStudentCount": 10},
            {"clazzId": 902, "clazzName": "班级B", "clazzStudentCount": 20},
        ]
        result = parse_created_courses(teacher_body(clazz=clazz))
        classes = result["courses"][0]["classes"]
        self.assertEqual(len(classes), 1)
        self.assertEqual(classes[0]["name"], "班级A")

    def test_missing_student_count_is_none(self):
        clazz = [{"clazzId": 902, "clazzName": "班"}]
        result = parse_created_courses(teacher_body(clazz=clazz))
        self.assertIsNone(result["courses"][0]["classes"][0]["student_count"])

    def test_invalid_student_count_is_none(self):
        clazz = [{"clazzId": 902, "clazzName": "班", "clazzStudentCount": "abc"}]
        result = parse_created_courses(teacher_body(clazz=clazz))
        self.assertIsNone(result["courses"][0]["classes"][0]["student_count"])

    def test_negative_student_count_is_none(self):
        clazz = [{"clazzId": 902, "clazzName": "班", "clazzStudentCount": -5}]
        result = parse_created_courses(teacher_body(clazz=clazz))
        self.assertIsNone(result["courses"][0]["classes"][0]["student_count"])

    def test_empty_class_list(self):
        result = parse_created_courses(teacher_body(clazz=[]))
        self.assertEqual(result["courses"][0]["classes"], [])

    def test_missing_class_list(self):
        body = teacher_body()
        del body["channelList"][0]["content"]["clazz"]
        result = parse_created_courses(body)
        self.assertEqual(result["courses"][0]["classes"], [])

    def test_non_list_clazz_treated_as_empty(self):
        body = teacher_body()
        body["channelList"][0]["content"]["clazz"] = "not a list"
        result = parse_created_courses(body)
        self.assertEqual(result["courses"][0]["classes"], [])

    def test_non_dict_clazz_item_skipped(self):
        clazz = ["bad", None, {"clazzId": 902, "clazzName": "好班", "clazzStudentCount": 1}]
        result = parse_created_courses(teacher_body(clazz=clazz))
        classes = result["courses"][0]["classes"]
        self.assertEqual(len(classes), 1)
        self.assertEqual(classes[0]["class_id"], "902")

    def test_missing_clazz_id_skipped(self):
        clazz = [{"clazzName": "无ID", "clazzStudentCount": 1}]
        result = parse_created_courses(teacher_body(clazz=clazz))
        self.assertEqual(result["courses"][0]["classes"], [])

    def test_result_not_one_raises(self):
        body = {"result": 0, "channelList": []}
        with self.assertRaisesRegex(ChaoxingError, "未返回成功状态"):
            parse_created_courses(body)

    def test_body_not_dict_raises(self):
        with self.assertRaisesRegex(ChaoxingError, "不是 dict"):
            parse_created_courses([1, 2, 3])

    def test_missing_channel_list_raises(self):
        with self.assertRaisesRegex(ChaoxingError, "缺少 channelList"):
            parse_created_courses({"result": 1, "hasMore": False})

    def test_non_list_channel_list_raises(self):
        with self.assertRaisesRegex(ChaoxingError, "缺少 channelList"):
            parse_created_courses({"result": 1, "hasMore": False, "channelList": "bad"})

    def test_empty_channel_list(self):
        body = {"result": 1, "hasMore": False, "channelList": []}
        result = parse_created_courses(body)
        self.assertEqual(result["count"], 0)
        self.assertEqual(result["courses"], [])
        self.assertTrue(result["complete"])

    def test_non_dict_channel_skipped(self):
        body = {"result": 1, "hasMore": False, "channelList": ["bad", None, 42]}
        result = parse_created_courses(body)
        self.assertEqual(result["count"], 0)

    def test_non_dict_content_skipped(self):
        body = {"result": 1, "hasMore": False, "channelList": [{"content": "not a dict"}]}
        result = parse_created_courses(body)
        self.assertEqual(result["count"], 0)

    def test_multiple_teacher_courses(self):
        body = teacher_body(course_id=900, name="课A")
        body["channelList"].append({"content": {
            "dtype": "Course", "roletype": 1, "id": 901, "name": "课B",
            "cpi": 902, "isFiled": 0, "coursestate": 0,
            "person": {"data": []},
            "clazz": [{"clazzId": 903, "clazzName": "班B", "clazzStudentCount": 5}],
        }})
        result = parse_created_courses(body)
        self.assertEqual(result["count"], 2)
        ids = [c["course_id"] for c in result["courses"]]
        self.assertIn("900", ids)
        self.assertIn("901", ids)

    def test_numeric_ids_converted_to_string(self):
        body = teacher_body(course_id=123, cpi=456)
        body["channelList"][0]["content"]["clazz"] = [
            {"clazzId": 789, "clazzName": "数班", "clazzStudentCount": 3}
        ]
        result = parse_created_courses(body)
        course = result["courses"][0]
        self.assertEqual(course["course_id"], "123")
        self.assertEqual(course["classes"][0]["class_id"], "789")

    def test_whitespace_trimmed(self):
        body = teacher_body(name="  带空格  ")
        body["channelList"][0]["content"]["clazz"] = [
            {"clazzId": 902, "clazzName": "  班级  ", "clazzStudentCount": 0}
        ]
        result = parse_created_courses(body)
        self.assertEqual(result["courses"][0]["name"], "带空格")
        self.assertEqual(result["courses"][0]["classes"][0]["name"], "班级")

    def test_no_person_data_does_not_break(self):
        body = teacher_body()
        body["channelList"][0]["content"]["person"] = {"data": []}
        result = parse_created_courses(body)
        self.assertEqual(result["count"], 1)

    def test_missing_person_does_not_break(self):
        body = teacher_body()
        del body["channelList"][0]["content"]["person"]
        result = parse_created_courses(body)
        self.assertEqual(result["count"], 1)


class ListCreatedCoursesTests(unittest.TestCase):
    def test_calls_read_course_response(self):
        client = Mock()
        body = teacher_body()
        with patch("superstar_checker.creator_courses.read_course_response", return_value=body):
            result = list_created_courses(client)
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["courses"][0]["course_id"], "900")

    def test_propagates_error(self):
        client = Mock()
        with patch("superstar_checker.creator_courses.read_course_response",
                   side_effect=ChaoxingError("网络错误")):
            with self.assertRaisesRegex(ChaoxingError, "网络错误"):
                list_created_courses(client)


if __name__ == "__main__":
    unittest.main()
