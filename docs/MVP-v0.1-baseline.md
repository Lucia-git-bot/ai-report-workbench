# AI报告工作台 MVP v0.1 基线

## 1. 基线信息

- 基线名称：AI报告工作台 MVP v0.1
- 记录日期：2026-08-26
- 运行方式：Windows 本地 Web App
- 技术架构：FastAPI + Python + 原生 HTML/CSS/JavaScript + openpyxl
- 服务地址：`http://127.0.0.1:8000`
- 数据存储：无数据库；上传文件和生成结果使用服务进程的本地临时目录
- Git 状态：记录本基线时，当前项目目录尚未初始化为 Git 仓库，因此没有可用的 commit 或 tag

## 2. 三个模块的实现状态

### 2.1 热门意图分析

状态：MVP真实功能已完成并通过历史数据验证。

- 支持上传本期和上期热门意图 Excel。
- 支持填写本期开始日期和结束日期。
- 直接复用独立的 `app/services/hot_intent_processor.py` 处理数据。
- 支持清洗、意图汇总、占比、排名和前20名排名变化计算。
- 页面展示清洗后总命中次数、有效意图数、Top1、分析摘要和Top20。
- 支持下载包含全部有效意图的最终 Excel。
- 正式业务规则以 `docs/hot-intent-processing-spec.md` 为准。
- 历史样例验收结果：总命中次数886，有效意图数104。

### 2.2 未知问题分析

状态：MVP页面、Python处理流程、接口和Excel导出已完成；默认仍为本地Demo模式，待接入真实模型。

- 支持上传未知问题 Excel 和 AI知识库 Excel。
- 流程包含问题清洗、问题归并、标准问法生成、类别判断、知识库匹配和新增FAQ候选筛选。
- 页面展示新增FAQ候选、已有FAQ覆盖、部分匹配/人工确认三个结果分组。
- 支持下载完整分析 Excel。
- 保留 `UnknownIssueAIProvider` 接口及 OpenAI兼容 Provider。
- 未配置真实 AI API 时，默认使用历史验证结果回放的 Demo Provider。
- Demo Provider 仅用于历史样例和产品流程演示，不能证明对任意新数据具备真实语义分析能力。
- 正式业务规则以 `docs/unknown_issue_processing_spec.md` 为准。

### 2.3 周报生成

状态：MVP真实功能已完成并通过历史数据验证。

- 支持上传 AI读取数据表、热门意图结果和AI知识库全集三份 Excel。
- 支持可选输入本期新增问题，每行一条。
- 复用 `app/services/report_data_builder.py` 完成 Excel 到 report-data 的解析与校验。
- 复用 `app/services/report_html_generator.py` 将 report-data 注入锁定的固定HTML模板。
- 页面展示报告周期和生成状态。
- 支持直接打开和下载生成后的HTML周报。
- 不从历史HTML读取或补齐业务数据。
- report-data 结构以 `docs/report-data.schema.json` 和 `docs/report-data-design.md` 为准。

## 3. 当前启动方式

推荐方式：

1. 双击项目根目录的 `AI报告工作台.bat`，或将其复制到桌面后双击。
2. 启动入口会检查服务是否已运行；未运行时通过项目虚拟环境启动FastAPI，运行后自动打开浏览器。
3. 默认进入 `http://127.0.0.1:8000/#hot-intent`。

备用方式：

- 双击项目根目录的 `start.bat`。
- PowerShell 中运行 `./start.ps1`。
- 启动窗口需要保持运行；关闭启动窗口或终止对应Python进程会停止服务。

## 4. 自动测试基线

- 测试日期：2026-08-26
- 测试命令：`.venv\Scripts\python.exe -m unittest discover -s tests -v`
- 测试总数：83
- 通过：83
- 失败：0
- 错误：0
- 结果：全部通过

测试覆盖热门意图处理与接口、未知问题处理与Provider、周报数据构建、固定模板HTML生成、三个网页模块及历史样例流程。

## 5. 敏感信息基线

- 未发现高置信度的真实 API Key、Token、密码或私钥。
- `config/ai.example.json` 仅包含占位示例值，可以作为配置说明保留。
- 真实本地AI配置文件 `config/ai.json` 已由 `.gitignore` 排除。
- `.env`、`.env.*` 和 `config/*.local.json` 已由 `.gitignore` 排除；`.env.example` 允许提交占位示例。
- 真实凭证不得写入源码、测试、文档、示例配置或版本提交。

## 6. 当前已知限制

- 当前仅绑定 `127.0.0.1:8000`，只能从运行服务的本机访问，尚未开放局域网访问。
- 无登录、权限控制、数据库、云存储、多用户并发管理和历史任务管理。
- 生成结果保存在服务进程的临时目录；服务重启后，旧下载链接可能失效。
- 未知问题模块未配置API时使用Demo历史回放，新的未知问题数据需要真实模型才能完成可靠的语义分析。
- 真实 OpenAI兼容 API 的可用性、费用、限流、超时和数据合规尚未进入本基线验收范围。
- 周报使用固定HTML模板；本基线不包含在线编辑、PDF生成或报告历史归档。
- 当前项目尚未初始化为 Git 仓库，因此尚不能通过Git标签完整恢复本基线。

## 7. 后续版本规划

- v0.2：接入并验证真实 AI API，完善配置、异常处理、调用日志和数据安全策略。
- v0.3：支持同一局域网访问，并补充主机防火墙、访问控制、并发和部署说明。

## 8. 恢复说明

本基线记录时项目没有Git仓库，所以当前不存在 `v0.1-mvp-baseline` 标签，不能直接执行Git恢复。完成Git初始化并创建基线提交和标签后，推荐通过新分支恢复，避免覆盖现有开发内容：

```powershell
git switch -c restore-v0.1 v0.1-mvp-baseline
```

若需要让当前分支回到该基线，应先备份或提交当前修改，再执行有破坏性的重置操作；不得在存在未保存工作时直接重置。
