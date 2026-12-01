# superstar-checker

超星学习通 MCP 服务器。支持查询课程和作业、提取题目和导出 PDF、暂存答案、查询成绩和获取课件。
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
| `get_quizzes` | **扫描章节测验**（本课程作业的实际存在形式，隐藏在章节任务点里，自带 enc 签名）。逐章扫描有增量缓存，量大时分批调用 |
| `get_quiz_questions` | 查看章节测验题目（只读）。题干/选项已自动破解超星字体反爬，返回正常中文 |
| `get_homework` | 抓取"作业"栏作业的题目（同样支持字体反爬解码） |
| `extract_questions` | 提取作业或章节测验，返回精简题目或导出 PDF。用户未指定格式时会先询问 |
| `save_homework` | **仅暂存**作业/测验答案（AI 在对话中作答后传入 `{题目id: 答案}`）。**本系统不支持自动提交**——暂存后请在学习通 App/网页人工核对并手动提交 |
| `get_homework_score` | 已批阅作业的得分与正确答案 |
| `get_materials` | 章节附件（PPT/PDF/视频）下载直链 |

答案格式：单选 `"A"`、多选 `"ABD"`、判断 `"true"/"false"`、填空多空用 `|` 分隔、简答/论述给纯文本。

## 提取题目与导出 PDF

把学习通作业链接发给 AI，说「提取这份作业的题目」。AI 调用 `extract_questions`，并询问是否导出 PDF。也可以直接说「提取这份作业并导出 PDF」。支持作业链接、已列出的作业 ID，以及 `get_quizzes` 返回的章节测验参数。

- 精简文本默认每批 20 题，包含题号、题型、题干、选项和空数。图片按题号和图号附在结果里。可用 `start` 和 `limit` 选择题目范围。
- PDF 保存在用户目录的 `.superstar-checker/exports`。调用结果只包含摘要、文件路径和 MCP 资源链接。图片无法读取时，PDF 会在对应位置标出。
- 含 TeX 或 MathML 源内容的公式以文字保留，图片形式的公式按原图嵌入。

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

## 许可证

项目采用 [MIT 许可证](LICENSE)。字体解码和映射表的上游来源见 [第三方声明](THIRD_PARTY_NOTICES.md)。
