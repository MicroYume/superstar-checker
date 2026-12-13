"""合成视频时间轴，覆盖只读扫描、逐题写入、回读和后台进度。"""

import json
import unittest
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import httpx
from mcp.shared.memory import create_connected_server_and_client_session

from superstar_checker import server, session_store, study, video_quiz as quiz
from superstar_checker.client import ChaoxingClient, ChaoxingError, SessionExpired


COURSE = ("course", "class", "cpi")
VIDEO = (*COURSE, "chapter", "movie")
ATT = {"type": "video", "mid": "movie", "objectId": "content", "isPassed": True,
       "property": {"name": "合成视频"}}


def exercise(key, kind, seconds, saved=""):
    return {"resourceId": key, "questionType": kind, "startTime": seconds,
            "description": "样例题干", "memberinfo": "private-fixture",
            "interactiveQuestionCount": 3, "answerContent": saved, "answered": False,
            "options": [{"name": k, "description": "选项" + k} for k in "AB"]}


class VideoQuizTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory()))
        stack.enter_context(patch.object(session_store, "STORE_DIR", self.root))
        stack.enter_context(patch.object(session_store, "load", return_value=None))
        transport = stack.enter_context(httpx.Client(transport=httpx.MockTransport(self.route)))
        with patch("superstar_checker.client.httpx.Client", return_value=transport):
            self.client = ChaoxingClient(min_interval=0)
        self.client._uid = "fixture-user"
        stack.enter_context(patch.object(self.client, "ensure_login"))
        stack.enter_context(patch.object(server, "get_client", return_value=self.client))
        self.cards = stack.enter_context(patch.object(study, "fetch_card_attachments",
                                                      return_value=([dict(ATT)], {})))
        self.rows = [exercise(11, "单选题", 7), exercise(22, "多选题", 23), exercise(33, "判断题", 51)]
        self.expected = {11: "A", 22: "A,B", 33: "B"}
        self.score = None
        self.writes = []
        self.queries = 0
        self.fault = ""

    def route(self, request):
        path, params = request.url.path, request.url.params
        if path == "/figure.png":
            return httpx.Response(200, content=b"img", headers={"Content-Type": "image/png"})
        self.assertEqual(request.url.host, "mooc1.chaoxing.com")
        self.assertEqual(request.headers["Referer"], study.PLAYER_REFERER)
        self.assertEqual(request.method, "GET")
        self.assertEqual(params["classid"], "class")
        self.assertEqual(params["cpi"], "cpi")
        if path == "/mooc-ans/richvideo/initdatawithviewerV2":
            self.assertEqual(params["mid"], "movie")
            self.assertEqual(params["courseid"], "course")
            if self.fault == "readback" and self.writes:
                return httpx.Response(500)
            if self.fault == "redirect":
                return httpx.Response(302, headers={"location": "https://example.org"})
            return httpx.Response(200, json=[{"style": "PPT", "datas": []},
                                             {"style": "InteractiveQuiz", "datas": self.rows[1:]},
                                             {"style": "InteractiveQuiz", "datas": self.rows[:1]}])
        self.assertEqual(params["memberinfo"], "private-fixture")
        key = int(params["eventid"])
        if path == "/mooc-ans/question/quiz-rightcount":
            self.queries += 1
            if self.fault == "score":
                return httpx.Response(200, text="<html>missing</html>")
            n = sum(q["answerContent"] == self.expected[q["resourceId"]] for q in self.rows)
            return httpx.Response(200, json={"status": True, "rightAnswerCount":
                                             n if self.score is None else self.score})
        self.assertEqual(path, "/mooc-ans/question/quiz-validation")
        self.assertEqual(params["objectid"], "content")
        answer = params["answerContent"]
        self.writes.append((key, answer))
        if self.fault == "timeout":
            raise httpx.ReadTimeout("private-fixture")
        if self.fault == "rejected":
            return httpx.Response(200, json={"status": False, "isRight": True})
        row = next(r for r in self.rows if r["resourceId"] == key)
        if self.fault != "mismatch":
            row["answerContent"] = answer
        if self.fault == "editing":
            row["description"] += "发生变化"
        response = {"status": True, "showAnswer": 0}
        if self.fault != "no-verdict":
            response["isRight"] = self.expected[key] == answer
        return httpx.Response(200, json=response)

    def read(self):
        return quiz.questions(self.client, *VIDEO)

    def submit(self, key, answer="", recheck=False):
        return quiz.submit(self.client, *VIDEO, str(key), answer, recheck)

    def fill(self, *values):
        for row, value in zip(self.rows, values):
            row["answerContent"] = value

    def test_full_score_skips_despite_false_answered(self):
        self.fill("A", "A,B", "B")
        data = self.read()
        self.assertEqual(data["score"]["state"], "all_correct")
        self.assertEqual([q["start_seconds"] for q in data["questions"]], [7, 23, 51])
        self.assertTrue(all(q["status"] == "correct" for q in data["questions"]))
        self.assertEqual(self.queries, 1)
        self.assertEqual(self.submit(11, "B")["action"], "skipped")
        self.assertEqual(self.submit(33, recheck=True)["action"], "skipped")
        self.assertNotIn("private-fixture", json.dumps(data))
        self.assertEqual(self.writes, [])

    def test_scan_includes_finished_and_non_job_chapters(self):
        chapters = [{"knowledge_id": k, "title": k, "finished": True, "job_count": 0}
                    for k in ("first", "second")]
        with patch.object(study, "fetch_chapters", return_value=chapters):
            result = quiz.scan(self.client, *COURSE, max_chapters=1)
            self.assertFalse(result["complete"])
            self.assertTrue(result["videos"][0]["video_passed"])
            self.assertEqual(result["videos"][0]["score"]["unanswered"], ["11", "22", "33"])
            self.cards.side_effect = ChaoxingError("private-fixture")
            second = quiz.scan(self.client, *COURSE, cursor=result["next"])
            self.assertTrue(second["complete"])
            self.assertEqual(second["errors"][0]["knowledge_id"], "second")
            self.assertNotIn("private-fixture", str(second))
        self.assertFalse(self.writes)

    def test_saved_subset_matches_correct_count(self):
        self.fill("A", "", "B")
        data = self.read()
        self.assertEqual([q["status"] for q in data["questions"]], ["correct", "unanswered", "correct"])
        self.assertEqual(data["score"]["right"], 2)
        self.assertEqual(self.submit(11, "B")["action"], "skipped")
        self.assertFalse(self.writes)

    def test_actual_verdict_and_correction(self):
        result = self.submit(11, "B")
        self.assertEqual(result["status"], "incorrect")
        self.assertTrue(result["verified"])
        self.assertFalse(result["is_right"])
        self.assertEqual(self.submit(11, "B")["action"], "skipped")
        self.assertTrue(self.submit(11, "A")["is_right"])
        self.assertTrue(self.submit(22, "ba")["is_right"])
        self.assertEqual(self.submit(33, "B")["score"]["state"], "all_correct")
        self.assertEqual(self.writes, [(11, "B"), (11, "A"), (22, "A,B"), (33, "B")])

    def test_only_explicit_recheck_submits_and_resolves_remaining(self):
        self.fill("A", "B", "")
        self.assertEqual(self.read()["score"]["unknown"], ["11", "22"])
        with self.assertRaises(ChaoxingError):
            self.submit(11, "B")
        self.assertFalse(self.writes)
        self.assertFalse(self.submit(22, recheck=True)["is_right"])
        data = self.read()["questions"]
        self.assertEqual(data[0]["evidence"], "inferred")
        self.assertEqual(data[1]["evidence"], "record")
        self.assertEqual(self.submit(11, recheck=True)["action"], "skipped")
        self.assertEqual(self.writes, [(22, "B")])

    def test_record_scope_and_content_invalidation(self):
        self.fill("A", "B", "")
        self.submit(11, recheck=True)
        self.assertEqual(self.read()["questions"][0]["evidence"], "record")
        record, = self.root.rglob("*.json")
        self.assertEqual(set(json.loads(record.read_text())), {"fingerprint", "right"})
        self.client._uid = "other-fixture"
        self.assertEqual(self.read()["score"]["unknown"], ["11", "22"])
        self.client._uid = "fixture-user"
        for idx in range(5):
            args = list(VIDEO)
            args[idx] = "other"
            with patch.object(quiz, "_read", return_value=([quiz._question(q) for q in self.rows], 1)):
                with patch.dict(self.cards.return_value[0][0], mid=args[-1]):
                    self.assertEqual(quiz.questions(self.client, *args)["score"]["unknown"], ["11", "22"])
        self.score = 1
        for change in ({"description": "新题干"}, {"options": self.rows[0]["options"][::-1]},
                       {"answerContent": "B"}):
            with patch.dict(self.rows[0], change):
                self.assertEqual(self.read()["score"]["unknown"], ["11", "22"])

    def test_invalid_request_never_writes(self):
        for args in [(44, "A"), (11, ""), (11, "AB"), (33, "true"), (22, "AA"),
                     (22, "C"), (11, "A", True), (33, "", True)]:
            with self.subTest(args=args), self.assertRaises(ChaoxingError):
                self.submit(*args)
        self.cards.return_value = ([ATT], {"userid": "other-user"})
        with self.assertRaises(ChaoxingError):
            self.submit(11, "A")
        self.assertFalse(self.writes)

    def test_timeline_and_score_missing_or_inconsistent(self):
        self.fill("B", "A,B", "")
        self.score = 3
        self.assertEqual(self.read()["score"]["state"], "unknown")
        self.score = 1
        with patch.dict(self.rows[0], interactiveQuestionCount=4):
            self.assertEqual(self.read()["score"]["unknown"], ["11", "22"])
        with patch.dict(self.rows[0], answerContent=None):
            self.assertEqual(self.read()["score"]["state"], "unknown")
        self.fault = "score"
        self.assertEqual(self.read()["score"]["unknown"], ["11", "22"])
        self.fault = "redirect"
        with self.assertRaises(SessionExpired):
            self.read()
        self.assertFalse(self.writes)

    def test_record_conflicting_with_total_stays_unknown(self):
        self.fill("A", "B", "")
        self.submit(11, recheck=True)
        self.score = 0
        data = self.read()
        self.assertEqual(data["score"]["unknown"], ["11", "22"])
        self.assertEqual(data["score"]["state"], "unknown")

    def test_no_automatic_retry_or_cache_on_uncertain_write(self):
        for fault in ("timeout", "rejected", "readback", "mismatch", "editing", "no-verdict"):
            with self.subTest(fault=fault):
                self.fill("", "", "")
                self.fault = fault
                self.writes.clear()
                result = self.submit(11, "A")
                self.assertEqual(result["status"], "unknown")
                self.assertNotIn("private-fixture", str(result))
                self.assertEqual(len(self.writes), 1)
                self.assertFalse(list(self.root.rglob("*.json")))

    def test_stale_total_after_write_is_not_full_credit(self):
        self.fill("A", "A,B", "")
        self.score = 3
        result = self.submit(33, "A")
        self.assertTrue(result["verified"])
        self.assertFalse(result["is_right"])
        self.assertEqual(result["score"]["state"], "unknown")
        self.assertEqual(result["status"], "unknown")
        self.assertFalse(list(self.root.rglob("*.json")))

    def test_account_switch_before_write(self):
        def switch():
            if self.queries:
                self.client._uid = "other-user"
        self.client.ensure_login.side_effect = switch
        with self.assertRaises(ChaoxingError):
            self.submit(11, "A")
        self.assertFalse(self.writes)

    def test_background_reports_pending_quiz_without_replaying_passed_video(self):
        chapter = {"finished": False, "job_count": 2, "title": "单元", "knowledge_id": "chapter"}
        with (patch.object(study, "load_state", return_value=None), patch.object(study, "_save_state"),
              patch.object(study, "fetch_chapters", return_value=[chapter]),
              patch.object(study, "_study_media") as play):
            manager = study.StudyManager()
            manager._stop = Mock()
            manager._stop.is_set.return_value = False
            manager._state = {"running": True, "results": [], "video_quizzes": []}
            manager._run(self.client, *COURSE)
            report = manager.status()
        play.assert_not_called()
        self.assertEqual(report["video_quizzes"][0]["score"]["answered"], 0)
        self.assertIn("互动题待核对", report["state"])
        self.assertEqual(report["recent"][0]["results"][0]["status"], "skipped")
        self.assertFalse(self.writes)

    def test_score_read_failure_does_not_interrupt_playback(self):
        self.fault = "score"
        with patch.object(study, "_study_media", return_value={"status": "passed"}) as play:
            result, = study.study_attachments(self.client, *VIDEO[:4], [{**ATT, "isPassed": False}])
        play.assert_called_once()
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["video_quiz"]["state"], "unknown")
        self.assertFalse(self.writes)

    async def test_mcp_images_question_ids_and_explicit_submit(self):
        self.rows[0]["description"] = '<span data-latex="y+1"></span><img src="/figure.png">'
        self.rows[0]["options"][1]["description"] = '<img src="/figure.png">'
        args = dict(zip(("course_id", "class_id", "cpi", "knowledge_id", "video_id"), VIDEO))
        async with create_connected_server_and_client_session(server.mcp) as mcp:
            names = {tool.name for tool in (await mcp.list_tools()).tools}
            self.assertTrue({"get_video_quizzes", "get_video_quiz_questions", "answer_video_quiz"} <= names)
            data = await mcp.call_tool("get_video_quiz_questions", args)
            self.assertEqual(sum(block.type == "image" for block in data.content), 2)
            first = data.structuredContent["questions"][0]
            self.assertIn("y+1", first["stem"])
            self.assertIn("[图1]", first["stem"])
            self.assertEqual(first["options"][1], {"name": "B", "text": "[图2]"})
            self.assertFalse(self.writes)
            response = await mcp.call_tool("answer_video_quiz", {**args, "question_id": first["id"], "answer": "A"})
            self.assertFalse(response.isError)
            result = response.structuredContent or json.loads(response.content[0].text)
            self.assertTrue(result["verified"])
            self.assertTrue(result["is_right"])
