# 同仁医院未知问题：本地候选检索开关（阶段二 B 最小接入）

## 1. 目的与默认行为

把阶段一完成的 `hospital_knowledge_candidate_retriever` 接到同仁医院未知问题分析的知识库匹配环节：
打开开关后，候选由 **Python 本地检索**产生（默认 Top30），AI 只对这批候选做既有的四维锚点评分，
不再调用“AI 读整库选候选”的高 Token 调用。

**默认关闭**：不设置任何开关时，正式链路与改造前完全一致（`config/ai.json` 未做任何修改）。

## 2. 开关

| 配置位置 | 键 / 变量 | 取值 | 默认 |
| --- | --- | --- | --- |
| 环境变量（优先） | `UNKNOWN_ISSUE_AI_HOSPITAL_RETRIEVER` | `on` / `off` | `off` |
| 环境变量（优先） | `UNKNOWN_ISSUE_AI_HOSPITAL_CANDIDATE_LIMIT` | 正整数（上限 200） | `30` |
| `config/ai.json` → `unknown_issue` 段 | `hospital_retriever` | `on` / `off` | 未配置（视为 `off`） |
| `config/ai.json` → `unknown_issue` 段 | `hospital_candidate_limit` | 正整数 | 未配置（视为 `30`） |

解析顺序：环境变量 > 配置文件 > 默认值。开关与既有的 `retrieval_mode` **互相独立**，
不改动 `retrieval_mode` 的语义（`legacy_gpt_catalog` / `local_hybrid` / `shadow` 行为保持原样）。

取值非法（如 `UNKNOWN_ISSUE_AI_HOSPITAL_RETRIEVER=yes`）会直接报错，不会静默按 off 处理。

## 3. 生效范围

只有 **同仁医院周度未知问题分析** 的 provider（`app/services/unknown_issue_ai_provider.py::OpenAIUnknownIssueAIProvider`）
会读取该开关。崆峒胜境（景区）使用独立的 provider 与独立的检索器；热门意图分析、周报生成、
数据清洗均不经过此处，未做任何改动。

## 4. 调用链对比（`score_knowledge_matches`）

| 步骤 | 开关关闭（默认，现状） | 开关打开 |
| --- | --- | --- |
| 候选来源 | `_select_knowledge_candidates()`：把**整库**知识库分批交给 AI 选候选（`KNOWLEDGE_CATALOG_BATCH_BYTE_BUDGET = 80KB`，历史 506 条 ≈ 2 批） | `hospital_unknown_issue_retrieval.select_hospital_candidates()`：Python 本地 BM25/RRF 检索，取 Top30 |
| 影子日志 | `retrieval_mode=shadow` 时仍打印 `Local retrieval shadow ...` | 打印 `Hospital local retrieval issue_id=... kb_items=... candidates=30 limit=30 elapsed_ms=...` |
| 评分调用 | 1 次（对 ≤12 条候选） | 1 次（对 Top30 候选），Prompt、锚点、`candidate_limit`、返回结构完全不变 |
| 清洗归并 / 新增FAQ复核 / 落盘 | 不变 | 不变 |

## 5. 失败行为（不允许静默退化）

本地检索失败（索引异常、知识库为空、返回空候选）时会抛出 `HospitalRetrievalError`，
provider 立即转换为 `AIProcessingError` → 接口返回 502 并在 message 中说明原因，
**不会**回退到整库 AI 候选检索，也不会继续评分。日志中可看到
`本地知识库候选检索失败（...），已中止本次匹配（不会回退到整库AI候选检索）`。

## 6. 打开 / 回退

```powershell
# 打开（仅当前 PowerShell 会话；需要用同一窗口启动服务）
$env:UNKNOWN_ISSUE_AI_HOSPITAL_RETRIEVER = "on"
$env:UNKNOWN_ISSUE_AI_HOSPITAL_CANDIDATE_LIMIT = "30"
.\.venv\Scripts\python.exe scripts\start_web.py --no-browser

# 回退：关掉开关或删除变量后重启服务即可；配置文件方式同理
$env:UNKNOWN_ISSUE_AI_HOSPITAL_RETRIEVER = "off"
```

本轮**未启用**生产模式，也**未**在 `config/ai.json` 写入该开关。

## 7. 最小本地验证

```powershell
cd C:\Users\Administrator\Documents\Codex\2026-08-18\new-chat-2

# 单元测试：开关解析、Top30 选择、失败必须报错不回退、默认链路不变
.\.venv\Scripts\python.exe -m pytest tests\test_hospital_retriever_switch.py -q

# 阶段一检索器自身的回归
.\.venv\Scripts\python.exe -m pytest tests\test_hospital_knowledge_candidate_retriever.py -q

# 只看开关解析结果（不调用 AI，不改任何数据）
.\.venv\Scripts\python.exe -c "from app.services.hospital_unknown_issue_retrieval import resolve_hospital_retriever_config as r; print(r())"
```

## 8. 未包含的内容

- 未改 Prompt、模型、评分规则、输出格式、结果落盘逻辑；
- 未改崆峒胜境、热门意图、周报、数据清洗；
- 未做 Embedding/向量库，未重新设计检索算法；
- 未接入人工标注与召回率评估（阶段二 A 的代码保留，未继续开发）。
