# Superstar Checker 协作规范

本文件适用于 Superstar Checker 源码仓库。用户明确提出长期偏好或确认新的项目约定时，更新对应条目。单次任务的方案、日志和验收数字留在任务记录。

## 用户偏好

- 用中文直接给判断。简短问题用自然段，步骤、参数和对比用列表。交付写清使用入口、验证结果、尚待验证的事项和一项具体下一步。
- 需要用户填写配置或提供文件时，给一份可以直接复制的最小示例。配置说明优先放在用户首次使用的入口。
- 导出题目文件默认用老师的作业名，用户指定命名规则时按其规则命名。Markdown 导出后由具备视觉能力的 AI 核对原题、选项字母、文字和配图，指出看不清或对应不上的题号。
- 涉及 Release 时，报告完整可运行目录和最终包的实际大小。执行磁盘清理时，报告涉及磁盘的清理前后可用空间。

## 从哪里开始

<!-- CODEGRAPH_START -->
在定位代码或调用关系前，先看仓库根目录是否有 `.codegraph/`。有索引时优先用 `codegraph_explore` 或 `codegraph explore`，没有索引时用 `rg`。建立索引由用户决定。
<!-- CODEGRAPH_END -->

| 任务 | 先看哪里 |
| --- | --- |
| 安装、配置、MCP 工具说明 | [README.md](README.md) 和 [使用说明.md](使用说明.md) |
| 增改工具、参数或返回结构 | `server.py` 和 `cli.py` 查看入口，再到对应业务模块 |
| 登录、会话、HTTP 请求 | `client.py`、`session_store.py`、`qrlogin.py` |
| 作业、章节测验、题图和 PDF | `work.py`、`decode.py`、`question_content.py`、`question_export.py`、`question_pdf.py` |
| 后台进度、停止、重试 | `study.py` 和 `tests/test_media_reporting.py` |
| 打包和第三方声明 | `pyproject.toml`、[LICENSE](LICENSE)、[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) |

表中的 Python 模块位于 `src/superstar_checker/`。MCP 和 CLI 入口负责参数与输出，解析模块负责把平台页面转换为结构化数据，业务模块负责流程和状态。已有公开工具、参数及本地保存格式尽量保持兼容。

## 功能边界与验收

- 作业答案只能暂存，正式提交由用户在学习通操作。题目提取和 PDF 导出只读取平台题目。跨站跳转和下载先校验地址，每次请求保留明确的体积和超时边界。
- 题干、选项、配图和多空题数量共用一份结构化结果。改提取或 PDF 时，用合成样本覆盖中文、配图、公式和多空题。改排版时查看实际渲染的 PDF。用户未指定格式时保留询问，PDF 响应只给摘要和文件入口。
- 改学习进度时，用模拟时间和响应核对首次上报、续播、停止和平台未确认通过的情况。重试有上限，完成状态以平台响应为准。
- 本地测试使用合成页面、临时目录和模拟请求。真实账号、网页快照、课程内容、Cookie、令牌和个人编号只留在本机。记录故障时先脱敏。需要接触真实账号或改平台状态时，以本轮用户授权为准。

## 工作区与发布

- `Superstar_Checker/` 是 Git 工作区，保留源码、离线测试、公开文档和通用启动脚本。`.venv/`、构建缓存、IDE 设置、代理规划和用户数据留在本地，首次提交及发版前核对 Git 文件清单。
- 上一级的 `Superstar_Checker_Achive/` 是本地发布归档。版本压缩包放到对应日期目录，旧源码副本放到 `源码快照/`，私人调试资料放到 `本地资料/`。打包面向公开文件清单，版本号以 `pyproject.toml` 为准，并保留第三方声明和字体映射。
- 构建过程产物放在 Git 忽略的目录。发布前从干净的源码文件清单构建，在隔离目录验证安装、启动和 MCP 工具列表。上传 Release 或推送远端按用户指示执行。
- 清理时核对原文件的位置和用途，优先移动到可恢复的归档目录，保留正式 Release、旧源码和用户数据。

## 开发约定（oil-dev）

- 快测：`.venv\Scripts\python.exe -m unittest discover -s tests -p "{target}"`
- 门禁：`.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py"` 和 `.venv\Scripts\python.exe -m pip wheel --no-deps . -w dist`
- 高风险：`src/superstar_checker/client.py`、`src/superstar_checker/session_store.py`、`src/superstar_checker/work.py`、`src/superstar_checker/study.py`、`src/superstar_checker/server.py`、`pyproject.toml`
- 重构建：`pyproject.toml`、`src/superstar_checker/data/**`
- 文件上限：`600`

安装测试依赖用 `.venv\Scripts\python.exe -m pip install -e ".[test]"`。例如，把快测的 `{target}` 换成 `test_question_export.py`。局部快测目标为 30 秒内。全量离线检查和 wheel 构建集中在合并或发版前。
