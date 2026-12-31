# superstar-checker

超星学习通 MCP 服务器。支持查询课程、作业、考试和成绩，获取课件，暂存答案，以及将题目导出为 HTML、PDF 或 Markdown。
在自建课里可以让 AI 出题，也能用学习通智能导入把 Word 或 PDF 里的题目、配图和解析批量存入题库、作业库或试卷库。也可启动视频和文档学习任务。MCP 服务通过 HTTP 请求访问学习通，扫码登录可在浏览器或原生窗口显示二维码。

## 安装

**Windows 64 位便携版**：将 `portable` 压缩包完整解压到新目录，保留 `runtime` 文件夹，无需安装 Python。首次使用可双击 `扫码登录（独立窗口）.bat`。升级时更新下方的 MCP 启动路径并重连。

**源码版**：在项目根目录打开 PowerShell，使用 Python 3.10 或更新版本：

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -e .
```

更新源码后再运行一次 `.venv\Scripts\python.exe -m pip install -e .`，然后重启客户端里的学习通 MCP 服务。工具列表里应能找到 `smart_import_questions`。

只用命令行也能查成绩、导出 HTML 和 PDF。Windows 便携版解压后直接看下方的 [PowerShell 用法](#windows-powershell)，无需创建虚拟环境。

## MCP 客户端配置

便携版将 `command` 换成解压目录中 `runtime\python.exe` 的实际路径，保留 `args`：

```json
{
  "mcpServers": {
    "superstar-checker": {
      "command": "D:\\Apps\\Superstar_Checker\\runtime\\python.exe",
      "args": ["-B", "-m", "superstar_checker.server"]
    }
  }
}
```

源码版将下方路径替换为安装后的 `superstar-checker-mcp.exe` 的实际路径：

```json
{
  "mcpServers": {
    "superstar-checker": {
      "command": "D:\\Projects\\Superstar_Checker\\.venv\\Scripts\\superstar-checker-mcp.exe"
    }
  }
}
```

## 工具列表

| 工具 | 说明 |
|---|---|
| `login` / `login_status` / `login_guide` / `logout` | 登录、检查会话、查看本机登录命令、退出。会话保存在 `~/.superstar-checker/session.json` |
| `get_courses` | 学生课程和班级，返回学生端工具使用的 `course_id`、`class_id`、`cpi` |
| `read_question_document` | 本机读取 DOCX、文字 PDF 或 UTF-8 TXT，列出题目、图片位置、重复题和缺解析题号 |
| `read_document_images` | 按图号分批查看原文图片，核对所属段落或页码 |
| `smart_import_questions` | 学习通原生智能导入：批量保存到题库新目录、作业库或试卷库，回读比对文字、图片、答案和解析，不发放 |
| `create_course_class` | 在已有教师课程下新建空班，回读班级名称和人数 |
| `create_homework` / `get_teacher_homework` | 直接写入教师作业库并逐题校对；按标题查询编号、题量和总分 |
| `create_exam_paper` | 在学习通试卷库创建普通试卷，逐题核对内容、答案、解析和分值，不发放考试 |
| `get_teacher_paper` | 按卷名查询题量、满分、发放次数；`check_practice=true` 时核对同账号「模拟学生作答」入口 |
| `publish_homework` | 单独授权发放，仅支持 0 人测试班，发放后核对该班平台标记 |
| `prepare_course_authoring` | 旧版只读预检与操作参考，不写入平台 |
| `get_created_courses` | 只读查看「我教的课」及其班级，包括出现在该栏目中的自建课，与学生待办分开 |
| `get_chapters` | 章节树，标注每节任务数与完成状态 |
| `study_chapter` | 文档/阅读打卡（秒级）；`include_videos=true` 时同步刷视频（真实时长，慎用） |
| `start_studying` | **后台刷整门课**：视频按真实时长 1x 播放，不跳进度；立即返回 |
| `study_status` | 后台进度。`video_quizzes` 单列本次任务处理视频时读到的互动题成绩 |
| `stop_studying` | 优雅停止，进度保留在服务端，下次自动续播 |
| `get_inbox_folders` | **收件箱文件夹列表**（自建文件夹 + 各夹通知数/未读数） |
| `archive_completed_notice` | 核对默认收件箱的一条作业通知，支持预览。确认已交后可移入「已完成作业」，并检查移动结果 |
| `get_inbox_notices` | 按文件夹、标题、课程名、课程编号或未读状态查通知。作业使用 `homework_id`，考试使用 `exam_id`，已读状态仅表示通知是否打开过 |
| `get_homeworks` | 按班级查看作业、状态和截止时间。`page` 从 1 开始 |
| `get_todos` | 汇总在读课程待办，核对各班级的作业和考试通知。可选全历史查询和截止日期筛选 |
| `get_exams` | 只读查看指定班级的考试列表、平台状态、截止时间和成绩查看入口是否可用 |
| `get_exam_score` | 按考试编号查询已交试卷的本次成绩，未显示分数时返回原因 |
| `get_video_quizzes` | 分批扫描视频互动题，包含已完成章节和已通过的视频 |
| `get_video_quiz_questions` | 只读查看视频题目、弹出时间、选项、保存答案和判定依据 |
| `answer_video_quiz` | 提交一道视频互动题并回读，支持按需原样复核 |
| `get_quizzes` | **扫描章节测验**（本课程作业的实际存在形式，隐藏在章节任务点里，自带 enc 签名）。逐章扫描有增量缓存，量大时分批调用 |
| `get_quiz_questions` | 查看章节测验题目（只读）。题干/选项已自动破解超星字体反爬，返回正常中文 |
| `get_homework` | 从作业栏或作业通知读题，按页面顺序返回题号、题干、选项和配图 |
| `get_question_images` | 接着读下一批图片，或按题号、题目 ID 重新看图 |
| `extract_questions` | 提取作业或章节测验，可选离线 HTML、PDF、Markdown 或在对话中查看 |
| `review_question_markdown` | 导出 Markdown 后，让有视觉能力的 AI 分批核对题干、选项字母和配图 |
| `save_homework` | 暂存整份答案，支持按题附图和上传 Word、PDF 等文件。重新打开草稿核对正文、各空和附件，正式提交由你在学习通完成 |
| `diagnose_homework` | 按题号检查配图、填空框和最近一次暂存结果，生成可直接转发的问题报告 |
| `get_homework_score` | 查看本次作答的总分、来源、逐题得分与答案 |
| `export_mistakes` | 把错题和部分得分题导出为 Markdown，题图保存在同目录的 `images/` 中 |
| `export_question_import` | 将已有练习卷或新拟的题目生成学习通「智能导入」用的本地 TXT，含答案和解析，不上传 |
| `create_practice_quiz` | **AI 出题**：对话 AI 按资料或知识点拟题，生成可离线作答、核对解析的 HTML 和可复用的 JSON 题库，无需登录 |
| `get_materials` | 章节任务点附件（PPT/PDF/视频）下载直链，不含课程「资料」页 |
| `get_course_data` | **浏览课程「资料」页**：列当前目录条目（文件夹/文件/图书/外链），文件夹的 `cursor` 原样回传逐层展开，`parent_cursor` 返回上一级；`keyword` 按名称筛选，超限 `truncated=true` |
| `download_course_data` | 下载资料页中的一个文件（`data_id` + 所在目录 `cursor`），带会话 cookie，默认保存到 `~/.superstar-checker/exports/course-data/<course_id>/`，重名自动加序号 |

单选传 `"A"`，多选传 `"ABD"`，判断传 `"true"` 或 `"false"`，简答和论述传纯文本。多空题按页面顺序传列表，如 `{"q1": ["|x|", "电流"]}`。旧写法 `{"q1": "电压|电流"}` 也可用。答案本身含竖线时请用列表。

## 在学习通里出题和建作业

新课先在手机学习通创建。登录后，AI 通过 `get_created_courses` 核对「我教的课」。把文档发给 AI，直接说：

> 把这份 Word 里的原题用智能导入存到《复习课》的试卷库，卷名「期末自测」，每题 5 分。保留配图和解析，导入后逐题核对，检查模拟作答入口。不要发放，也别给我看答案。

| 想做什么 | 告诉 AI | 去学习通哪里找 |
|---|---|---|
| 自己做题 | 存为自测卷，检查模拟入口 | [考试 → 试卷库 → 点卷名 → 模拟学生作答](使用说明.md#用建课账号做自测卷) |
| 给学生留作业 | 存为作业，先不发放 | [作业 → 作业库 → 对应作业 → 发放](使用说明.md#教师发布作业) |
| 组织正式考试 | 存为考试卷，我自己发放 | [考试 → 试卷库 → 对应试卷 → 发放](使用说明.md#教师发布正式考试) |
| 留作题库素材 | 存到题库新目录 | [题库 → 指定的新目录](使用说明.md#从-word-或-pdf-智能导入) |

`smart_import_questions` 先在本机整理文档；授权后用学习通智能识别，匹配通过才批量保存。发现重复题先问「有重复的题，是否要保留？」默认建议保留。每批最多 50 题，同名记录只核对、不覆盖。详见[图片、公式、解析和导入后核对](使用说明.md#从-word-或-pdf-智能导入)。

也可以直接说「在《复习课》里出 5 道欧姆定律题，保存为作业『第一章练习』，核对后先别发布」。纯文字新题可用 `create_homework` 或 `create_exam_paper`。保存与发放分开授权；MCP 只可向指定的单个 0 人测试班发放作业，正式考试由教师在学习通发放。

只需要本地文件时，用 `export_question_import` 导出导题文本，或用 `create_practice_quiz` 生成离线练习卷。

## 从通知读题和看图

对 AI 说「从收件箱找到电路课的作业 1，读完全部题图，按原题号列出选项」。

- 用 `get_inbox_notices(course_name="电路")` 找到 `type="work"` 的通知，把 `homework_id` 传给 `get_homework(work_id="78")`。也可直接传作业通知的 `url` 作为 `detail_url`。工具按课程、班级和作业号匹配作业栏，支持明确标记为作业的 `intoexamorwork` 通知。
- 多个班级共用作业号时，传 `get_homework(work_id="78", course_id="12", class_id="34")`，或用 `get_courses`、`get_homeworks` 取对应班级的 `detail_url`。示例编号请换成实际值。
- `number` 表示网页题序，`id` 用于暂存。`stem` 和 `choices` 中的 `[图1]` 是本题第 1 张图。`image_map` 按图像块顺序列出每张图的题号、图号和位置，重复图片只传一次。选项字母缺失或有冲突时，查看 `warning` 并对照原页。
- 作业、章节测验和对话提取每批最多读取 12 张不同图片，单图下载上限 4 MiB，整批预览上限 8 MiB。把 `next` 原样传给 `get_question_images(cursor=...)`，直到 `complete=true`。同一题也能分批读。`unavailable_images` 只记录本批实际读取失败的图片。需要单独重看第 7 题时可用 `get_question_images(work_id="78", question_number=7)`，章节测验用 `jobid` 作为 `work_id`。
- `get_homework` 默认读整份作业。可传 `start` 和 `limit` 选题，读完这批配图后按 `next_start` 继续。暂存仍需整份答案。MCP 使用学习通会话读取图片，直接打开图片链接可能遇到 403。小图预览短边至少 32 像素。页面附带的公式源码会随题目显示，纯图片公式仍需看图。

## 答题时附上图片或文档

可以说：「第 2 题写『过程见图』，附上 `D:/复习/电路.png` 和 `D:/复习/推导.pdf`，先给我看文件清单。」也可以明确授权 AI 生成解题过程图并随答案暂存。工具直接使用学习通作答页的上传入口，图片放在正文后面，文档显示为附件卡片。

先用 `get_homework` 或 `get_quiz_questions` 读题。题目有 `attachment_types` 才能添加相应类型：`image` 为图片，`file` 为文档或压缩包。给 `save_homework` 传整份 `answers` 和按**题目 id** 分组的 `attachments`，默认只预览文件清单。用户确认后再传 `confirm_upload=true`。不带附件时仍按原方式暂存文字。

`uploaded_count` 只计上传回执已核实的文件。请同时看 `status` 和 `verification.items` 中的 `text_status`、`attachments.status`。只有重新打开同一份草稿并逐题核对一致才返回 `status=true`。失败时不要自动重发，先到学习通核对已保存内容。详见[参数示例和限制](使用说明.md#作答时上传图片和附件)。

## 作业暂存漏空、题图看不到时怎么查

学习通可能显示暂存成功，但重新打开作业后，其中一空仍是空的。现在可以说「暂存这份作业，告诉我哪些空没存上」。工具会重新打开同一份草稿，逐空核对。比如一道题填了两个空，第二空回读为空时，结果会指出题号和「第 2 空为空」。若页面标明空数，少给一个答案会在发送前收到提示。

`save_homework` 的 `platform_accepted` 记录平台回执，`status=true` 表示本次所有答案都已回读一致。每道题、每一空的结果见 `verification.items`。

- **反馈问题**　说「检查这份作业的第 1 题，生成一份可以发给开发者的报告」。复制 `report` 里的文字即可。报告只列工具版本、题号、题型、图片读取情况和填空状态，省去手工删除账号、题目和答案的步骤。暂存后在同一个 MCP 进程里检查，还能看到上次发送的答案数量和逐空回读结果。重启后仍可检查当前页面。命令行用户可运行 `superstar-checker diagnose-homework "作业详情链接" --question 1`。

## 汇总各门课的待办、复习已批阅的错题

- **查收件箱作业**　说「查收件箱里还没交的作业」。AI 调用 `get_todos(scope="inbox")`，读取默认收件箱和自建文件夹，包括已读通知和非在读课程。重复通知按课程、班级、类型和编号合并。作业对照作业栏，考试对照考试栏。已交和待批阅的作业列入核验说明。
- **查跨课程待办**　默认 `scope="all"` 查在读班级的作业栏和章节测验，并核对所有文件夹里各班级的作业和考试通知。非在读班级默认只核对通知对应的任务。需要连没有通知的历史作业和章节测验一起查时，传 `scope="full"`。
- **续查和日期筛选**　中途默认只显示 `phase`、`progress` 等进度。把 `next` 原样传给 `get_todos(cursor=...)`，直到 `complete=true`，用最后一批的 `report_markdown` 汇报。默认省略任务链接。首次传 `compact=false` 可查看每批累计结果和任务链接，命令行用 `todos --include-links` 保留链接。`due_from`、`due_to` 使用 YYYY-MM-DD，含首尾。每个文件夹最多读取 200 页通知，每门课的作业栏最多读取 10 页，读取受限时结果会附上说明。
- **查指定课程**　向 `get_todos` 同时传入 `course_id` 和 `class_id`，也能查看非在读班级。工具会单独读取作业栏，即使章节测验列表为空也能找到作业。
- **查考试和成绩**　说「查这门课的考试和截止时间」。`get_exams` 接受 `course_id`、`class_id` 和 `cpi`，也能查没有收件箱通知的考试。需要查分时，选择 `can_view_result=true` 的记录，把上述三个参数和 `exam_id` 传给 `get_exam_score`。成绩页未显示本次分数时，`score` 为空，原因见 `score_note`。
- **查作业成绩**　`get_homeworks` 中的 `is_reviewed` 只反映列表是否写明已批阅。列表显示「已完成」时也可以查 `get_homework_score`。传入该行的 `answer_id` 作为 `work_answer_id` 可指定作答记录。
- **导出错题**　说「把这份作业的错题和部分得分题导出到 Obsidian」。把包含 `错题本.md` 和 `images/` 的整个文件夹复制进笔记库即可。优先使用批阅标记。无标记时，只有实得分和满分都明确有效才按分数判断。无法判定的题列在 `unknown_reasons`，附题号和原因。

查分结果中的 `list_status` 保留已读取的作业栏原文，`review_source` 标明批阅依据。`total_score` 优先使用详情页总分（`record-detail`），缺失时只采用能按作答编号唯一匹配的历史成绩（`record-list`）。`total_score_source` 标明来源。总分留空时查看 `score_note`，`attempt_scores` 仅供查看历次成绩。

## 提取题目与导出文件

把学习通作业链接发给 AI，说「这份作业能导出吗？」。可选 **HTML 网页**、**PDF**、**Markdown（需 AI 看图核对）**或**在对话中查看**。直接说「把这份作业导出成 Markdown」会跳过选择。作业链接、已列出的作业 ID 和章节测验均可使用。

文件默认用老师的作业名，例如 `电路练习.md`。也可以说「按课程名加作业名命名」或「文件名用 电路期末复习」。每次导出使用独立目录，同名文件都能保留。作业页和已读取的列表都没有标题时，使用「学习通题目」。

已完成的作业如果只能查看，仍可用同一个链接提取和导出。工具会返回 `read_only: true`，尝试暂存时会说明原因。题干和选项中的表格保留原来的行列、配图和公式。原题有两张连续的表，导出后也能分别阅读。

- 精简文本默认每批 20 题，包含题号、题型、题干、选项和空数。图片按题号和图号附在结果里。可用 `start` 和 `limit` 选择题目范围。
- 题目文件保存在用户目录的 `.superstar-checker/exports`。Markdown 旁边的 `images/` 保存题图，复制到 Obsidian 时一起带上。
- Markdown 按页面顺序保留选项。导出后工具重新读取文件，AI 再逐批对照原题文字、实际图片和成稿。遇到字母冲突、图片缺失或 AI 看不清时，结果会列出需要检查的位置。没有视觉能力的客户端可选 HTML 或 PDF。
- HTML 将可读取的题图嵌在题干或对应选项里。双击文件即可离线阅读，按 Ctrl+P 可打印或另存为 PDF。支持的 MathML 分数、根式和上下标按数学版式显示。只有 TeX 源码时显示公式文字，图片公式按图显示。
- PDF 中的 TeX 和 MathML 公式以文字保留，图片公式按图显示。图片无法读取时，文件会在对应位置标出。

## 收件箱用法（查作业的主要方式）

说「查作业」或「查收件箱里还没交的作业」即可获得待办报表。第一行显示北京时间的核验时刻和变动摘要。主表按截止时间排序，日期旁显示剩余天数或小时，不足 72 小时加粗。只有倒计时的期限会标明按倒计时推算。老师只写日期时会注明具体时刻未知。可选练习单列，已交待批、参考资料和待确认项放在底部。

同一 MCP 进程会比较同账号、同课程范围和同日期条件的完整查询，在新增任务名后标 🆕。首次查询或读取不全时，首行会说明比较情况。

`get_todos` 的 `items` 列出未完成或待确认的作业和章节测验，`exams` 单列通知关联的考试及其状态。`report_group` 和 `report_status` 与报表的最终分组和说明一致，例如标明无需提交的资料即使平台显示未交，也会列入核验说明。跨课程查询还会把类型缺失或编号冲突的通知列在 `unclassified`。找不到对应班级、列表缺少编号或读取失败时，报表会写明原因。遇到同班同名但编号不同的作业，只提示另一份作业的状态，原通知保留为待确认。

`get_inbox_notices` 默认查默认收件箱。`folder_name` 指定文件夹，`keyword` 搜标题或课程名，`course_name` 匹配课程名片段，`course_id` 精确匹配编号。匹配后再截取 `limit` 条。原始通知各自保留，方便按通知编号归档。

程序读取 MCP 的课程、章节、作业、章节测验、资料、考试、文件夹和通知列表时，首个文本块是完整 JSON 数组，也可读取 `structuredContent.result`。含图作业的首个文本块是完整 JSON 对象，后面依次是图像块。

```bat
.venv\Scripts\superstar-checker.exe inbox-folders          :: 文件夹列表
.venv\Scripts\superstar-checker.exe inbox --folder "课程通知"
.venv\Scripts\superstar-checker.exe inbox --folder "课程通知" --unread
.venv\Scripts\superstar-checker.exe inbox --kw 作业         :: 默认收件箱按关键词搜
.venv\Scripts\superstar-checker.exe inbox --course-name 电路
.venv\Scripts\superstar-checker.exe homework 78 --course-id 12 --class-id 34
.venv\Scripts\superstar-checker.exe todos --scope full
```

接 MCP 后一句话即可：**「看看我收件箱里有没有没读的作业通知，整理成清单」**——AI 会调
`get_inbox_folders` + `get_inbox_notices(unread_only=true)`，按课程归并输出。

## 视频里的互动题

可以对 AI 说「查这门课的视频互动题，已经看完的章节也查，列出未答、答错和待确认的题」。扫描和读题都只读，后台学习也只查成绩。视频是否通过看 `video_passed`，缺失时显示“未确认通过”。互动题成绩单独看 `score.right` 和 `score.total`。

1. 用 `get_video_quizzes` 扫描课程。每批默认查 3 节，把 `next` 传给 `cursor`，直到 `complete=true`。合并每批的 `videos` 和 `errors`。读取失败的章节需要另行核对。
2. 用 `get_video_quiz_questions` 查看指定视频。传入课程的 `course_id`、`class_id`、`cpi` 和扫描结果里的 `knowledge_id`、`video_id`。每题包含弹出时间、题干、带字母的选项、配图、云端答案和判定依据。
3. 确定要作答时，用 `answer_video_quiz` 在上述参数外传入 `question_id`（题目的 `id`）及 `answer`。单选和判断按页面的选项字母填写，多选可写 `AC` 或 `A,C`。**这会向学习通提交一道视频互动题。** 返回的 `verified` 表示答案回读一致，`is_right` 表示平台本次判定。回读失败时先重新读题，避免重复提交。

累计答对数属于整段视频。比如三题已答两题，累计答对两题，可以确定这两题都对。若三题都答了、累计答对两题，且缺少逐题记录，工具会把无法确定的题列为 `unknown`。满分且数据完整时直接跳过。逐题记录按账号和视频隔离，保存在 `~/.superstar-checker/video-quiz/`，只存摘要和判定，改题、改选项或改答案后旧判定失效。

需要复核某道待确认题时，明确告诉 AI「用云端原答案复核这一题」。调用时传 `recheck=true` 并省略 `answer`。**复核会原样重交一次**，可能计入作答次数。已判定的题会跳过。普通作业和章节测验仍只暂存，由本人手动提交。

## 刷课协议（重要）

`start_studying` 按实际时长在后台推进视频进度，完成状态以学习通的响应为准。
用 `study_status` 查看进度，用 `stop_studying` 暂停任务。后台只处理未完成章节，互动题成绩是开始处理各视频时的快照。查全课或刷新答题后的成绩时用 `get_video_quizzes`。

## Windows PowerShell

在项目或便携版目录中打开 PowerShell。先使用 `courses` 查到课程、班级和 `cpi`，再用 `homeworks` 取 `work_id`、`detail_url` 和 `answer_id`。下面用示例编号和链接演示，请换成实际值。

```powershell
.\superstar-checker.ps1 courses
.\superstar-checker.ps1 homeworks 12 34 56
.\superstar-checker.ps1 exams 12 34 56
.\superstar-checker.ps1 exam-score 12 34 56 78
.\superstar-checker.ps1 todos --course-id 12 --class-id 34
.\superstar-checker.ps1 homework-score 12 34 56 78
.\superstar-checker.ps1 homework-score 12 34 56 78 --work-answer-id 90
.\superstar-checker.ps1 export-mistakes 12 34 56 78
$url = 'https://mooc1.chaoxing.com/work/view?workId=78&answerId=90&courseId=12'
.\superstar-checker.ps1 homework 78 $url
.\superstar-checker.ps1 export-questions $url --output html
.\superstar-checker.ps1 export-questions $url --output pdf --start 2 --limit 3 --filename '复习练习'
```

Windows PowerShell 5.1 会在旧版 `.cmd` 入口拆开含 `&` 的链接。使用上面的 `.ps1`，或直接调用 Python。旧便携版 `v1.1.0` 可用第一条命令读取完整链接。新命令需要本次更新后的程序。

```powershell
.\runtime\python.exe -B -m superstar_checker.cli homework 78 $url
.\.venv\Scripts\python.exe -B -m superstar_checker.cli homework 78 $url
```

| 操作 | 命令行 | MCP |
|---|---|---|
| 查考试列表和成绩 | `exams`、`exam-score` | `get_exams`、`get_exam_score` |
| 查作业成绩、导出错题本 | `homework-score`、`export-mistakes` | `get_homework_score`、`export_mistakes` |
| 导出原题 HTML / PDF | `export-questions`，需要完整链接和格式 | `extract_questions` |
| 原题 Markdown 导出与视觉复核 | 需使用具备视觉能力的 MCP 客户端 | `extract_questions`、`review_question_markdown` |
| 视频互动题 | `video-quizzes`、`video-quiz`、`video-answer` | `get_video_quizzes`、`get_video_quiz_questions`、`answer_video_quiz` |
| 暂存草稿 | 需使用 MCP | `save_homework`，正式提交由本人在学习通完成 |

查成绩和导出错题时可用 `--work-answer-id` 指定作答编号。省略时会在该课程的作业栏查找，最多读取 10 页。只读作业仍可查看和导出。运行 `.\superstar-checker.ps1 --help` 可查看所有命令。

## CLI 自测

```bat
.venv\Scripts\superstar-checker.exe login
.venv\Scripts\superstar-checker.exe login --qr
.venv\Scripts\superstar-checker.exe courses
.venv\Scripts\superstar-checker.exe chapters <course_id> <class_id> <cpi>
.venv\Scripts\superstar-checker.exe study <course_id> <class_id> <cpi> [max_chapters]   :: 仅文档
.venv\Scripts\superstar-checker.exe study-start <course_id> <class_id> <cpi>            :: 后台刷课，持续显示进度，Ctrl+C 优雅停止
.venv\Scripts\superstar-checker.exe study-status    :: 任意新窗口查看进度
.venv\Scripts\superstar-checker.exe study-stop      :: 任意新窗口停止
.venv\Scripts\superstar-checker.exe homeworks <course_id> <class_id> <cpi>
.venv\Scripts\superstar-checker.exe todos --due-from 2026-12-01 --due-to 2026-12-06
.venv\Scripts\superstar-checker.exe export-mistakes <course_id> <class_id> <cpi> <work_id> --work-answer-id <answer_id>
.venv\Scripts\superstar-checker.exe video-quizzes <course_id> <class_id> <cpi> --cursor 0 --max-chapters 3
.venv\Scripts\superstar-checker.exe video-quiz <course_id> <class_id> <cpi> <knowledge_id> <video_id>
.venv\Scripts\superstar-checker.exe video-answer <course_id> <class_id> <cpi> <knowledge_id> <video_id> <question_id> --answer AC  :: 实际提交，原样复核将 --answer AC 换成 --recheck
.venv\Scripts\superstar-checker.exe quizzes <course_id> <class_id> <cpi> --max-chapters 40   :: 扫描章节测验
.venv\Scripts\superstar-checker.exe quiz <course_id> <class_id> <cpi> <knowledge_id> <jobid> :: 看测验题目
.venv\Scripts\superstar-checker.exe homework <work_id> <detail_url>
.venv\Scripts\superstar-checker.exe inbox-folders
.venv\Scripts\superstar-checker.exe inbox --folder "课程通知" --unread
.venv\Scripts\superstar-checker.exe materials <course_id> <class_id> <cpi>
.venv\Scripts\superstar-checker.exe practice-quiz <练习卷.json> [--prepare-import]
.venv\Scripts\superstar-checker.exe created-courses
.venv\Scripts\superstar-checker.exe prepare-authoring homework 我的自测课 --title 第一章作业 --folder 第一章复习 --expected-count 5
.venv\Scripts\superstar-checker.exe export-question-import <练习卷.json>
.venv\Scripts\superstar-checker.exe course-data <course_id> <class_id> <cpi> [--cursor <游标>] [--keyword 复习]
.venv\Scripts\superstar-checker.exe download-data <course_id> <class_id> <cpi> <data_id> [--cursor <游标>]
```

## 测试

```powershell
.venv\Scripts\python.exe -m pip install -e ".[test]"
.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py"
```

## 已知限制

- 考试查询只读取学生考试列表和可查看的成绩页。课程没有提供列表入口或历史班级已从课程列表移除时，相关通知会显示为待确认。
- **开了双因子验证（`containTwoFactorLogin`）的账号不支持扫码登录**——直接报错让你走密码登录，
  没有做二次验证页那套流程
- 成绩查询适用于已批阅作业
- 超星页面结构偶尔变化，解析器（`decode.py`）可能需要跟进调整
- 刷课节奏为保守 1x：整门课的视频总时长 = 刷课所需真实时间

## 手动开关（双击 bat，不经过 AI）

在项目根目录双击脚本。需要从桌面启动时，可以创建快捷方式。

| 文件 | 作用 |
|---|---|
| `启动刷课.bat` | 输入课程、班级和 cpi，启动后台学习任务 |
| `停止刷课.bat` | 停止后台刷课（进度保留在服务端，下次自动续播） |
| `扫码登录（浏览器）.bat` | 在默认浏览器中打开本地二维码页面 |
| `扫码登录（独立窗口）.bat` | 直接弹出 Windows 二维码窗口，无需浏览器 |
| `登录超星.bat` | 交互式登录（密码 `*` 回显，不经过任何对话） |
| `退出登录.bat` | 清除会话（换账号用：先退出再点登录） |

MCP 进程会自动感知磁盘会话变化（登出/换号后无需重启）。

## 扫码登录（推荐，全程不碰密码）

如果本机已有登录会话，密码登录和扫码登录都会先显示当前 uid，并询问是否切换账号。
直接回车或输入其他内容会取消登录：不会读取手机号/密码，也不会生成二维码；只有确认切换后才会进入对应登录流程。
确认切换会替换本地会话；如果正在后台刷课，切换前会先停止刷课。此提示只是保护单账号会话，
本项目不支持多账号同时登录或同时刷课。

要在浏览器中扫码，双击 `扫码登录（浏览器）.bat`，也可以运行下面的命令。

```bat
.venv\Scripts\superstar-checker.exe login --qr
```

要在独立窗口中扫码，双击 `扫码登录（独立窗口）.bat`，也可以运行下面的命令。

```bat
.venv\Scripts\superstar-checker.exe login --qr --terminal
```

`--terminal` 默认打开独立的 Windows 窗口。要在终端中直接显示二维码，可追加 `--half-block` 使用半块字符，或追加 `--ascii` 使用纯 ASCII 字符。

用学习通 App 的「扫一扫」扫描二维码，在手机上确认登录。二维码约 150 秒过期，程序最多显示 4 张码。

## 登录引导机制

MCP 进程里没有有效会话时，任何工具的报错都会**自带可执行的登录命令**，AI 会原样转给你：

在项目根目录也可以直接运行：

```powershell
.venv\Scripts\superstar-checker.exe login
```

在终端里输入手机号和密码（有 `*` 回显，Backspace 删除、Esc 清空），密码**不经过对话**。
不想输密码就在同一条命令后面加 `--qr` 改扫码（`login_guide` 会把两条都给你）。
登录成功后 MCP 进程会自动从磁盘恢复会话（`ensure_login` 内置 reload），无需重启。
AI 也可主动调用 `login_guide` / `login_status` 工具获取这条命令和操作步骤。

## 贡献者

MicroYume 维护本项目。OpenAI Codex 协助开发了作业导出和 Markdown 选项复核功能。

## 许可证

项目采用 [MIT 许可证](LICENSE)。字体解码和映射表的上游来源见 [第三方声明](THIRD_PARTY_NOTICES.md)。
