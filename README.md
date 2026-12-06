# superstar-checker

超星学习通 MCP 服务器。支持查询课程和作业、将题目导出为 HTML、PDF 或 Markdown、暂存答案、查询成绩和获取课件。
也可启动视频和文档学习任务。MCP 服务通过 HTTP 请求访问学习通，扫码登录可在浏览器或原生窗口显示二维码。

## 安装

在项目根目录打开 PowerShell，使用 Python 3.10 或更新版本：

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -e .
```

## MCP 客户端配置

将示例路径替换为安装后的 `superstar-checker-mcp.exe` 的实际路径：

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
| `get_courses` | 课程列表（course_id / class_id / cpi 是后续所有课程级工具的参数） |
| `get_chapters` | 章节树，标注每节任务数与完成状态 |
| `study_chapter` | 文档/阅读打卡（秒级）；`include_videos=true` 时同步刷视频（真实时长，慎用） |
| `start_studying` | **后台刷整门课**：视频按真实时长 1x 播放，不跳进度；立即返回 |
| `study_status` | 后台任务实时进度（当前章节/视频、已处理数量） |
| `stop_studying` | 优雅停止，进度保留在服务端，下次自动续播 |
| `get_inbox_folders` | **收件箱文件夹列表**（自建文件夹 + 各夹通知数/未读数） |
| `get_inbox_notices` | **收件箱通知**（支持按文件夹名/关键字/未读过滤）。老师的作业/测验通知解析为结构化条目：作业名、课程/班级/作业 ID、发布时间、直达链接、已读状态；普通通知返回发件人+正文 |
| `get_homeworks` | "作业"栏列表（标题/状态/截止时间；很多课程此处为空） |
| `get_todos` | 汇总在读课程的作业栏、收件箱和章节测验，按截止时间排序，支持按日期范围查询 |
| `get_quizzes` | **扫描章节测验**（本课程作业的实际存在形式，隐藏在章节任务点里，自带 enc 签名）。逐章扫描有增量缓存，量大时分批调用 |
| `get_quiz_questions` | 查看章节测验题目（只读）。题干/选项已自动破解超星字体反爬，返回正常中文 |
| `get_homework` | 抓取"作业"栏作业的题目（同样支持字体反爬解码） |
| `extract_questions` | 提取作业或章节测验，可选离线 HTML、PDF、Markdown 或在对话中查看 |
| `review_question_markdown` | 导出 Markdown 后，让有视觉能力的 AI 分批核对题干、选项字母和配图 |
| `save_homework` | 暂存后重新打开草稿，逐题逐空核对。结果标出空白、不一致和无法读取的位置。正式提交仍由你在学习通完成 |
| `diagnose_homework` | 按题号检查配图、填空框和最近一次暂存结果，生成可直接转发的问题报告 |
| `get_homework_score` | 已批阅作业的得分与正确答案 |
| `export_mistakes` | 将一份已批阅作业中明确判错的题导出成 Markdown，题图保存在同目录的 `images/` 中 |
| `get_materials` | 章节附件（PPT/PDF/视频）下载直链 |

单选传 `"A"`，多选传 `"ABD"`，判断传 `"true"` 或 `"false"`，简答和论述传纯文本。多空题按页面顺序传列表，如 `{"q1": ["|x|", "电流"]}`。旧写法 `{"q1": "电压|电流"}` 也可用。答案本身含竖线时请用列表。

## 作业暂存漏空、题图看不到时怎么查

学习通可能显示暂存成功，但重新打开作业后，其中一空仍是空的。现在可以说「暂存这份作业，告诉我哪些空没存上」。工具会重新打开同一份草稿，逐空核对。比如一道题填了两个空，第二空回读为空时，结果会指出题号和「第 2 空为空」。若页面标明空数，少给一个答案会在发送前收到提示。

`save_homework` 的 `platform_accepted` 记录平台回执，`status=true` 表示本次所有答案都已回读一致。每道题、每一空的结果见 `verification.items`。

- **反馈问题**　说「检查这份作业的第 1 题，生成一份可以发给开发者的报告」。复制 `report` 里的文字即可。报告只列工具版本、题号、题型、图片读取情况和填空状态，省去手工删除账号、题目和答案的步骤。暂存后在同一个 MCP 进程里检查，还能看到上次发送的答案数量和逐空回读结果。重启后仍可检查当前页面。命令行用户可运行 `superstar-checker diagnose-homework "作业详情链接" --question 1`。

## 汇总各门课的待办、复习已批阅的错题

- **查待办**　说「查我本周要交的作业，把截止时间未知的另列」。`get_todos` 接受 `due_from`、`due_to`（YYYY-MM-DD，含首尾）。提交状态缺失时标为“待确认”。把返回的 `next` 原样传给 `cursor` 续查，直到 `complete=true`。以最后一批清单为准，同一项会随作业栏回报的状态更新。每个文件夹最多读取 20 页通知，每门课的作业栏最多读取 10 页，读取受限时结果会附上说明。
- **导出错题**　说「把这份已批阅作业的错题导出到 Obsidian」。结果给出 `markdown_path`、判错/判对/半对/未知计数。把包含 `错题本.md` 和 `images/` 的整个文件夹复制进笔记库即可。只看到答案差异、平台未给出明确判错标记的题不会收入。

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

老师布置作业走"通知"渠道，收件箱里作业类通知自带结构化附件（作业 ID + 直达链接）：

```bat
.venv\Scripts\superstar-checker.exe inbox-folders          :: 文件夹列表
.venv\Scripts\superstar-checker.exe inbox --folder "课程通知"
.venv\Scripts\superstar-checker.exe inbox --folder "课程通知" --unread
.venv\Scripts\superstar-checker.exe inbox --kw 作业         :: 全收件箱按关键字搜
```

接 MCP 后一句话即可：**「看看我收件箱里有没有没读的作业通知，整理成清单」**——AI 会调
`get_inbox_folders` + `get_inbox_notices(unread_only=true)`，按课程归并输出。

## 刷课协议（重要）

`start_studying` 按实际时长在后台推进视频进度，完成状态以学习通的响应为准。
用 `study_status` 查看进度，用 `stop_studying` 暂停任务。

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
.venv\Scripts\superstar-checker.exe quizzes <course_id> <class_id> <cpi> --max-chapters 40   :: 扫描章节测验
.venv\Scripts\superstar-checker.exe quiz <course_id> <class_id> <cpi> <knowledge_id> <jobid> :: 看测验题目
.venv\Scripts\superstar-checker.exe homework <work_id> <detail_url>
.venv\Scripts\superstar-checker.exe inbox-folders
.venv\Scripts\superstar-checker.exe inbox --folder "课程通知" --unread
.venv\Scripts\superstar-checker.exe materials <course_id> <class_id> <cpi>
```

## 测试

```powershell
.venv\Scripts\python.exe -m pip install -e ".[test]"
.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py"
```

## 已知限制

- 考试（exam）不支持：签名参数依赖页面内 iframe，纯 HTTP 不可靠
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
| `扫码登录.bat` | 浏览器里显示二维码，学习通扫一扫即可，全程不输入密码 |
| `扫码登录命令行.bat` | 无浏览器兜底：Win32 原生像素窗口显示二维码 |
| `登录超星.bat` | 交互式登录（密码 `*` 回显，不经过任何对话） |
| `退出登录.bat` | 清除会话（换账号用：先退出再点登录） |

MCP 进程会自动感知磁盘会话变化（登出/换号后无需重启）。

## 扫码登录（推荐，全程不碰密码）

如果本机已有登录会话，密码登录和扫码登录都会先显示当前 uid，并询问是否切换账号。
直接回车或输入其他内容会取消登录：不会读取手机号/密码，也不会生成二维码；只有确认切换后才会进入对应登录流程。
确认切换会替换本地会话；如果正在后台刷课，切换前会先停止刷课。此提示只是保护单账号会话，
本项目不支持多账号同时登录或同时刷课。

双击 `扫码登录.bat`，或命令行：

```bat
.venv\Scripts\superstar-checker.exe login --qr
```

如果浏览器打开慢、卡顿或不可用，双击 `扫码登录命令行.bat`，或运行：

```bat
.venv\Scripts\superstar-checker.exe login --qr --terminal
```

命令行模式默认打开 Win32 原生像素窗口，二维码按正方形像素绘制，不受终端字体宽高比影响；
若原生窗口不可用，可追加 `--half-block` 使用半块字符，或追加 `--ascii` 使用纯 ASCII 兼容模式。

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
