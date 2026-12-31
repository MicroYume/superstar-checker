"""学习通教师端旧版只读预检与人工操作参考。"""

from typing import Literal

from .client import ChaoxingError
from .creator_courses import list_created_courses
from .creator_import import import_counts, render_import
from .practice import PracticeQuiz

Action = Literal["course", "chapter", "import", "homework", "exam", "self_test"]

_ROUTES = {
    "chapter": ["章节 → 编辑章节。先查重并核对可见范围。新增同级目录可能立即写入正式目录，私密状态不明就停止，不要试点。",
                "仅在确认可私密新增时新建顶级章节，按 title 命名，回到章节目录核对，勿重复新增。"],
    "homework": ["作业 → 作业库，先检查同名作业。新建作业 → 手动创建，输入 title。",
                 "选题 → 从题库选题，进入 folder，逐题核对后只选本次题目，完成选题。",
                 "核对题量和总分，只点「保存」。回读作业库的标题、题量和总分，检查是否下发到班级。"],
    "exam": ["考试 → 试卷库，检查是否有同名卷。新建考试 → 手动创建试卷 → 下一步，按 title 填写标题。",
             "选题 → 从题库选题，进入 folder 只选指定题，点「完成选题」。检查各题分值、题量及总分。",
             "点「完成」，仅在确认框只询问完成创建且题量、总分正确时点「确定」。不要发布。",
             "回读试卷库的标题、题量、总分和发放次数，分开报告试卷入库和班级考试状态。"],
    "self_test": ["考试 → 试卷库，按 title 唯一定位试卷，点标题进入试卷详情，保持「显示答案」关闭。",
                  "点击「模拟学生作答」（繁体：模擬學生作答），核对作答控件、题量和总分，停在第一题交给用户。",
                  "不替用户选答案、翻题或交卷，无需发给班级。找不到模拟入口就报告卡点，禁止改为发布。"],
}
_IMPORT = ["题库 → 查看 folder。不存在才新建独立文件夹。同名目录先核对内容，已入库的题不要重复导入，混有其他题则停止。",
           "批量导入 → 智能导入，关闭自动新增知识点。原样粘贴 import_text，点「识别」。",
           "核对识别有误为 0、expected_count、type_counts、blank_counts 和逐题题干、选项、答案、解析。不同则停在预览。",
           "确认无误后点「加入题库」，选择 folder，只保存一次。回到该文件夹核对新增题的数量和内容。"]


def _target(client, name, course_id, creating):
    client.ensure_login()
    result = list_created_courses(client)
    matches = [c for c in result["courses"] if c["name"] == name]
    if creating:
        if matches or not result["complete"]:
            raise ChaoxingError("已有同名课程或教师列表不完整，停止新建，请先核对我教的课。")
        return {"name": name}
    if course_id:
        matches = [c for c in matches if c["course_id"] == course_id]
    if not matches:
        raise ChaoxingError("我教的课中没有匹配的目标，先用 get_created_courses 核对课程名和编号。")
    if len(matches) != 1 or (not result["complete"] and not course_id):
        raise ChaoxingError("同名课程或教师列表不完整，请核实后指定 course_id。")
    return {"name": name, "course_id": matches[0]["course_id"]}


def prepare_authoring(client, action: Action, course_name: str, *, course_id: str = "", title: str = "",
                      folder: str = "", quiz: PracticeQuiz | None = None, expected_count: int = 0) -> dict:
    """只读检查与人工操作参考。不写本地题卷，不把待执行当成平台成功。"""
    course_name, course_id, title, folder = (s.strip() for s in (course_name, course_id, title, folder))
    if not course_name or any(len(s) > 150 or s.splitlines() != [s] or '\0' in s
                              for s in (course_name, title, folder) if s):
        raise ChaoxingError("请给出课程全名，所有名称用不超过 150 字的单行文本。")
    if action not in (*_ROUTES, 'import', 'course'):
        raise ChaoxingError("不支持的教师端操作")
    if action in ('course', 'chapter') and (quiz or folder or expected_count):
        raise ChaoxingError("建课和新增章节不能夹带题库操作。")
    if action == 'course' and (course_id or title):
        raise ChaoxingError("新建课程只传 course_name 作为新课名称。")
    if action == 'import' and (quiz is None or title):
        raise ChaoxingError("导题请提供 quiz 和目标 folder，不传作业或试卷标题。")
    if action in ('chapter', 'homework', 'exam', 'self_test') and not title:
        raise ChaoxingError("请指定要新建的章节、作业或试卷标题 title。")
    if action in ('import', 'homework', 'exam') and not folder:
        raise ChaoxingError("请指定独立的题库文件夹 folder。")
    if action in ('homework', 'exam') and quiz is None and expected_count <= 0:
        raise ChaoxingError("复用已有文件夹时请给出预期题数 expected_count，避免误选其他题。")
    if action == 'self_test' and not folder and (quiz or expected_count):
        raise ChaoxingError("新组自测卷请给独立题库目录 folder；打开已有试卷只需给 title。")
    if action == 'self_test' and folder and not quiz and expected_count <= 0:
        raise ChaoxingError("复用现有题库组自测卷请给出 expected_count。")
    payload = {}
    steps = []
    if quiz is not None:
        if expected_count not in (0, len(quiz.questions)):
            raise ChaoxingError("预期题数与实际题量不一致。")
        expected_count = len(quiz.questions)
        payload = {"import_text": render_import(quiz), **import_counts(quiz)}
        steps.extend(_IMPORT)
    elif folder:
        steps.append("只复用现有题库，核对独立目录 folder 和题量 expected_count；数量或内容不符则停止。不要新建文件夹或导题。")
    if action == 'self_test' and folder:
        steps.extend(_ROUTES["exam"])
    target = _target(client, course_name, course_id, action == 'course')
    if action == 'course':
        return {"status": "mobile_required", "action": action, "course": target, "browser_steps": [],
                "message": "请先在手机学习通创建课程，再用 get_created_courses 核对「我教的课」。"}
    if title and action in ('homework', 'exam', 'self_test'):
        library = "作业库" if action == 'homework' else "试卷库"
        steps.insert(0, f"先查{library}中的同名记录。已有目标先回读，不重复导题或创建；重名难以区分时停止。")
    return {"status": "browser_required", "message": "只读预检，尚未写入学习通。智能导入用 smart_import_questions，建作业用 create_homework，组自测卷用 create_exam_paper，"
                        "已有卷用 get_teacher_paper(check_practice=true) 核对模拟页。",
            "action": action, "course": target, "title": title, "folder": folder,
            "expected_count": expected_count or None, "verified_count": None, **payload,
            "browser_steps": ["在用户授权范围内操作学习通「我教的课」，核对浏览器账号和课程。不处理学生端作业。",
                              *steps, *_ROUTES.get(action, [])],
            "limits": "只在确认授权和目标后操作。不得发布、下发、通知或提交。遇同名或保存结果不明先回读，勿重复创建。",
            "report": "平台回读前不能报成功。只报告各阶段实际状态和查找入口，不展示答案或私有链接。"}
