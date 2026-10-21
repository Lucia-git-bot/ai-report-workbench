# 周报 `report-data` 数据结构设计

## 1. 设计结论

本设计把 Excel 数据处理与 HTML 展示彻底分开：

```text
Excel 原始文件
  → 后续的数据读取、校验、汇总和计算层
  → report-data.json
  → 固定 HTML 模板仅绑定和格式化展示
```

本文定义数据模型；Excel解析由 `app/services/report_data_builder.py` 独立实现。HTML/CSS及周报模板不属于该解析模块。

交付文件：

- `docs/report-data.schema.json`：JSON Schema Draft 2020-12，可用于结构校验。
- `docs/report-data.json`：基于本次材料的结构示例。
- `docs/report-data-design.md`：设计约定、字段说明和 HTML 绑定清单。

> 文件核对说明：材料目录中未发现名称完全等于“同仁医院周报_固定模板.html”的文件。本次模板字段识别以实际提供的“同仁医院周报（08.17-08.23）.html”为参考。该 HTML 只用于识别展示区域，内嵌历史值不作为业务数据源。

## 2. 总体结构

```text
report-data
├─ schemaVersion                 结构版本
├─ basicInfo                     客户、周期、源文件
├─ callOverview                  通话总览、日趋势、环比
├─ answerWithin20Seconds         20秒接通率
├─ satisfaction                 本期与上期满意度（参评数、好评数、好评率）
├─ aiAutoResolution              AI全自动解决率、日/月趋势
├─ hotIntents                    热门意图Top20、Top3、长尾
├─ knowledgeBase                 知识库总量、变更数、完整明细
└─ newQuestions                  外部传入的本期新增问题
```

## 3. 通用约定

1. 所有业务字段使用英文 `camelCase`。
2. 比率统一存储为 `0—1` 小数，例如 `0.5945`，HTML 可显示为 `59.45%`。
3. 不确定、未提供或无法可靠计算的值必须写为 `null`，不能用 `0` 代替。
4. 所有数量为非负整数；平均通话时长统一为秒。
5. 日期使用 `YYYY-MM-DD`，月份使用 `YYYY-MM`。
6. 环比统一为 `(currentValue - previousValue) / previousValue`；上期为 `0` 或缺失时，环比为 `null`。
7. 对比型字段同时提供原值、绝对差、环比、方向和展示文本，HTML 不再重复计算。
8. 日趋势按日期升序；月趋势按月份升序；热门意图按排名升序；知识库按源文件原始顺序。
9. HTML 可以进行数值格式化和空状态显示，但不能做求和、比例、环比、TopN、长尾等业务计算。
10. Schema 中使用以下扩展注解记录字段血缘：
    - `x-dataSource`：来源工作簿、Sheet 和字段。
    - `x-isCalculated`：是否需要处理层计算。
    - `x-formula`：计算公式或 `null`。
    - `x-nullable`：是否允许为空。

## 4. 字段说明表

### 4.1 基础信息

| 字段路径 | 类型 | 中文说明 | Excel来源 Sheet/字段 | 需计算 | 公式 | 可空 |
|---|---|---|---|---|---|---|
| `schemaVersion` | string | 数据结构版本 | 系统配置 | 否 | 固定为 `1.1.0` | 否 |
| `basicInfo.clientName` | string | 客户/医院名称 | AI读取数据表 / `极联云+AI` / `酒店名称`，也可由任务参数传入 | 否 | — | 否 |
| `basicInfo.reportPeriod.startDate` | date string | 报告开始日期 | AI读取数据表 / 本期按日数据日期 | 是 | 所有已校验按日数据中的最早日期 | 否 |
| `basicInfo.reportPeriod.endDate` | date string | 报告结束日期 | AI读取数据表 / 本期按日数据日期 | 是 | 所有已校验按日数据中的最晚日期 | 否 |
| `basicInfo.reportPeriod.displayText` | string | 模板展示周期 | 开始、结束日期 | 是 | `startDate(M.D) + '—' + endDate(M.D)` | 否 |
| `basicInfo.sourceFiles.mainDataWorkbook` | string/null | 通话与AI数据文件名 | 上传文件元数据 | 否 | — | 是 |
| `basicInfo.sourceFiles.hotIntentWorkbook` | string/null | 热门意图文件名 | 上传文件元数据 | 否 | — | 是 |
| `basicInfo.sourceFiles.knowledgeBaseWorkbook` | string/null | 知识库文件名 | 上传文件元数据 | 否 | — | 是 |

### 4.2 通话总览汇总

| 字段路径 | 类型 | 中文说明 | Excel来源 Sheet/字段 | 需计算 | 公式 | 可空 |
|---|---|---|---|---|---|---|
| `callOverview.summary.totalInboundCalls` | integer/null | 总呼入电话量 | AI读取数据表 / `数据汇总` / `当周总呼入电话量` | 是 | 总机外线呼入量 + 400呼入量 | 是 |
| `callOverview.summary.switchboardExternalInboundCalls` | integer/null | 总机外线呼入量 | `数据汇总` / `总机` | 是 | 周期内每日求和 | 是 |
| `callOverview.summary.inbound400Calls` | integer/null | 400呼入量 | `数据汇总` / `80010003tr` | 是 | 周期内每日求和 | 是 |
| `callOverview.summary.transferTo400ServiceCenterCalls` | integer/null | 转400服务中心量 | `数据汇总` / `80010005tr` | 是 | 周期内每日求和 | 是 |
| `callOverview.summary.transferToOfficeExtensionCalls` | integer/null | 转办公分机量 | `数据汇总` / `按2转办公分机` | 是 | 周期内每日求和 | 是 |
| `callOverview.summary.afterHoursTransferToLogisticsCalls` | integer/null | 非工作时间转后勤总机量 | `数据汇总` / `按0转总机` | 是 | 周期内每日求和 | 是 |
| `callOverview.summary.hangupAfterWelcomeCalls` | integer/null | 欢迎语后挂机量 | `数据汇总` / `欢迎语后挂机` | 是 | 周期内每日求和 | 是 |
| `callOverview.summary.serviceCenterInboundCalls` | integer/null | 400服务中心呼入量 | `总话量及接通率` / `总话量` | 是 | 周期内每日求和 | 是 |
| `callOverview.summary.serviceCenterAnsweredCalls` | integer/null | 400服务中心接通量 | `总话量及接通率` / `接通` | 是 | 周期内每日求和 | 是 |
| `callOverview.summary.overallInboundAnswerRate` | number/null | 400服务中心整体接通率 | `总话量及接通率` / `接通率` | 是 | 接通量 ÷ 呼入量 | 是 |
| `callOverview.summary.manualInboundCalls` | integer/null | 人工接入电话量 | `总话量及接通率` / `人工接通电话总量` | 是 | 周期内每日求和 | 是 |
| `callOverview.summary.manualAnsweredCalls` | integer/null | 人工接通电话量 | `总话量及接通率` / `人工接通电话量` | 是 | 周期内每日求和 | 是 |
| `callOverview.summary.manualAnswerRate` | number/null | 人工接通率 | `总话量及接通率` / `人工接通率` | 是 | 人工接通量 ÷ 人工接入量 | 是 |
| `callOverview.summary.outboundCalls` | integer/null | 呼出电话量 | `总话量及接通率` / 呼出区 `总话量` | 是 | 周期内每日求和 | 是 |
| `callOverview.summary.outboundAnsweredCalls` | integer/null | 呼出接通量 | `总话量及接通率` / 呼出区 `接通` | 是 | 周期内每日求和 | 是 |
| `callOverview.summary.outboundAnswerRate` | number/null | 呼出接通率 | `总话量及接通率` / 呼出区 `接通率` | 是 | 呼出接通量 ÷ 呼出量 | 是 |
| `callOverview.summary.averageCallDurationSeconds` | integer/null | 平均通话时长（秒） | `极联云+AI` / `平均通话时长` | 否 | — | 是 |

### 4.3 通话按日趋势

`callOverview.dailyTrend[]` 的每一项代表一个自然日。

| 字段路径 | 类型 | 中文说明 | Excel来源 Sheet/字段 | 需计算 | 公式 | 可空 |
|---|---|---|---|---|---|---|
| `callOverview.dailyTrend[].date` | date string | 日期 | `数据汇总`、`总话量及接通率` / 日期 | 否 | — | 否 |
| `callOverview.dailyTrend[].totalInboundCalls` | integer/null | 当日总呼入量 | `数据汇总` / `总机`、`80010003tr` | 是 | 两项相加 | 是 |
| `callOverview.dailyTrend[].switchboardExternalInboundCalls` | integer/null | 当日总机外线呼入量 | `数据汇总` / `总机` | 否 | — | 是 |
| `callOverview.dailyTrend[].inbound400Calls` | integer/null | 当日400呼入量 | `数据汇总` / `80010003tr` | 否 | — | 是 |
| `callOverview.dailyTrend[].serviceCenterInboundCalls` | integer/null | 当日服务中心呼入量 | `总话量及接通率` / 服务中心 `总话量` | 否 | — | 是 |
| `callOverview.dailyTrend[].serviceCenterAnsweredCalls` | integer/null | 当日服务中心接通量 | `总话量及接通率` / 服务中心 `接通` | 否 | — | 是 |
| `callOverview.dailyTrend[].overallInboundAnswerRate` | number/null | 当日服务中心接通率 | 上述两项 | 是 | 接通量 ÷ 呼入量 | 是 |
| `callOverview.dailyTrend[].manualInboundCalls` | integer/null | 当日人工接入量 | `总话量及接通率` / `人工接通电话总量` | 否 | — | 是 |
| `callOverview.dailyTrend[].manualAnsweredCalls` | integer/null | 当日人工接通量 | `总话量及接通率` / `人工接通电话量` | 否 | — | 是 |
| `callOverview.dailyTrend[].manualAnswerRate` | number/null | 当日人工接通率 | 上述两项 | 是 | 人工接通量 ÷ 人工接入量 | 是 |
| `callOverview.dailyTrend[].outboundCalls` | integer/null | 当日呼出量 | `总话量及接通率` / 呼出区 `总话量` | 否 | — | 是 |
| `callOverview.dailyTrend[].outboundAnsweredCalls` | integer/null | 当日呼出接通量 | `总话量及接通率` / 呼出区 `接通` | 否 | — | 是 |
| `callOverview.dailyTrend[].outboundAnswerRate` | number/null | 当日呼出接通率 | 上述两项 | 是 | 呼出接通量 ÷ 呼出量 | 是 |

### 4.4 通话环比通用项

`callOverview.weekOverWeek[]` 用 `metricKey` 表示被比较指标，避免以后增加指标时改变顶层结构。

| 字段路径 | 类型 | 中文说明 | Excel来源 Sheet/字段 | 需计算 | 公式 | 可空 |
|---|---|---|---|---|---|---|
| `callOverview.weekOverWeek[].metricKey` | string | 稳定英文指标键 | 系统字段映射 | 否 | — | 否 |
| `callOverview.weekOverWeek[].label` | string | 指标中文名 | 系统字段字典 | 否 | — | 否 |
| `callOverview.weekOverWeek[].unit` | enum | `count`/`rate`/`seconds` | 系统字段字典 | 否 | — | 否 |
| `callOverview.weekOverWeek[].currentValue` | number/null | 本期值 | 对应Sheet本期字段 | 否 | — | 是 |
| `callOverview.weekOverWeek[].previousValue` | number/null | 上期值 | 对应Sheet上期字段 | 否 | — | 是 |
| `callOverview.weekOverWeek[].absoluteChange` | number/null | 绝对差 | 本期值、上期值 | 是 | 本期 − 上期 | 是 |
| `callOverview.weekOverWeek[].changeRate` | number/null | 环比率 | 本期值、上期值 | 是 | `(本期 − 上期) ÷ 上期` | 是 |
| `callOverview.weekOverWeek[].direction` | enum | `up`/`down`/`same`/`notAvailable` | `changeRate` | 是 | 按正负或空值判断 | 否 |
| `callOverview.weekOverWeek[].displayText` | string/null | 模板直接展示的环比文本 | 环比率、方向 | 是 | 方向符号 + 百分比 | 是 |

对于比率类指标，`absoluteChange` 表示百分点差（仍以0—1小数保存），`changeRate` 表示相对环比。两者不能混用。

### 4.5 20秒接通率

| 字段路径 | 类型 | 中文说明 | Excel来源 Sheet/字段 | 需计算 | 公式 | 可空 |
|---|---|---|---|---|---|---|
| `answerWithin20Seconds.within20SecondsCalls` | integer/null | 本期20秒内接通量 | `总话量及接通率` / `20秒内` 总计 | 是 | 每日求和 | 是 |
| `answerWithin20Seconds.denominatorManualCalls` | integer/null | 计算分母：人工接入总量 | `总话量及接通率` / `人工接通总量` | 是 | 每日人工接入量求和 | 是 |
| `answerWithin20Seconds.currentRate` | number/null | 本期20秒接通率 | 上述两项 | 是 | 20秒内接通量 ÷ 人工接入总量 | 是 |
| `answerWithin20Seconds.previousRate` | number/null | 上期20秒接通率 | `总话量及接通率` / 上期20s接通率 | 否 | — | 是 |
| `answerWithin20Seconds.absoluteChange` | number/null | 与上期的百分点差 | 本期率、上期率 | 是 | 本期率 − 上期率 | 是 |
| `answerWithin20Seconds.changeRate` | number/null | 环比率 | 本期率、上期率 | 是 | `(本期率 − 上期率) ÷ 上期率` | 是 |
| `answerWithin20Seconds.direction` | enum | 环比方向 | `changeRate` | 是 | 按正负或空值判断 | 否 |
| `answerWithin20Seconds.displayText` | string/null | 环比展示文本 | 环比率、方向 | 是 | 方向符号 + 百分比 | 是 |
| `answerWithin20Seconds.dailyTrend[].date` | date string | 日期 | `总话量及接通率` / 日期 | 否 | — | 否 |
| `answerWithin20Seconds.dailyTrend[].within20SecondsCalls` | integer/null | 当日20秒内接通量 | `总话量及接通率` / `20秒内` | 否 | — | 是 |
| `answerWithin20Seconds.dailyTrend[].denominatorManualCalls` | integer/null | 当日人工接入量 | `总话量及接通率` / `人工接通总量` | 否 | — | 是 |
| `answerWithin20Seconds.dailyTrend[].rate` | number/null | 当日20秒接通率 | 上述两项 | 是 | 20秒内接通量 ÷ 人工接入量 | 是 |

> 关键口径：本期样例分母为人工接入量 `2703`，不是AI全自动解决会话量。

### 4.6 满意度

| 字段路径 | 类型 | 中文说明 | Excel来源 Sheet/字段 | 需计算 | 公式 | 可空 |
|---|---|---|---|---|---|---|
| `satisfaction.responseCount` | integer/null | 参评数 | `极联云+AI` / `参评数` | 否 | — | 是 |
| `satisfaction.positiveCount` | integer/null | 好评数 | `极联云+AI` / `好评数` | 否 | — | 是 |
| `satisfaction.positiveRate` | number/null | 本期好评率 | 上述两项 | 是 | 好评数 ÷ 参评数 | 是 |
| `satisfaction.previousResponseCount` | integer/null | 上期参评数 | 上一 confirmed 周期 `satisfaction.responseCount` | 否 | — | 是 |
| `satisfaction.previousPositiveCount` | integer/null | 上期好评数 | 上一 confirmed 周期 `satisfaction.positiveCount` | 否 | — | 是 |
| `satisfaction.previousPositiveRate` | number/null | 上期好评率 | 上述两项 | 是 | 上期好评数 ÷ 上期参评数 | 是 |

V1 不保存邀评数、邀评率或参评率；好评率仅由已确认的参评数与好评数计算。

### 4.7 AI全自动解决率

| 字段路径 | 类型 | 中文说明 | Excel来源 Sheet/字段 | 需计算 | 公式 | 可空 |
|---|---|---|---|---|---|---|
| `aiAutoResolution.aiSessions` | integer/null | AI接入会话量 | `AI全自动化率` / `AI接入会话总数` 本期汇总 | 否 | — | 是 |
| `aiAutoResolution.fullyResolvedSessions` | integer/null | 全自动解决会话量 | `AI全自动化率` / `全自动解决会话数` 本期汇总 | 否 | — | 是 |
| `aiAutoResolution.currentRate` | number/null | 本期全自动解决率 | 上述两项 | 是 | 全自动解决量 ÷ AI接入量 | 是 |
| `aiAutoResolution.previousRate` | number/null | 上期全自动解决率 | `AI全自动化率` / 上期全自动解决会话占比 | 否 | — | 是 |
| `aiAutoResolution.absoluteChange` | number/null | 与上期的百分点差 | 本期率、上期率 | 是 | 本期率 − 上期率 | 是 |
| `aiAutoResolution.changeRate` | number/null | 环比率 | 本期率、上期率 | 是 | `(本期率 − 上期率) ÷ 上期率` | 是 |
| `aiAutoResolution.direction` | enum | 环比方向 | `changeRate` | 是 | 按正负或空值判断 | 否 |
| `aiAutoResolution.displayText` | string/null | 环比展示文本 | 环比率、方向 | 是 | 方向符号 + 百分比 | 是 |
| `aiAutoResolution.dailyTrend[].date` | date string | 日期 | `AI全自动化率` / `时间` | 否 | — | 否 |
| `aiAutoResolution.dailyTrend[].aiSessions` | integer/null | 当日AI接入量 | `AI全自动化率` / `AI接入会话总数` | 否 | — | 是 |
| `aiAutoResolution.dailyTrend[].fullyResolvedSessions` | integer/null | 当日全自动解决量 | `AI全自动化率` / `全自动解决会话数` | 否 | — | 是 |
| `aiAutoResolution.dailyTrend[].rate` | number/null | 当日全自动解决率 | 上述两项 | 是 | 全自动解决量 ÷ AI接入量 | 是 |
| `aiAutoResolution.monthlyTrend[].month` | `YYYY-MM` | 月份 | `全自动解决率月度` / 月份 | 否 | Excel日期规范化为年月 | 否 |
| `aiAutoResolution.monthlyTrend[].rate` | number/null | 月度全自动解决率 | `全自动解决率月度` / 解决率 | 否 | — | 是 |

### 4.8 热门意图

| 字段路径 | 类型 | 中文说明 | Excel来源 Sheet/字段 | 需计算 | 公式 | 可空 |
|---|---|---|---|---|---|---|
| `hotIntents.totalValidIntentCount` | integer/null | 有效意图总数 | 热门意图 / `Top意图排行` / 第2行或明细行数 | 是 | 全部有效意图数量 | 是 |
| `hotIntents.totalHitCount` | integer/null | 总命中次数 | `Top意图排行` / 第2行或命中次数列 | 是 | 全部意图命中次数求和 | 是 |
| `hotIntents.top20[]` | array | 前20名列表 | `Top意图排行` / 排名1—20 | 是 | 排名升序取前20 | 否 |
| `hotIntents.top3[]` | array | 前3名展示列表 | `hotIntents.top20` | 是 | 排名升序取前3 | 否 |
| `hotIntents.top20[].rank`、`top3[].rank` | integer | 本周排名 | `Top意图排行` / `本周排名` | 否 | — | 否 |
| `hotIntents.top20[].intentName`、`top3[].intentName` | string | 意图名称 | `Top意图排行` / `意图名称` | 否 | — | 否 |
| `hotIntents.top20[].hitCount`、`top3[].hitCount` | integer | 命中次数 | `Top意图排行` / `命中次数` | 否 | — | 否 |
| `hotIntents.top20[].share`、`top3[].share` | number/null | 占总命中的比例 | `Top意图排行` / `占比` | 是 | 命中次数 ÷ 总命中次数 | 是 |
| `hotIntents.top20[].rankChange.type`、`top3[].rankChange.type` | enum | `up/down/same/new/notApplicable` | `Top意图排行` / `排名变化` | 是 | 解析箭头、破折号、新上榜或空值 | 否 |
| `hotIntents.top20[].rankChange.value`、`top3[].rankChange.value` | integer/null | 排名变化名次数 | `排名变化` | 是 | 提取非负整数 | 是 |
| `hotIntents.top20[].rankChange.displayText`、`top3[].rankChange.displayText` | string/null | 原展示文本 | `Top意图排行` / `排名变化` | 否 | — | 是 |
| `hotIntents.longTail.startRank` | integer | 长尾起始排名 | 系统规则 | 否 | 固定21 | 否 |
| `hotIntents.longTail.intentCount` | integer/null | 长尾意图数 | 排名21以后明细 | 是 | `max(有效意图数 − 20, 0)` | 是 |
| `hotIntents.longTail.hitCount` | integer/null | 长尾总命中 | 排名21以后 `命中次数` | 是 | 求和 | 是 |
| `hotIntents.longTail.share` | number/null | 长尾命中占比 | 长尾命中、总命中 | 是 | 长尾命中 ÷ 总命中 | 是 |
| `hotIntents.longTail.items[]` | array | 排名21及以后的全部有效意图 | `Top意图排行` / 排名21以后 | 是 | 按原排名顺序完整保留，不重新计算排名变化 | 否 |

### 4.9 AI知识库

| 字段路径 | 类型 | 中文说明 | Excel来源 Sheet/字段 | 需计算 | 公式 | 可空 |
|---|---|---|---|---|---|---|
| `knowledgeBase.totalEntries` | integer/null | 知识库有效总条数 | 知识库 / `Sheet1` / `意图名称` | 是 | `意图名称` 非空行数 | 是 |
| `knowledgeBase.newEntryCount` | integer/null | 本周期新增数量 | 可选状态字段 | 是 | `items` 中 `isNew=true` 数量 | 是 |
| `knowledgeBase.adjustedEntryCount` | integer/null | 本周期调整数量 | 可选状态字段 | 是 | `items` 中 `isAdjusted=true` 数量 | 是 |
| `knowledgeBase.items[]` | array | 知识库有效条目全集 | `Sheet1` 有效行 | 否 | 保持源文件顺序 | 否 |
| `knowledgeBase.items[].sequenceNumber` | integer/null | 原始序号 | `Sheet1` / `序号` | 否 | — | 是 |
| `knowledgeBase.items[].originalQuestion` | string/null | 原始问题/意图名称 | `Sheet1` / `意图名称` | 否 | 不改写 | 是 |
| `knowledgeBase.items[].originalAnswer` | string/null | 原始答案 | `Sheet1` / `回复答案` | 否 | 不改写；逐行读取原始单元格值，不向下填充合并区域 | 是 |
| `knowledgeBase.items[].status` | string/null | 原始状态 | 可选 `状态` 字段 | 否 | 缺失时为 `null` | 是 |
| `knowledgeBase.items[].remark` | string/null | 原始备注 | 可选 `备注` 字段 | 否 | 缺失时为 `null` | 是 |
| `knowledgeBase.items[].isNew` | boolean | 是否本期新增 | 状态、备注、变更标记或状态备注列 | 是 | 任一标记列包含“新增”时为 `true`，否则为 `false` | 否 |
| `knowledgeBase.items[].isAdjusted` | boolean | 是否本期调整 | 状态、备注、变更标记或状态备注列 | 是 | 任一标记列包含“调整”时为 `true`，否则为 `false` | 否 |

当前同仁医院知识库只有 `序号`、`意图名称`、`回复答案`，没有状态和备注。因此本次材料只能可靠得到总条数；新增数和调整数为0，明细中的 `status`、`remark` 为 `null`，两个布尔标记为 `false`。

### 4.10 本期新增问题

| 字段路径 | 类型 | 中文说明 | 数据来源 | 需计算 | 公式 | 可空 |
|---|---|---|---|---|---|---|
| `newQuestions[]` | string array | 每行一条本期新增问题原文 | 独立外部输入 | 否 | 去除空白行并保持输入顺序；不得从Excel或历史HTML推断 | 否，未提供时为空数组 |

`newQuestions` 是1.1.0新增字段。空数组不写入“暂无新增问题”占位文本，该文案由后续展示层处理。

## 5. `report-data.json` 示例说明

示例文件使用本次材料中的已确认值演示通话、20秒接通率、满意度、AI解决率、Top20和长尾结构，例如：

- 总呼入电话量：8407
- 20秒接通率：1607 ÷ 2703 = 59.45%
- AI全自动解决率：1567 ÷ 2076 = 75.48%
- 热门意图：104项、总命中886次、长尾84项/193次

为控制设计示例篇幅，示例文件的 `hotIntents.longTail.items` 使用空数组占位；正式解析结果必须写入排名21以后全部有效意图。示例文件的 `knowledgeBase` 仅放入前5条，并把 `totalEntries` 同步写为5。正式 `report-data` 必须写入知识库全部有效条目，并将 `totalEntries` 写为完整数量；本次来源文件按“意图名称非空”口径为482条。

## 6. HTML 模板需要绑定的数据字段清单

### 6.1 按展示区域绑定

| HTML展示区域 | 必须绑定的新字段 |
|---|---|
| 封面客户名称 | `basicInfo.clientName` |
| 封面/页眉报告周期 | `basicInfo.reportPeriod.displayText` |
| 总呼入指标卡 | `callOverview.summary.totalInboundCalls` |
| 总机外线/400构成 | `callOverview.summary.switchboardExternalInboundCalls`、`inbound400Calls` |
| 总呼入日趋势图 | `callOverview.dailyTrend[].date`、`switchboardExternalInboundCalls`、`inbound400Calls`、`totalInboundCalls` |
| 总机转接构成 | `transferTo400ServiceCenterCalls`、`transferToOfficeExtensionCalls`、`afterHoursTransferToLogisticsCalls`、`hangupAfterWelcomeCalls` |
| 400服务中心指标 | `serviceCenterInboundCalls`、`serviceCenterAnsweredCalls`、`overallInboundAnswerRate` |
| 400服务中心日趋势 | `dailyTrend[].date`、`serviceCenterInboundCalls`、`serviceCenterAnsweredCalls`、`overallInboundAnswerRate` |
| 人工接通指标 | `manualInboundCalls`、`manualAnsweredCalls`、`manualAnswerRate` |
| 人工接通日趋势 | `dailyTrend[].date`、`manualInboundCalls`、`manualAnsweredCalls`、`manualAnswerRate` |
| 20秒接通率指标 | `answerWithin20Seconds.within20SecondsCalls`、`denominatorManualCalls`、`currentRate`、`displayText` |
| 20秒接通率日趋势 | `answerWithin20Seconds.dailyTrend[]` |
| 平均通话时长 | `callOverview.summary.averageCallDurationSeconds` |
| 满意度 | `satisfaction.responseCount`、`positiveCount`、`positiveRate`、`previousResponseCount`、`previousPositiveCount`、`previousPositiveRate` |
| 呼出指标 | `outboundCalls`、`outboundAnsweredCalls`、`outboundAnswerRate` |
| 呼出日趋势 | `dailyTrend[].date`、`outboundCalls`、`outboundAnsweredCalls`、`outboundAnswerRate` |
| 通话环比标签 | `callOverview.weekOverWeek[]` 中对应 `metricKey` 的 `displayText`、`direction` |
| AI全自动解决指标 | `aiAutoResolution.aiSessions`、`fullyResolvedSessions`、`currentRate`、`displayText` |
| AI日趋势 | `aiAutoResolution.dailyTrend[]` |
| AI月度趋势 | `aiAutoResolution.monthlyTrend[]` |
| 热门意图总览 | `hotIntents.totalValidIntentCount`、`totalHitCount` |
| 热门意图前三 | `hotIntents.top3[]` |
| 热门意图Top20 | `hotIntents.top20[]` |
| 长尾统计与明细 | `hotIntents.longTail.intentCount`、`hitCount`、`share`、`items[]` |
| 知识库概览 | `knowledgeBase.totalEntries`、`newEntryCount`、`adjustedEntryCount` |
| 知识库明细表 | `knowledgeBase.items[].sequenceNumber`、`originalQuestion`、`originalAnswer`、`status`、`remark`、`isNew`、`isAdjusted` |
| 本期新增问题 | `newQuestions[]`；空数组时展示“暂无新增问题” |

### 6.2 当前历史 HTML 字段到新模型的迁移映射

这张表只说明未来模板改造时的绑定关系；本阶段没有修改该 HTML。

| 当前历史HTML字段 | 新字段 |
|---|---|
| `meta.customerName` | `basicInfo.clientName` |
| `meta.period` | `basicInfo.reportPeriod.displayText` |
| `overview.daily[].date` | `callOverview.dailyTrend[].date` |
| `overview.daily[].switchboard` | `callOverview.dailyTrend[].switchboardExternalInboundCalls` |
| `overview.daily[].service400` | `callOverview.dailyTrend[].inbound400Calls` |
| `overview.previousTotal` | `callOverview.weekOverWeek[]` 中 `metricKey=totalInboundCalls` 的 `previousValue` |
| `overview.switchboardBreakdown.toServiceCenter` | `callOverview.summary.transferTo400ServiceCenterCalls` |
| `overview.switchboardBreakdown.toExtension` | `callOverview.summary.transferToOfficeExtensionCalls` |
| `overview.switchboardBreakdown.toLogistics` | `callOverview.summary.afterHoursTransferToLogisticsCalls` |
| `overview.switchboardBreakdown.hangupAfterGreeting` | `callOverview.summary.hangupAfterWelcomeCalls` |
| `serviceInbound.daily[].total` | `callOverview.dailyTrend[].serviceCenterInboundCalls` |
| `serviceInbound.daily[].connected` | `callOverview.dailyTrend[].serviceCenterAnsweredCalls` |
| `serviceInbound.daily[].rate` | `callOverview.dailyTrend[].overallInboundAnswerRate` |
| `serviceInbound.previousTotal` | `weekOverWeek[]` 中 `metricKey=serviceCenterInboundCalls` 的 `previousValue` |
| `serviceInbound.previousRate` | `weekOverWeek[]` 中 `metricKey=overallInboundAnswerRate` 的 `previousValue` |
| `serviceManual.daily[].total` | `callOverview.dailyTrend[].manualInboundCalls` |
| `serviceManual.daily[].connected` | `callOverview.dailyTrend[].manualAnsweredCalls` |
| `serviceManual.daily[].answerRate` | `callOverview.dailyTrend[].manualAnswerRate` |
| `serviceManual.daily[].within20s` | `answerWithin20Seconds.dailyTrend[].within20SecondsCalls` |
| `serviceManual.daily[].rate20s` | `answerWithin20Seconds.dailyTrend[].rate` |
| `serviceManual.previousAnswerRate` | `weekOverWeek[]` 中 `metricKey=manualAnswerRate` 的 `previousValue` |
| `serviceManual.previous20sRate` | `answerWithin20Seconds.previousRate` |
| `serviceDuration.averageDuration.current` | `callOverview.summary.averageCallDurationSeconds` |
| `serviceDuration.satisfaction.currentReviews` | `satisfaction.responseCount` |
| `serviceDuration.satisfaction.currentPositive` | `satisfaction.positiveCount` |
| `serviceDuration.satisfaction.previousReviews` | `satisfaction.previousResponseCount` |
| `serviceDuration.satisfaction.previousPositive` | `satisfaction.previousPositiveCount` |
| `serviceOutbound.daily[].total` | `callOverview.dailyTrend[].outboundCalls` |
| `serviceOutbound.daily[].connected` | `callOverview.dailyTrend[].outboundAnsweredCalls` |
| `serviceOutbound.daily[].rate` | `callOverview.dailyTrend[].outboundAnswerRate` |
| `aiService.daily[].sessions` | `aiAutoResolution.dailyTrend[].aiSessions` |
| `aiService.daily[].resolved` | `aiAutoResolution.dailyTrend[].fullyResolvedSessions` |
| `aiService.daily[].resolutionRate` | `aiAutoResolution.dailyTrend[].rate` |
| `aiService.monthly[]` | `aiAutoResolution.monthlyTrend[]` |
| `intent.rows[]` 的前20名 | `hotIntents.top20[]` |
| `intent.rows[]` 的前3名 | `hotIntents.top3[]` |
| `intent.longTail[]` | `hotIntents.longTail.items[]`，并由同一对象提供汇总字段 |
| `knowledgeBase.rows[]` | `knowledgeBase.items[]` |

## 7. 模板绑定边界

模板允许：

- 把 `0.5945` 格式化成 `59.45%`。
- 把 `69` 秒显示成 `1分09秒`。
- 根据 `direction` 或 `rankChange.type` 选择颜色和图标。
- 对 `null` 显示“暂无数据”。
- 遍历数组生成图表和表格。

模板不允许：

- 汇总日数据得到周总量。
- 重新计算接通率、解决率、占比或环比。
- 从完整意图列表截取Top20/Top3。
- 汇总第21名以后的长尾。
- 根据知识库文本猜测新增或调整状态。
- 根据文件名、系统日期或文件修改时间推测报告周期；周期只能来自Excel内已校验的本期按日日期。

## 8. 当前实现边界

1. 知识库状态或备注包含“新增”时标记新增，包含“调整”时标记调整；两列均不存在或均不含对应文字时计数为0。
2. `同仁医院周报（08.17-08.23）.html` 仅作为最终版模板映射和历史结果比对参考，解析模块不接受HTML输入。
3. 本期新增问题只接受独立外部输入；未输入时 `newQuestions` 为 `[]`。
