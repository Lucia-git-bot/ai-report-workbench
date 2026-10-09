export const REPORT_TYPE_LABELS = Object.freeze({
  weekly: "周报",
  monthly: "月报",
});

export const WORKBENCH_MODULES = Object.freeze([
  {
    route: "data-cleaning",
    view: "data-cleaning",
    feature: "data_cleaning",
    title: "数据清洗",
    description: "整理并确认标准报告周期数据",
    icon: '<svg viewBox="0 0 24 24"><path d="M4 6h16M7 12h10m-7 6h4"/><path d="m17 15 2 2 3-4"/></svg>',
  },
  {
    route: "hot-intent",
    view: "hot-intent",
    feature: "hot_intent",
    title: "热门意图分析",
    description: "对比周期数据，识别热门意图及变化",
    icon: '<svg viewBox="0 0 24 24"><path d="M4 19V9m5 10V5m5 14v-7m5 7V8"/></svg>',
  },
  {
    route: "unknown-issue",
    view: "unknown-question",
    feature: "unknown_issue",
    title: "未知问题分析",
    description: "AI归并问题、知识库匹配并完成人工审核",
    icon: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M9.8 9a2.4 2.4 0 0 1 4.65.82c0 1.64-2.45 1.94-2.45 3.68M12 17h.01"/></svg>',
  },
  {
    route: "weekly-report",
    view: "weekly-report",
    feature: "report_generation",
    title: "周报生成",
    description: "自动读取已确认周期数据，一键生成报告",
    icon: '<svg viewBox="0 0 24 24"><path d="M6 3h9l4 4v14H6z"/><path d="M15 3v5h5M9 13h7m-7 4h5"/></svg>',
  },
]);

export const CUSTOMER_CONFIGS = Object.freeze([
  {
    id: "tongren-hospital",
    name: "同仁医院",
    reports: {
      weekly: {
        features: ["data_cleaning", "hot_intent", "unknown_issue", "report_generation"],
      },
    },
  },
  {
    id: "kongtong",
    name: "崆峒胜境",
    reports: {
      monthly: {
        features: ["data_cleaning", "hot_intent", "unknown_issue", "report_generation"],
      },
    },
  },
  {
    id: "lingshan",
    name: "灵山",
    reports: { monthly: { features: ["hot_intent"] } },
  },
  {
    id: "nianhuawan",
    name: "拈花湾",
    reports: { monthly: { features: ["hot_intent"] } },
  },
  {
    id: "nishan",
    name: "尼山",
    reports: { monthly: { features: ["hot_intent"] } },
  },
  {
    id: "haichang",
    name: "海昌集团",
    reports: { monthly: { features: ["hot_intent"] } },
  },
  {
    id: "changsha-ice-world",
    name: "长沙冰雪世界",
    reports: { monthly: { features: ["hot_intent"] } },
  },
  {
    id: "ocean-kingdom",
    name: "海洋王国",
    reports: { monthly: { features: ["hot_intent"] } },
  },
]);

export const CUSTOMER_ID_ALIASES = Object.freeze({
  tongren: "tongren-hospital",
  "tongren-hospital": "tongren-hospital",
  "kongtong-scenic-area": "kongtong",
  kongtong: "kongtong",
  "haichang-group": "haichang",
  haichang: "haichang",
  lingshan: "lingshan",
  nianhuawan: "nianhuawan",
  nishan: "nishan",
  "changsha-ice-world": "changsha-ice-world",
  "ocean-kingdom": "ocean-kingdom",
});

export function canonicalCustomerId(customerId) {
  return CUSTOMER_ID_ALIASES[customerId] || customerId;
}

export function customerById(customerId) {
  const canonicalId = canonicalCustomerId(customerId);
  return CUSTOMER_CONFIGS.find((customer) => customer.id === canonicalId) || null;
}

export function supportedReportTypes(customer) {
  return customer ? Object.keys(customer.reports) : [];
}

export function featuresFor(customer, reportType) {
  return customer?.reports?.[reportType]?.features || [];
}
