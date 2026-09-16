REQUIREMENT_GROUPS = [
    {
        "id": "files",
        "title": "本期与上期Excel",
        "summary": "分别上传一份XLS或XLSX文件，程序只读取“问题”工作表。",
    },
    {
        "id": "fields",
        "title": "必要字段",
        "summary": "工作表需要包含“场景名称”“意图名称”“命中次数”。",
    },
    {
        "id": "period",
        "title": "报告周期",
        "summary": "选择开始和结束日期，仅用于最终Excel标题。",
    },
    {
        "id": "rules",
        "title": "处理与导出规则",
        "summary": "已按正式业务规范配置，网页与下载共用同一处理模块。",
    },
]


def get_requirements() -> dict[str, object]:
    return {
        "ready": True,
        "status": "ready",
        "groups": REQUIREMENT_GROUPS,
        "next_step": "上传两期Excel并填写报告周期后即可开始分析。",
    }
