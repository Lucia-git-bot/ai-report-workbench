# AI 报告工作台 MVP

一个本地优先的网页工作台。当前版本已接入「热门意图分析」和「未知问题分析」V0.1。

## 技术方案

- 后端：FastAPI + 两个独立 Python 处理模块
- Excel：openpyxl，仅处理 `.xlsx` 文件
- 前端：原生 HTML、CSS、JavaScript（无需 Node.js 或打包步骤）
- 存储：无数据库；原始上传文件处理后立即删除，结果文件在服务进程的临时目录中保存至服务停止
- 部署：本地单进程运行，后续可平滑改为容器或云服务

## 本地运行

首次使用时，在 PowerShell 中创建环境并安装依赖：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

以后优先双击项目根目录的 `start.bat`，也可以在命令提示符中执行：

```bat
start.bat
```

脚本会启动服务并自动打开 <http://127.0.0.1:8000/#hot-intent>。启动窗口需要保持打开，关闭窗口即停止服务。

PowerShell 用户也可以执行 `.\start.ps1`，两种入口使用同一个 Python 启动器。

如需像普通软件一样从桌面启动，请将项目根目录的 `AI报告工作台.bat` 复制到桌面。以后双击桌面上的该文件即可：如果服务尚未运行，会最小化启动服务并等待就绪；如果服务已经运行，则直接打开网页。

如果系统没有 `python` 命令，请将第一行替换为本机 Python 3.11+ 的完整路径。

## 当前范围

- 三个左侧模块入口与响应式页面框架
- 「热门意图分析」的本期/上期 Excel 上传、日期输入与真实处理
- 清洗后总命中次数、有效意图数、Top1和Top20榜单展示
- 下载包含全部有效意图的最终Excel
- 「未知问题分析」集成问题清洗、归并、标准问法生成、知识库匹配和新增FAQ筛选，并支持完整Excel下载
- 「周报生成」支持上传三份Excel、可选填写本期新增问题，并打开或下载固定模板HTML周报
- 用户可理解的文件、结构、字段和日期错误提示

## 从 report-data 生成固定模板周报

本命令只替换固定模板中的 `report-data` JSON数据区，不修改HTML结构、CSS或JS：

```powershell
.\.venv\Scripts\python.exe scripts\generate_report_html.py `
  --report-data outputs\report-data-v0.1\report-data.json `
  --output outputs\report-html-v0.1\同仁医院周报.html `
  --validation-output outputs\report-html-v0.1\validation-results.json
```

默认模板为 `app/templates/weekly_report_template.html`。如需核验其他锁定模板副本，可额外传入 `--template`。

## 未知问题 AI 配置

当前MVP在没有配置API Key时，会自动使用已经通过历史验收的本地Demo回放，因此可以直接用同仁医院历史样例完成上传、分析、展示和Excel下载流程。

本地Demo只用于当前历史样例演示，不代表对任意新数据进行了真实语义分析。配置公司AI网关的API Key、UserName和模型后，系统会自动切换到真实公司AI Provider，通过标准OpenAI Chat Completions协议调用 `POST /chat/completions`，无需修改处理器或网页。

自动模式的选择顺序为：显式自定义Provider、已配置的OpenAI兼容API、本地Demo。即使机器上残留了历史回放路径，只要API配置完整，仍会优先运行真实AI。

### 方式一：配置文件

首次使用真实AI时，由用户本人在本机将 `config/ai.example.json` 复制为
`config/ai.json`，然后手动填写以下四项：

```json
{
  "unknown_issue": {
    "base_url": "https://azure_openai.vocustcorp.com/openai/v1",
    "api_key": "<YOUR_LOCAL_API_KEY>",
    "username": "<YOUR_COMPANY_USERNAME>",
    "model": "gpt-5.6-luna"
  }
}
```

`config/ai.json` 已加入 `.gitignore`，不会作为项目文件提交，也不会由网页静态目录提供访问。请勿将真实凭证写入README、源码或前端文件。配置保存后无需再打开PowerShell设置环境变量；关闭旧服务，再双击 `AI报告工作台.bat` 即可自动读取本地配置并启动。

### 方式二：环境变量

```powershell
$env:COMPANY_AI_BASE_URL = "https://azure_openai.vocustcorp.com/openai/v1"
$env:COMPANY_AI_API_KEY = "你的API Key"
$env:COMPANY_AI_USERNAME = "你的公司UserName"
$env:COMPANY_AI_MODEL = "gpt-5.6-luna"
$env:UNKNOWN_ISSUE_AI_MODE = "auto"
```

推荐日常使用本地配置文件；环境变量适合临时覆盖或部署场景。统一支持以上四个 `COMPANY_AI_*` 环境变量。为兼容原有部署，仍可读取 `UNKNOWN_ISSUE_AI_BASE_URL`、`UNKNOWN_ISSUE_AI_API_KEY`、`UNKNOWN_ISSUE_AI_USERNAME`、`UNKNOWN_ISSUE_AI_MODEL`，以及通用的 `OPENAI_BASE_URL`、`OPENAI_API_KEY`、`OPENAI_USERNAME`、`OPENAI_MODEL`。配置值优先级为环境变量、本地 `config/ai.json`、Demo Provider。修改配置后必须停止旧服务并重新运行 `start.bat` 或双击 `AI报告工作台.bat`。

真实公司AI模式默认使用 `https://azure_openai.vocustcorp.com/openai/v1/chat/completions`，默认模型为 `gpt-5.6-luna`，也可将 `COMPANY_AI_MODEL` 设置为 `gpt-5.6-sol` 或 `gpt-5.6-terra`。启动日志会明确显示 `AI Provider: real company AI provider`；未配置API Key时显示 `AI Provider: demo provider`。

如已有自定义 Provider，仍可使用：

```powershell
$env:UNKNOWN_ISSUE_AI_PROVIDER = "your_package.provider:create_provider"
```

本地历史验收时，也可以显式指定已经确认的回放文件：

```powershell
$env:UNKNOWN_ISSUE_AI_REPLAY = "tests/fixtures/unknown_issue_historical_replay.json"
```

如果机器已经配置真实AI，但本次需要强制使用可重复的Demo测试模式：

```powershell
$env:UNKNOWN_ISSUE_AI_MODE = "demo"
```

恢复自动选择：

```powershell
$env:UNKNOWN_ISSUE_AI_MODE = "auto"
```

未配置API Key时不会报错，默认进入本地Demo模式。若配置文件损坏、模型名称缺失或真实AI服务请求失败，页面仍会显示对应的可理解错误提示。

验证持久化配置时，请先关闭设置过临时环境变量的PowerShell窗口及旧服务，再直接双击 `AI报告工作台.bat`。启动窗口应显示 `AI Provider: real company AI provider (model=...)`；日志只显示模型名称，不显示API Key或UserName。

## 目录

```text
app/
  api/                 # API 路由
  services/            # 业务服务与规则配置入口
  static/              # 页面、样式与交互
docs/                  # 业务输入与规则清单
```

## API

- `GET /api/health`：服务健康检查
- `GET /api/v1/hot-intent/requirements`：返回当前数据要求和规则状态
- `POST /api/v1/hot-intent/analyze`：上传两期Excel和周期，返回Top20及下载地址
- `GET /api/v1/hot-intent/download/{analysis_id}`：下载本次已生成的完整Excel
- `POST /api/v1/unknown-issue/analyze`：上传未知问题和知识库Excel，返回三类分析结果
- `GET /api/v1/unknown-issue/download/{analysis_id}`：下载本次未知问题完整分析Excel
- `POST /api/v1/weekly-report/generate`：上传三份Excel和可选新增问题，生成固定模板HTML周报
- `GET /api/v1/weekly-report/open/{report_id}`：在浏览器中打开本次HTML周报
- `GET /api/v1/weekly-report/download/{report_id}`：下载本次HTML周报
