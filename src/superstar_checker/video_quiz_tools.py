"""注册视频互动题 MCP 工具，与作业暂存入口分开。"""

from typing import Any

from . import video_quiz


def register(mcp, get_client, guard, with_images):
    @mcp.tool()
    @guard
    def get_video_quizzes(course_id: str, class_id: str, cpi: str,
                          cursor: int = 0, max_chapters: int = 3) -> dict:
        """只读扫描视频互动题，含已完成章节和已通过视频。每批 1 到 10 节。
        将 next 传给 cursor 直到 complete，合并各批 videos，单列 errors 和 unknown。
        video_passed 表示视频任务点，score 是互动题成绩。all_correct 直接跳过。"""
        return video_quiz.scan(get_client(), course_id, class_id, cpi, cursor, max_chapters)

    @mcp.tool()
    @guard
    def get_video_quiz_questions(course_id: str, class_id: str, cpi: str,
                                 knowledge_id: str, video_id: str) -> Any:
        """只读查看视频弹题时间、题干、选项、配图、云端答案与逐题判定。
        knowledge_id、video_id 来自 get_video_quizzes。unknown 为待确认，勿当作错题。"""
        client = get_client()
        data = video_quiz.questions(client, course_id, class_id, cpi, knowledge_id, video_id)
        return with_images(client, data)

    @mcp.tool()
    @guard
    def answer_video_quiz(course_id: str, class_id: str, cpi: str, knowledge_id: str,
                          video_id: str, question_id: str, answer: str = "",
                          recheck: bool = False) -> dict:
        """向学习通实际提交一道视频互动题，按用户要求操作。先读题，question_id 取题目 id。
        单选、判断传选项字母，多选如 AC。已正确跳过。仅用户要求复核待确认题时传
        recheck=true 且省略 answer，会重交该题的原答案。回读失败时勿自动重发。"""
        return video_quiz.submit(get_client(), course_id, class_id, cpi, knowledge_id,
                                 video_id, question_id, answer, recheck)
