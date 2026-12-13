import unittest
from contextlib import ExitStack
from unittest.mock import Mock, patch

from superstar_checker import inbox_archive as archive


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock()
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(archive.notice, "list_folders", return_value=[]))
        self.pages = stack.enter_context(patch.object(archive.notice, "raw_notice_page"))
        stack.enter_context(patch.object(archive.work, "list_courses", return_value=[
            {"course_id": 1, "class_id": 2, "cpi": 3, "name": "课程甲"}]))
        self.homeworks = stack.enter_context(patch.object(archive.work, "list_homeworks"))
        self.raw = {"idCode": "notification", "attachment": [{"att_web": {
            "examOrWork": "work", "courseId": 1, "clazzId": 2, "examOrWorkId": 4, "title": "作业甲"}}]}
        self.pages.return_value = ([self.raw], "", "")

    def test_no_writes_for_incomplete_or_preview(self):
        for status, preview, expected in [("未完成", False, "skipped"), ("待重做", False, "skipped"),
                                          ("待批阅", True, "ready")]:
            self.homeworks.return_value = [{"work_id": "4", "title": "作业甲", "status": status}]
            self.assertEqual(archive.archive(self.client, "notification", preview=preview)["status"], expected)
        self.client.request.assert_not_called()

    def test_mixed_attachments_stay_in_place(self):
        self.raw["attachment"].append({"att_web": {"examOrWork": "exam"}})
        self.assertEqual(archive.archive(self.client, "notification", preview=False)["status"], "skipped")
        self.homeworks.assert_not_called()
        self.client.request.assert_not_called()

    def test_existing_folder_and_readback(self):
        self.homeworks.return_value = [{"work_id": "4", "title": "作业甲", "status": "已完成"}]
        self.pages.side_effect = [([], "", ""), ([self.raw], "", ""), ([self.raw], "", ""), ([self.raw], "", "")]
        self.client.request.return_value.status_code = 200
        self.client.request.return_value.json.return_value = {"status": True}
        with patch.object(archive.notice, "list_folders", return_value=[{"name": archive.FOLDER_NAME, "uuid": "f"}]):
            self.assertEqual(archive.archive(self.client, "notification", preview=False)["status"], "archived")
            self.assertEqual(archive.archive(self.client, "notification", preview=False)["status"], "already_archived")
        self.client.request.assert_called_once()
        self.assertEqual(self.client.request.call_args.kwargs["data"], {"noticeIds": "notification", "folder_uuid": "f"})
