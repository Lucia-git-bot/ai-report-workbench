# AI报告工作台项目开发总结

更新日期：2026-09-16  
当前分支：`v0.4-workflow-integration`

## 1. 文档目的

本文汇总本轮对话中已经确认和实现的项目能力、版本演进、运行方式、测试状态及后续注意事项。本文是项目状态说明，不替代各模块正式业务规则文档。

正式规则来源：

- 热门意图分析：`docs/hot-intent-processing-spec.md`
- 未知问题分析：`docs/unknown_issue_processing_spec.md`
- 周报中间数据：`docs/report-data.schema.json`、`docs/report-data-design.md`
- v0.1基线：`docs/MVP-v0.1-baseline.md`

## 2. 技术架构

- 后端：FastAPI + Python
- 前端：原生 HTML、CSS、JavaScript
- Excel：openpyxl
- 数据存储：无数据库；上传文件和生成结果保存在服务进程的临时目录中
- AI调用：保留统一 Provider 接口，当前真实接口为 LiteLLM Responses API，并保留本地 Demo 回放
- 部署形态：Windows 单机启动；当前已支持同一局域网访问

所有核心处理规则均封装在 `app/services/`，FastAPI 和前端只负责调用、展示及下载，不重复实现业务规则。

## 3. 版本演进

### 3.1 MVP v0.1

- 完成热门意图分析、未知问题分析和周报生成三个模块。
- 建立独立处理器、FastAPI接口、网页交互和下载能力。
- 初始化 Git 并创建基线提交。
- 基线标签：`v0.1-mvp-baseline`
- 基线提交：`271e4a6`

### 3.2 v0.2 真实AI接入

- 验证公司AI网关的标准 OpenAI Chat Completions 协议。
- 未知问题模块正式接入真实公司AI Provider。
- 支持环境变量和本地 `config/ai.json` 持久化配置。
- 保留 Demo Provider 作为未配置AI时的回退和历史样例测试模式。
- 版本标签：`v0.2-real-ai`
- 对应提交：`a1531dc`

### 3.3 v0.3 局域网访问

- 当前开发分支：`v0.3-lan-access`
- 服务监听地址由本机回环改为所有网络接口。
- 因局域网实测8000端口不可达、8001端口可达，工作台统一改用8001端口。
- 当前监听：`0.0.0.0:8001`

## 4. 三个业务模块现状

### 4.1 热门意图分析

状态：真实数据处理、网页展示和Excel下载均已完成。

主要流程：

1. 上传本期和上期热门意图Excel。
2. 填写报告开始日期和结束日期。
3. 调用 `app/services/hot_intent_processor.py`。
4. 完成清洗、按意图名称汇总、占比计算、排名和前20名排名变化。
5. 页面展示总命中次数、有效意图数、Top1、分析摘要和Top20。
6. 下载包含全部有效意图的Excel。

历史样例验收基线：

- 清洗后总命中次数：886
- 有效意图数：104
- Top1：服务-预约挂号
- 第21名以后排名变化为空

接口：

- `GET /api/v1/hot-intent/requirements`
- `POST /api/v1/hot-intent/analyze`
- `GET /api/v1/hot-intent/download/{analysis_id}`

### 4.2 未知问题分析

状态：Python处理、网页流程、Excel导出、Demo回放和真实公司AI调用均已完成。

主要流程：

1. 上传未知问题Excel和AI知识库Excel。
2. 问题清洗。
3. 问题归并。
4. 生成标准问法并判断类别。
5. 进行知识库语义匹配和综合评分。
6. 输出已有FAQ覆盖、部分匹配/人工确认和新增FAQ候选。
7. 下载完整分析Excel。

核心文件：

- `app/services/unknown_issue_processor.py`：正式业务处理规则
- `app/services/unknown_issue_ai_provider.py`：真实AI Provider及配置读取
- `app/services/unknown_issue_demo_provider.py`：历史验收结果回放

AI模式选择：

1. `UNKNOWN_ISSUE_AI_MODE=demo` 时强制使用Demo。
2. 自动模式下，优先读取 `LITELLM_API_KEY` 和LiteLLM环境参数。
3. 非敏感Provider参数可从本地 `config/ai.json` 读取。
4. 未配置API Key时回退Demo Provider。

真实AI通过 LiteLLM Responses API调用 `POST /responses`，默认模型为 `gpt-5.6-sol`、reasoning effort为 `medium`，Header包含Bearer鉴权及公司要求的 `UserName`。启动日志只显示Provider类型和模型名称，不显示API Key或用户名。

知识库本地候选召回 `local_hybrid` 当前仍为 `shadow` 模式：正式业务结果继续使用Legacy候选检索链路，本地Top30只用于对照审计，不替换正式结果；真实端到端A/B尚未完成。

AI分组完整性要求：

- 每条有效原始问题必须有且仅有一个最终分组。
- 同时检查遗漏、重复和不存在的 `source_order`。
- 重复问题会连同候选分组交给AI重新裁决。
- 漏项会单独提交AI补全。
- 最多自动修复2轮，仍不完整时返回明确错误，不静默丢弃数据。
- 未知问题前端等待时间当前为30分钟。

接口：

- `POST /api/v1/unknown-issue/analyze`
- `GET /api/v1/unknown-issue/download/{analysis_id}`

### 4.3 周报生成

状态：Excel解析、report-data校验、固定模板HTML生成及网页接入均已完成。

主要流程：

1. 上传AI读取数据表、热门意图结果和AI知识库全集三份Excel。
2. 可选填写本期新增问题，每行一条。
3. `app/services/report_data_builder.py` 将Excel解析为符合Schema的report-data。
4. 生成前执行日期、汇总、比例、Top20、长尾和知识库条数等校验。
5. `app/services/report_html_generator.py` 将report-data注入锁定的固定模板。
6. 页面显示报告周期及状态，并支持打开或下载HTML。

周报生成不读取历史HTML中的业务数据，不修改固定模板结构、CSS或JS渲染逻辑。

接口：

- `POST /api/v1/weekly-report/generate`
- `GET /api/v1/weekly-report/open/{report_id}`
- `GET /api/v1/weekly-report/download/{report_id}`

## 5. AI本地配置与安全

真实API Key只能通过未纳入Git的环境变量 `LITELLM_API_KEY` 提供；`config/ai.json` 只保存非敏感Provider参数，安全示例位于 `config/ai.example.json`。

配置结构：

```json
{
  "unknown_issue": {
    "provider": "litellm",
    "base_url": "https://litellm-ai.cemsmart.com/v1",
    "model": "gpt-5.6-sol",
    "wire_api": "responses",
    "reasoning_effort": "medium",
    "http_headers": { "UserName": "lushuqin" },
    "timeout_seconds": 180,
    "candidate_limit": 12,
    "retrieval_mode": "shadow",
    "json_mode": true
  }
}
```

主要环境变量：

- `LITELLM_API_KEY`
- `LITELLM_BASE_URL`
- `LITELLM_MODEL`
- `LITELLM_USERNAME`
- `LITELLM_REASONING_EFFORT`
- `UNKNOWN_ISSUE_AI_MODE`

安全约束：

- `config/ai.json`、`.env`、证书和常见敏感配置已由 `.gitignore` 排除。
- API Key只在后端使用，不进入前端、日志、测试或Git提交。
- `config/ai.json` 不在静态资源目录中，网页不能直接访问。
- 日志和错误信息不得回显完整API Key。

## 6. 当前启动和访问方式

实际Uvicorn启动器：`scripts/start_web.py`

正式启动入口：

- `start.bat`

`start.ps1` 是PowerShell备用入口，两者均调用 `scripts/start_web.py`。旧 `AI报告工作台.bat` 已确认删除，不再作为当前启动方式。

当前地址：

- 监听地址：`0.0.0.0:8001`
- 本机访问：`http://127.0.0.1:8001/#home`
- 局域网访问：`http://<LAN-IP>:8001/#home`
- 健康检查：`http://127.0.0.1:8001/api/health`

启动窗口必须保持运行，关闭窗口或停止对应Python进程即停止服务。局域网其他电脑仍可能需要Windows防火墙允许TCP 8001入站访问；当前改造不包含公网开放、登录或权限系统。

## 7. 最近验证结果

端口调整后的实际验证：

- Uvicorn成功监听 `0.0.0.0:8001`。
- 本机健康检查返回HTTP 200。
- 本机通过局域网IP访问健康检查返回HTTP 200。
- 启动专项测试：4项通过。
- 全量自动测试：99项通过，0失败，0错误。
- 测试结束后已停止临时服务并释放8001端口。

当前工作树于2026-09-16重新运行全量自动测试：343项通过，0失败，0错误。

全量测试命令：

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py"
```

## 8. 当前限制

- 无登录、用户权限、操作审计和公网访问能力。
- 无数据库、历史任务列表和持久化下载记录。
- 上传及生成文件位于进程临时目录，服务重启后旧下载链接可能失效。
- Demo Provider只适用于历史样例演示；任意新数据应配置真实公司AI。
- 真实AI运行耗时受数据量、模型响应和公司网关状态影响。
- 局域网可达性还受Windows防火墙、终端安全策略和网络隔离策略影响。

## 9. Git与恢复

已确认版本点：

- `v0.1-mvp-baseline`：MVP v0.1基线
- `v0.2-real-ai`：真实AI接入版本
- 当前分支：`v0.4-workflow-integration`

推荐从标签创建恢复分支，避免覆盖当前开发内容：

```powershell
git switch -c restore-v0.1 v0.1-mvp-baseline
```

或：

```powershell
git switch -c restore-v0.2 v0.2-real-ai
```

执行恢复前应先保存或提交当前修改，不应在存在未保存工作时直接执行破坏性重置。

## 10. 当前工作树注意事项

当前稳定版准备已确认：旧 `AI报告工作台.bat` 保持删除，不恢复。该旧包装器写死了历史项目路径、8000端口和 `#hot-intent`；当前统一由 `start.bat` 调用 `scripts/start_web.py`，使用8001端口并打开 `#home`。后续如需桌面入口，应按当前架构单独重建。

## 11. 后续建议

1. 如需桌面快捷入口，基于当前 `start.bat`、8001端口和 `#home` 单独重建。
2. 由同事电脑访问 `http://<LAN-IP>:8001/#home` 完成真实跨设备验收。
3. 若8001被拦截，再单独评估Windows防火墙入站规则，不改业务代码。
4. 后续若面向更多用户使用，再规划登录、权限、任务持久化、并发控制和部署方案。
