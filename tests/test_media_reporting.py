import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from superstar_checker import study


class MediaReportingTests(unittest.TestCase):
    def test_start_and_resume_report_before_waiting(self):
        for checkpoint in (0, 12):
            with self.subTest(checkpoint=checkpoint):
                elapsed = [0]
                reports = []

                def sleep(seconds):
                    elapsed[0] += seconds

                def report(client, ctx, attachment, meta, playing, state):
                    reports.append((elapsed[0], playing, state))
                    return {"isPassed": state == 4 and reports[0] == (0, checkpoint, 3)}

                attachment = {"type": "video", "playTime": checkpoint * 1000}
                with (patch.object(study, "_video_meta", return_value={"duration": 120}),
                      patch.object(study, "_report_log", side_effect=report),
                      patch.object(study.time, "time", side_effect=lambda: elapsed[0]),
                      patch.object(study.time, "monotonic", side_effect=lambda: elapsed[0]),
                      patch.object(study.time, "sleep", side_effect=sleep)):
                    result = study._study_media(None, {}, attachment, "短视频")

                self.assertEqual(reports[0], (0, checkpoint, 3))
                self.assertEqual(reports[-1][:2], (120 - checkpoint, 120))
                self.assertEqual(result["status"], "passed")

    def test_finishing_scan_keeps_failed_items_visible(self):
        chapter = {"finished": False, "job_count": 1, "title": "第一章", "knowledge_id": "1"}
        failed = {"knowledge_id": "1", "summary": "0/1", "results": [{"status": "failed"}]}
        with (patch.object(study, "load_state", return_value=None),
              patch.object(study, "_save_state"),
              patch.object(study, "fetch_chapters", return_value=[chapter]),
              patch.object(study, "study_knowledge", return_value=failed)):
            manager = study.StudyManager()
            manager._stop = Mock()
            manager._stop.is_set.return_value = False
            manager._state = {"running": True, "results": []}
            manager._run(None, "course", "class", "cpi")

            self.assertEqual(manager.status()["state"], "有任务未通过")

    def test_confirmed_on_refresh_or_retried_only_once(self):
        original = {"type": "video", "jobid": "fixture", "playTime": 0}
        failure = {"name": "视频", "status": "failed", "reason": "unconfirmed"}
        for passed in (True, False):
            with self.subTest(passed=passed):
                refreshed = {**original, "isPassed": passed, "playTime": 60_000}
                with (patch.object(study, "_study_media",
                                   side_effect=lambda *args: dict(failure)) as play,
                      patch.object(study, "fetch_card_attachments",
                                   return_value=([refreshed], {})) as refresh):
                    result = study.study_attachments(
                        SimpleNamespace(uid="fixture"), "c", "a", "p", "k", [original])
                refresh.assert_called_once()
                self.assertEqual(play.call_count, 1 if passed else 2)
                self.assertEqual(result[0]["status"], "passed" if passed else "failed")
                if not passed:
                    self.assertEqual(play.call_args.args[2], refreshed)


if __name__ == "__main__":
    unittest.main()
