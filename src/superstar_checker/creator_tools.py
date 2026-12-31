"""「我教的课」建班、作业与试卷写入、题库导出的 MCP 入口。"""

from pydantic import StrictBool, StrictInt

from . import session_store
from .creator_authoring import Action, prepare_authoring
from .creator_import import read_import_text, write_import
from .export_files import find_export
from .practice import PracticeQuiz, read_quiz, resolve_duplicates


def register(mcp, get_client, guard, list_tool):
    from .smart_tools import register_smart
    register_smart(mcp, get_client, guard, list_tool)

    @mcp.resource("question-import://{kind}/{export_id}", mime_type="text/plain")
    def question_import_text(kind: str, export_id: str) -> str:
        """按 import_uri 读取本地导入文本（含答案），供用户手动导入。"""
        return read_import_text(kind, export_id)

    @list_tool
    @guard
    def create_exam_paper(course_name: str, quiz: PracticeQuiz, course_id: str = "",
                          points_per_question: StrictInt = 5, confirm: StrictBool = False,
                          keep_duplicates: StrictBool | None = None) -> dict:
        """在学习通「考试 → 试卷库」直接创建普通试卷供同号自测，不发放、不作答、不交卷。
        quiz.title 为卷名（最多 50 字），1–50 题，支持单选、多选、填空、判断、简答。每题 1–100 整数分，默认 5 分。
        默认预览，获授权才传 confirm=true。平台默认将新题存入题库。同名只核对，不覆盖。
        重题先问用户再传 keep_duplicates，默认建议保留。文档和题图用 smart_import_questions。
        verified 核对题目、答案、解析与分值；practice_ready 单独核对教师模拟页。中断先回读，勿自动重建。"""
        from .teacher_paper import create_exam_paper as create
        return create(get_client(), course_name, quiz, course_id, points_per_question, confirm, keep_duplicates)

    @list_tool
    @guard
    def get_teacher_paper(course_name: str, title: str, course_id: str = "", check_practice: bool = False) -> dict:
        """只读查询本人普通试卷的题量、总分和发放次数。check_practice=true 读取学习通「模拟学生作答」页，
        核对教师浏览模式、题号和分值，返回 practice_ready 和进入路径。不返回答案、不发放、不开考、不交卷。"""
        from .teacher_paper_read import get_teacher_paper as read
        return read(get_client(), course_name, title, course_id, check_practice)

    @list_tool
    @guard
    def create_course_class(course_name: str, class_name: str, course_id: str = "", confirm: StrictBool = False) -> dict:
        """直接在指定教师课程下手动新建空班，不导入或邀请学生。默认预览，授权建班才传 confirm=true。
        通过 verified、group 和 empty 核实实际结果，未核实请先 get_created_courses，不要重发。"""
        from .teacher_publish import create_class
        return create_class(get_client(), course_name, class_name, course_id, confirm)

    @list_tool
    @guard
    def publish_homework(course_name: str, title: str, work_id: str, class_id: str, class_name: str,
                         expected_count: int, course_id: str = "", end_time: str = "", confirm: StrictBool = False) -> dict:
        """学习通教师端发放作业，仅支持已核实的 0 人测试班。默认只查询目标与发放状态。
        work_id、expected_count 取自 get_teacher_homework；class_id、class_name 取自 get_created_courses。
        用户明确授权发放才传 confirm=true。按平台默认开始时间发放，截止时间为北京时间 YYYY-MM-DD HH:MM:SS，留空不限时。
        不代输发布密码。结果不明只能用 confirm=false 回读，禁止自动重发。"""
        from .teacher_publish import publish_homework as publish
        return publish(get_client(), course_name, title, work_id, class_id, class_name, expected_count,
                       course_id, end_time, confirm)

    @list_tool
    @guard
    def create_homework(course_name: str, quiz: PracticeQuiz, course_id: str = "", confirm: StrictBool = False,
                        keep_duplicates: StrictBool | None = None) -> dict:
        """直接向学习通教师作业库写入新作业，quiz.title 为作业名，questions 支持单选、多选、判断、填空、简答。
        默认预检，用户要求创建时传 confirm=true。只保存，不发布。已有同名作业只核验，不覆盖。
        重题先问用户再传 keep_duplicates，默认建议保留。文档和题图用 smart_import_questions。
        verified=true 已逐题核对题干、选项、答案和解析。写入中断先回读，不能自动重发。"""
        from .teacher_homework import create_homework as create
        return create(get_client(), course_name, quiz, course_id, confirm, keep_duplicates)

    @list_tool
    @guard
    def get_teacher_homework(course_name: str, title: str, course_id: str = "",
                             include_publication: bool = False) -> dict:
        """按标题回读学习通教师作业库里的作业编号、题量和分值。can_publish 仅代表有发布入口。
        include_publication=true 额外回读各班发放标记，published=null 表示该班状态未知。"""
        from .teacher import check_name
        from .teacher_homework import Homework
        from .teacher_publish import publication_status
        api = Homework(get_client(), course_name, course_id)
        row = api.library(check_name(title))
        if row and include_publication:
            row['classes'] = publication_status(api, row)
        return {'found': bool(row), 'homework': row}

    @list_tool
    @guard
    def get_created_courses() -> dict:
        """只读列出学习通「我教的课」及班级，包括学生自建后显示在此处的课程。
        complete=false 时只查到部分记录。listed_as_student 指同号是否也列在该班在读课程中，不保证能作答。
        查自己作为学生加入的班级或待办请用 get_courses 或 get_todos。"""
        from .creator_courses import list_created_courses
        client = get_client()
        client.ensure_login()
        return list_created_courses(client)

    @list_tool
    @guard
    def prepare_course_authoring(action: Action, course_name: str, course_id: str = "", title: str = "",
                                 folder: str = "", quiz: PracticeQuiz | None = None, expected_count: int = 0) -> dict:
        """兼容旧版的只读步骤预览，不写入学习通。建作业用 create_homework，组卷用 create_exam_paper。
        course 仅查重并提示在手机学习通建课；chapter 加章节给 title；import 导题给 folder 和 quiz。
        homework 作业、exam 试卷给 title、folder 和 quiz，或省略 quiz 并传 expected_count 复用已有题库。
        self_test 仅预览路径；已有卷用 get_teacher_paper(check_practice=true) 核对模拟页。
        教师列表同名时另给 course_id。browser_required 表示未写入，不得自动改用浏览器。
        browser_steps 仅为人工操作参考。import_text 含答案，勿直接展示。"""
        return prepare_authoring(get_client(), action, course_name, course_id=course_id, title=title,
                                 folder=folder, quiz=quiz, expected_count=expected_count)

    @list_tool
    @guard
    def export_question_import(quiz: PracticeQuiz | None = None, practice_id: str = "",
                               keep_duplicates: StrictBool | None = None) -> dict:
        """为学习通「题库 → 批量导入 → 智能导入」生成本机 TXT，含答案和解析。
        传 create_practice_quiz 返回的 practice_id，或直接传同格式的 quiz，二选一。
        题干、选项、答案、解析均用单行文本，填空每空用 ___。不登录、不上传、不创建或发布作业。
        重题先询问再传 keep_duplicates。按 import_uri 可读取文本；仅请求本地文件时只给文件入口。"""
        if (quiz is not None) == bool(practice_id):
            raise ValueError("请提供 quiz 或 practice_id 中的一项")
        if quiz is None:
            root = session_store.STORE_DIR / "exports" / "practice"
            quiz = read_quiz(find_export(root, practice_id, "json"))
        quiz, prompt = resolve_duplicates(quiz, keep_duplicates)
        return prompt or write_import(quiz)
