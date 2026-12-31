"""命令行自测入口：逐个功能独立验证（不经过 MCP）。

用法：
  .venv\\Scripts\\superstar-checker.exe login            # 输入手机号+密码
  .venv\\Scripts\\superstar-checker.exe login --qr       # 浏览器扫码登录
  .venv\\Scripts\\superstar-checker.exe login --qr --terminal  # Win32 原生像素窗口扫码
  .venv\\Scripts\\superstar-checker.exe login --qr --terminal --half-block  # 半块字符回退
  .venv\\Scripts\\superstar-checker.exe login --qr --terminal --ascii  # ASCII 兼容模式
  superstar-checker courses
  superstar-checker created-courses
  superstar-checker prepare-authoring homework 课程名 --title 作业名 --folder 题库目录 --expected-count 5
  superstar-checker export-question-import <练习卷.json>
  superstar-checker chapters <course_id> <class_id> <cpi>
  superstar-checker study <course_id> <class_id> <cpi> [max_chapters]   # 仅文档
  superstar-checker study-start <course_id> <class_id> <cpi>            # 后台刷课
  superstar-checker study-status / study-stop
  superstar-checker homeworks <course_id> <class_id> <cpi>
  superstar-checker homework <work_id> <detail_url>
  superstar-checker homework <work_id> --course-id 12 --class-id 34
  superstar-checker homework-score <course_id> <class_id> <cpi> <work_id>
  superstar-checker export-questions <detail_url> --output html
  superstar-checker materials <course_id> <class_id> <cpi>
  superstar-checker course-data <course_id> <class_id> <cpi> [--cursor <游标>] [--keyword 复习]
  superstar-checker practice-quiz <练习卷.json>
  superstar-checker download-data <course_id> <class_id> <cpi> <data_id> [--cursor <游标>]
"""

import argparse
import getpass
import json
import sys


def _print(data) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def _input_masked(prompt: str = "密码: ") -> str:
    """逐字符回显 * 的密码输入（Windows 用 msvcrt，其他平台退回 getpass）。"""
    print(prompt, end="", flush=True)
    try:
        import msvcrt
    except ImportError:
        return getpass.getpass("")
    chars = []
    while True:
        ch = msvcrt.getwch()
        if ch in ("\r", "\n"):
            print()
            return "".join(chars)
        if ch in ("\x08", "\x7f"):  # Backspace
            if chars:
                chars.pop()
                print("\b \b", end="", flush=True)
        elif ch == "\x03":  # Ctrl+C
            raise KeyboardInterrupt
        elif ch == "\x1b":  # Esc 清空重来
            old = len(chars)
            chars = []
            print("\r" + prompt + " " * old + "\r" + prompt, end="", flush=True)
        elif not ch.startswith("\x00") and not ch.startswith("\xe0"):
            chars.append(ch)
            print("*", end="", flush=True)


def _confirm_account_switch(client, ask=None, write=None) -> bool:
    """登录前确认是否替换当前会话；取消时不触碰登录流程。"""
    if not client.has_session():
        return True

    if ask is None:
        ask = input
    if write is None:
        write = print

    uid = client.uid or "未知账号"
    detail = f"当前账号已登录（uid: {uid}）。"
    try:
        from .study import MANAGER
        if MANAGER.status().get("running"):
            detail += "当前正在刷课，切换账号会先停止刷课。"
    except (ImportError, AttributeError):
        pass
    write(detail)
    write("继续将切换到新账号，是否切换？[y/N]: ", end="")
    answer = ask("").strip().lower()
    if answer in {"y", "yes", "是", "切换", "确认"}:
        write("已确认切换账号。")
        return True
    write("已取消登录，当前账号保持不变。")
    return False


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if stream.encoding and stream.encoding.lower() != "utf-8" and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="superstar-checker", description="超星学习通自测 CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("login", help="登录：默认交互式输入手机号+密码，--qr 改用扫码")
    p.add_argument("--qr", action="store_true",
                   help="扫码登录：二维码显示在浏览器里，全程不输入密码")
    p.add_argument("--terminal", "--cmd", dest="terminal", action="store_true",
                   help="与 --qr 一起使用：打开 Win32 原生像素二维码窗口")
    p.add_argument("--half-block", action="store_true",
                   help="与 --terminal 一起使用：改用半块字符显示二维码")
    p.add_argument("--ascii", action="store_true",
                   help="与 --terminal 一起使用：改用纯 ASCII 显示二维码")
    sub.add_parser("logout", help="清除本地会话")
    sub.add_parser("status", help="会话状态")

    for command, help_text in (
        ("practice-quiz", "把 AI 拟好的 JSON 题库生成离线练习卷（无需登录）"),
        ("export-question-import", "生成学习通题库智能导入文本（无需登录，不上传）"),
    ):
        p = sub.add_parser(command, help=help_text)
        p.add_argument("source", help="UTF-8 题库 JSON 路径，格式示例见使用说明.md")
        if command == "practice-quiz":
            p.add_argument("--prepare-import", action="store_true", help="同时生成学习通智能导入 TXT，不上传")

    def add_course_args(p):
        p.add_argument("course_id")
        p.add_argument("class_id")
        p.add_argument("cpi")

    sub.add_parser("courses", help="学生课程列表")
    sub.add_parser("created-courses", help="只读查询「我教的课」及班级")
    p = sub.add_parser("prepare-authoring", help="预检学习通教师端任务，输出人工操作参考（新题含答案，未写入平台）")
    p.add_argument("action", choices=("course", "chapter", "import", "homework", "exam", "self_test"))
    p.add_argument("course_name")
    p.add_argument("--course-id", default="")
    p.add_argument("--title", default="", help="章节、作业或试卷名称")
    p.add_argument("--folder", default="", help="题库文件夹全名")
    p.add_argument("--source", help="新题 JSON 文件；复用已有题库时省略")
    p.add_argument("--expected-count", type=int, default=0, help="复用题库时要核对的题量")
    add_course_args(sub.add_parser("exams", help="只读查看考试列表、状态和截止时间"))
    p = sub.add_parser("exam-score", help="查看已交试卷的本次成绩")
    add_course_args(p)
    p.add_argument("exam_id")
    p = sub.add_parser("todos", help="汇总跨课程待办")
    p.add_argument("--scope", choices=("all", "inbox", "full"), default="all",
                   help="all 查在读课程及所有班级的通知任务，inbox 仅查通知，full 加查所有历史班级的作业和测验")
    p.add_argument("--course-id", default="", help="指定课程，可查询非在读课程，需配合 --class-id")
    p.add_argument("--class-id", default="")
    p.add_argument("--include-links", action="store_true", help="保留待办中的任务链接")
    p.add_argument("--due-from", default="")
    p.add_argument("--due-to", default="")
    for command, help_text in (("homework-score", "查看本次作业的成绩来源和批阅内容"),
                               ("export-mistakes", "导出错题和部分得分题到 Markdown")):
        p = sub.add_parser(command, help=help_text)
        add_course_args(p)
        p.add_argument("work_id")
        p.add_argument("--work-answer-id", default="", help="指定作答编号，默认从课程作业列表读取")
    p = sub.add_parser("export-questions", help="只读导出作业题目，Markdown 原题导出及视觉复核请使用 MCP")
    p.add_argument("detail_url", help="学习通作业详情链接")
    p.add_argument("--output", "-o", choices=("html", "pdf"), required=True)
    p.add_argument("--filename", default="", help="默认使用老师的作业名")
    p.add_argument("--start", type=int, default=1)
    p.add_argument("--limit", type=int)
    p = sub.add_parser("chapters", help="章节树")
    add_course_args(p)
    p = sub.add_parser("study", help="刷章节的文档/阅读任务（视频请用 study-start）")
    add_course_args(p)
    p.add_argument("max_chapters", nargs="?", type=int, default=2)
    p = sub.add_parser("study-start", help="后台开始刷整门课（视频真实时长播放）")
    add_course_args(p)
    sub.add_parser("study-status", help="后台刷课进度")
    sub.add_parser("study-stop", help="停止后台刷课（进度保留）")
    p = sub.add_parser("homeworks", help="作业列表")
    add_course_args(p)
    p.add_argument("--page", type=int, default=1, help="作业栏页码，从 1 开始")
    p = sub.add_parser("video-quizzes", help="分批查询视频互动题，包含已完成章节")
    add_course_args(p)
    p.add_argument("--cursor", type=int, default=0)
    p.add_argument("--max-chapters", type=int, default=3)
    for command, help_text in (("video-quiz", "查看视频互动题和保存的答案"),
                               ("video-answer", "实际提交一道视频互动题或复核原答案")):
        p = sub.add_parser(command, help=help_text)
        add_course_args(p)
        p.add_argument("knowledge_id")
        p.add_argument("video_id")
        if command == "video-answer":
            p.add_argument("question_id")
            choice = p.add_mutually_exclusive_group(required=True)
            choice.add_argument("--answer", help="选项字母，如 A 或 AC")
            choice.add_argument("--recheck", action="store_true", help="重新提交待确认题的云端原答案")
    p = sub.add_parser("quizzes", help="扫描章节测验列表")
    add_course_args(p)
    p.add_argument("--max-chapters", type=int, default=30)
    p = sub.add_parser("quiz", help="查看章节测验题目（只读）")
    add_course_args(p)
    p.add_argument("knowledge_id")
    p.add_argument("jobid")
    sub.add_parser("inbox-folders", help="收件箱文件夹列表")
    p = sub.add_parser("inbox", help="收件箱通知（作业通知为结构化输出）")
    p.add_argument("--folder", default="", help="文件夹名，如 大二")
    p.add_argument("--kw", default="", help="搜标题或课程名")
    p.add_argument("--course-name", default="", help="按课程名片段筛选通知")
    p.add_argument("--course-id", default="", help="按课程编号筛选通知")
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--unread", action="store_true")
    p = sub.add_parser("materials", help="章节任务点附件直链")
    add_course_args(p)
    p.add_argument("--max-chapters", type=int, default=10)
    p = sub.add_parser("course-data", help="列出课程「资料」页当前目录（章节附件仍用 materials）")
    add_course_args(p)
    p.add_argument("--cursor", default="", help="文件夹游标，根目录留空")
    p.add_argument("--keyword", default="", help="按名称筛选当前目录")
    p.add_argument("--max-items", type=int, default=200)
    p = sub.add_parser("download-data", help="下载资料页中的一个文件")
    add_course_args(p)
    p.add_argument("data_id")
    p.add_argument("--cursor", default="", help="文件所在目录的游标，根目录留空")
    p.add_argument("--filename", default="", help="自定义保存文件名")
    p.add_argument("--output-dir", default="", help="默认保存到导出目录的 course-data/<course_id>/")
    p.add_argument("--max-mb", type=int, default=200, help="单个文件大小上限（MiB，默认 200）")
    p = sub.add_parser("homework", help="抓取题目")
    p.add_argument("work_id")
    p.add_argument("detail_url", nargs="?", default="", help="作业详情或作业通知链接")
    p.add_argument("--course-id", default="", help="无链接时指定课程和班级")
    p.add_argument("--class-id", default="")
    p.add_argument("--cpi", default="")
    p = sub.add_parser("diagnose-homework", help="按题号生成可转发的问题报告")
    p.add_argument("detail_url", help="学习通作业详情链接")
    p.add_argument("--question", type=int, default=1, help="题号，从 1 开始")

    args = parser.parse_args()

    if args.cmd in ("practice-quiz", "export-question-import"):
        from .practice import read_quiz, write_quiz
        from .creator_import import write_import
        label = "练习卷" if args.cmd == "practice-quiz" else "导入文本"
        try:
            quiz = read_quiz(args.source)
            if args.cmd == "practice-quiz":
                _print(write_quiz(quiz, prepare_import=args.prepare_import))
            else:
                _print(write_import(quiz))
        except (ValueError, OSError) as e:
            parser.exit(1, f"{label}生成失败：{e}\n")
        return

    from .client import ChaoxingClient, ChaoxingError
    if args.cmd == "diagnose-homework":
        from .work import diagnose_homework
        result = diagnose_homework(ChaoxingClient, "", args.question, args.detail_url)
        if "error" in result:
            parser.exit(1, result["error"] + "\n")
        print(result["report"])
        return
    client = ChaoxingClient()
    try:
        if args.cmd == "login":
            if (args.terminal or args.half_block or args.ascii) and not args.qr:
                parser.error("--terminal/--cmd/--half-block/--ascii 只能与 --qr 一起使用")
            if (args.half_block or args.ascii) and not args.terminal:
                parser.error("--half-block/--ascii 只能与 --terminal 一起使用")
            if not _confirm_account_switch(client):
                return
            if args.qr:
                from .qrlogin import login_with_qr
                _print(login_with_qr(client, terminal=args.terminal,
                                     open_browser=not args.terminal,
                                     half_block=(True if args.half_block else
                                                 False if args.ascii else None)))
            else:
                phone = input("手机号: ").strip()
                password = _input_masked("密码: ")
                _print(client.login(phone, password))
        elif args.cmd == "logout":
            client.clear_session()
            print("已清除本地会话")
        elif args.cmd == "status":
            _print({"has_session": client.has_session(),
                    "valid": client.check_login() if client.has_session() else False,
                    "uid": client.uid})
        elif args.cmd == "courses":
            from .work import list_courses
            _print(list_courses(client))
        elif args.cmd == "created-courses":
            from .creator_courses import list_created_courses
            client.ensure_login()
            _print(list_created_courses(client))
        elif args.cmd == "prepare-authoring":
            from .creator_authoring import prepare_authoring
            from .practice import read_quiz
            try:
                quiz = read_quiz(args.source) if args.source else None
                _print(prepare_authoring(client, args.action, args.course_name, course_id=args.course_id,
                                         title=args.title, folder=args.folder, quiz=quiz,
                                         expected_count=args.expected_count))
            except (ValueError, OSError) as exc:
                parser.exit(1, f"教师端预检失败：{exc}\n")
        elif args.cmd in ("exams", "exam-score"):
            from . import exams
            client.ensure_login()
            course = (args.course_id, args.class_id, args.cpi)
            if args.cmd == "exams":
                _print(exams.list_exams(client, *course))
            else:
                _print(exams.exam_score(client, *course, args.exam_id))
        elif args.cmd == "todos":
            from .todos import list_todos
            client.ensure_login()
            result = list_todos(client, due_from=args.due_from, due_to=args.due_to, scope=args.scope,
                                course_id=args.course_id, class_id=args.class_id, compact=not args.include_links)
            while result["next"]:
                result = list_todos(client, cursor=result["next"])
            _print(result)
        elif args.cmd in ("homework-score", "export-mistakes"):
            from .work import get_homework_score, list_homeworks
            client.ensure_login()
            course = (args.course_id, args.class_id, args.cpi)
            if not args.work_answer_id:
                # CLI 每次启动都是新进程，不能依赖上一次 homeworks 命令留下的缓存。
                seen = set()
                for page in range(1, 11):
                    rows = list_homeworks(client, *course, page=page)
                    ids = {r["work_id"] for r in rows}
                    if args.work_id in ids:
                        break
                    if not ids - seen:
                        break
                    seen.update(ids)
            result = get_homework_score(client, *course, args.work_id, args.work_answer_id,
                                        for_notebook=args.cmd == "export-mistakes")
            if "error" in result:
                raise ChaoxingError(result["error"])
            _print(result)
        elif args.cmd == "export-questions":
            from .work import fetch_homework
            from .question_export import select_questions, write_question_file
            if args.start < 1 or (args.limit is not None and args.limit < 1):
                parser.error("--start 和 --limit 必须为正整数")
            client.ensure_login()
            source = fetch_homework(client, "", args.detail_url, with_content=True)
            questions, summary = select_questions(source, args.output, args.start, args.limit)
            write_question_file(client, questions, summary, args.filename)
            _print(summary)
        elif args.cmd == "chapters":
            from .study import fetch_chapters
            _print(fetch_chapters(client, args.course_id, args.class_id, args.cpi))
        elif args.cmd == "study":
            from .decode import attachment_kind
            from .study import fetch_card_attachments, fetch_chapters, study_attachments
            chapters = fetch_chapters(client, args.course_id, args.class_id, args.cpi)
            pending = [c for c in chapters if not c["finished"] and c["job_count"] > 0]
            for ch in pending[:args.max_chapters]:
                atts, defaults = fetch_card_attachments(
                    client, args.course_id, args.class_id, args.cpi, ch["knowledge_id"])
                docs = [a for a in atts
                        if attachment_kind(a) not in ("video", "audio", "media")]
                _print({"chapter": ch["title"],
                        "results": study_attachments(
                            client, args.course_id, args.class_id, args.cpi,
                            ch["knowledge_id"], docs, defaults)})
        elif args.cmd == "study-start":
            import time as _t
            from .study import MANAGER, FileStopEvent
            FileStopEvent().clear()
            _print(MANAGER.start(client, args.course_id, args.class_id, args.cpi))
            try:
                while True:
                    st = MANAGER.status()
                    _print(st)
                    if not st.get("running"):
                        break
                    _t.sleep(10)
            except KeyboardInterrupt:
                MANAGER.stop()
                print("收到 Ctrl+C，正在停止（当前上报周期结束后退出，进度保留）…")
        elif args.cmd == "study-status":
            from .study import load_state
            st = load_state()
            if not st:
                print("没有刷课任务状态（从未运行过或文件缺失）")
            else:
                _print({"running": st.get("running"),
                        "current": st.get("current"),
                        "chapter_index": st.get("chapter_index"),
                        "video_progress": st.get("video_progress"),
                        "video_quizzes": st.get("video_quizzes", []),
                        "processed": len(st.get("results", []))})
        elif args.cmd == "study-stop":
            from .study import FileStopEvent
            FileStopEvent().set()
            _print({"status": "stopping",
                    "detail": "已写入停止标志，刷课进程将在当前上报周期后暂停"})
        elif args.cmd == "homeworks":
            from .work import list_homeworks
            if args.page < 1:
                parser.error("--page 从 1 开始")
            _print(list_homeworks(client, args.course_id, args.class_id, args.cpi, page=args.page))
        elif args.cmd in ("video-quizzes", "video-quiz", "video-answer"):
            from . import video_quiz
            course = args.course_id, args.class_id, args.cpi
            if args.cmd == "video-quizzes":
                _print(video_quiz.scan(client, *course, args.cursor, args.max_chapters))
            elif args.cmd == "video-quiz":
                _print(video_quiz.questions(client, *course, args.knowledge_id, args.video_id))
            else:
                _print(video_quiz.submit(client, *course, args.knowledge_id, args.video_id,
                                         args.question_id, args.answer or "", args.recheck))
        elif args.cmd == "quizzes":
            from .work import list_quizzes
            _print(list_quizzes(client, args.course_id, args.class_id, args.cpi,
                                args.max_chapters))
        elif args.cmd == "quiz":
            from .work import fetch_quiz_questions
            _print(fetch_quiz_questions(client, args.course_id, args.class_id,
                                        args.cpi, args.knowledge_id, args.jobid))
        elif args.cmd == "inbox-folders":
            from .notice import list_folders
            _print(list_folders(client))
        elif args.cmd == "inbox":
            from .notice import named_notices
            _print(named_notices(client, args.folder, args.kw, args.limit, args.unread,
                                 args.course_name, args.course_id))
        elif args.cmd == "homework":
            from .work import fetch_homework
            _print(fetch_homework(client, args.work_id, args.detail_url, course_id=args.course_id,
                                  class_id=args.class_id, cpi=args.cpi))
        elif args.cmd == "materials":
            from .materials import list_materials
            _print(list_materials(client, args.course_id, args.class_id, args.cpi,
                                  args.max_chapters))
        elif args.cmd == "course-data":
            from .course_data import list_course_data
            client.ensure_login()
            _print(list_course_data(client, args.course_id, args.class_id, args.cpi,
                                    args.cursor, args.keyword, args.max_items))
        elif args.cmd == "download-data":
            from .course_download import download_course_data
            client.ensure_login()
            _print(download_course_data(client, args.course_id, args.class_id, args.cpi,
                                        args.data_id, args.cursor, args.filename,
                                        args.output_dir, args.max_mb))
    except ChaoxingError as e:
        print(f"错误: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
