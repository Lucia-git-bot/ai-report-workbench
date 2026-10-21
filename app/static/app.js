import {
  CUSTOMER_CONFIGS,
  REPORT_TYPE_LABELS,
  WORKBENCH_MODULES,
  canonicalCustomerId,
  customerById,
  featuresFor,
  supportedReportTypes,
} from "./customer-config.js";

const viewMeta = {
  home: {
    title: "首页",
  },
  ...Object.fromEntries(WORKBENCH_MODULES.map((module) => [module.route, {
    title: module.title,
    view: module.view,
  }])),
};

const viewFeatures = Object.freeze(Object.fromEntries(
  WORKBENCH_MODULES.map((module) => [module.route, [module.feature]]),
));
const legacyViewRoutes = Object.freeze({
  "unknown-question": "unknown-issue",
});

const workspaceState = {
  customerId: CUSTOMER_CONFIGS[0].id,
  reportType: null,
  features: new Set(),
};

const CHECK_ICON = '<svg viewBox="0 0 24 24"><path d="m6 12 4 4 8-8"/></svg>';
const UNKNOWN_ANALYSIS_TIMEOUT_MS = 30 * 60 * 1000;
const REPORT_REQUIRED_FILES = [
  ["callDetail", "本期通话详单"],
  ["serviceAi", "本期极联云+AI数据"],
  ["aiStatistics", "本期AI统计详情"],
  ["previousAiRead", "上期AI读取数据表"],
  ["hotIntent", "本期热门意图"],
  ["knowledgeBase", "AI知识库全集"],
];
const CLEAN_REQUIRED_FILES = [
  ["callDetail", "本期通话详单"],
  ["serviceAi", "本期极联云+AI数据"],
  ["aiStatistics", "本期AI统计详情"],
];
const KONGTONG_CLEAN_REQUIRED_FILES = [
  ["inbound", "呼入统计报表"],
  ["outbound", "呼出统计报表"],
  ["ai", "AI智能客服数据"],
  ["im", "IM会话源数据"],
];
const state = {
  contextKey: null,
  current: null,
  previous: null,
  cycles: [],
  selectedCycle: null,
  periodKey: "",
  cyclesLoaded: false,
  hotIntentStatus: "missing",
  confirmedAt: null,
  analysisId: null,
  downloadUrl: null,
  downloadName: null,
  isAnalyzing: false,
  officialPayload: null,
  previewPayload: null,
  isPreviewMode: false,
  reuseAcknowledged: false,
};

const unknownState = {
  unknown: null,
  knowledge: null,
  cycles: [],
  selectedCycle: null,
  cyclesLoaded: false,
  status: "missing",
  confirmedAt: null,
  candidates: [],
  candidateReviews: null,
  manualReview: [],
  extraReviewItems: [],
  customSequence: 0,
  analysisId: null,
  downloadUrl: null,
  downloadName: null,
  isAnalyzing: false,
  isEditingConfirmed: false,
};

const kongtongUnknownState = {
  periodKey: "",
  status: null,
  stageAStatus: "missing",
  finalStatus: "missing",
  stageA: null,
  final: null,
  unknown: null,
  knowledge: null,
  isAnalyzing: false,
  isConfirming: false,
  isImporting: false,
  finalFile: null,
  contextKey: null,
};

const reportState = {
  cycles: [],
  selectedCycle: null,
  cyclesLoaded: false,
  callDetail: null,
  serviceAi: null,
  aiStatistics: null,
  previousAiRead: null,
  hotIntent: null,
  knowledgeBase: null,
  reportId: null,
  openUrl: null,
  downloadUrl: null,
  downloadName: null,
  aiReadDownloadUrl: null,
  aiReadDownloadName: null,
  isGenerating: false,
};

const monthlyReportState = {
  periodKey: "",
  requestSequence: 0,
  modules: {
    dataCleaning: { status: "missing", updatedAt: null, detail: "" },
    hotIntent: { status: "missing", updatedAt: null, detail: "" },
    unknownIssue: { status: "missing", updatedAt: null, detail: "" },
  },
  template: null,
  generation: null,
  isGenerating: false,
  isUploadingMaster: false,
  masterFile: null,
  unknownFinalFile: null,
};

const WORKSPACE_STORAGE_KEY = "ai-report-workbench:workspace-selection";
const MONTHLY_PERIOD_STORAGE_KEY = "ai-report-workbench:monthly-period";

function readStorage(key, fallback = null) {
  try {
    const raw = window.localStorage.getItem(key);
    return raw ? JSON.parse(raw) : fallback;
  } catch (_) {
    return fallback;
  }
}

function writeStorage(key, value) {
  try {
    window.localStorage.setItem(key, JSON.stringify(value));
  } catch (_) {
    // Storage may be unavailable (private mode); selection simply is not restored.
  }
}

function rememberWorkspaceSelection() {
  writeStorage(WORKSPACE_STORAGE_KEY, {
    customerId: workspaceState.customerId,
    reportType: workspaceState.reportType,
  });
}

function rememberedMonthlyPeriod(customerId) {
  const stored = readStorage(MONTHLY_PERIOD_STORAGE_KEY, {}) || {};
  const value = stored[customerId];
  return typeof value === "string" && /^\d{4}-\d{2}$/.test(value) ? value : "";
}

function rememberMonthlyPeriod(customerId, periodKey) {
  if (!customerId || !periodKey) return;
  const stored = readStorage(MONTHLY_PERIOD_STORAGE_KEY, {}) || {};
  stored[customerId] = periodKey;
  writeStorage(MONTHLY_PERIOD_STORAGE_KEY, stored);
}

const cleaningState = {
  callDetail: null,
  serviceAi: null,
  aiStatistics: null,
  client: null,
  startDate: null,
  endDate: null,
  status: "empty",
  historyFile: null,
  historyRequired: false,
  isInitializingHistory: false,
  isCleaning: false,
  isConfirming: false,
  lastPayload: null,
};

const kongtongCleaningState = {
  periodKey: "",
  inbound: null,
  outbound: null,
  ai: null,
  im: null,
  status: "empty",
  confirmedAt: null,
  lastPayload: null,
  officialPayload: null,
  previewPayload: null,
  isPreviewMode: false,
  isCleaning: false,
  isConfirming: false,
};

const modal = document.querySelector("#requirements-modal");
const toast = document.querySelector("#toast");
const sidebar = document.querySelector("#sidebar");
const homeCustomerSelect = document.querySelector("#home-customer-select");
const homeReportTypeSelect = document.querySelector("#home-report-type-select");
const hotIntentCycleSelect = document.querySelector("#hot-intent-cycle-select");
const hotIntentPeriodKey = document.querySelector("#hot-intent-period-key");
const hotIntentMonthAssert = document.querySelector("#hot-intent-month-assert");
const hotIntentMonthAssertBlock = document.querySelector("#hot-intent-month-assert-block");
const hotIntentReuseWarning = document.querySelector("#hot-intent-reuse-warning");
const hotIntentReuseWarningText = document.querySelector("#hot-intent-reuse-warning-text");
const hotIntentReuseContinue = document.querySelector("#hot-intent-reuse-continue");
const hotIntentConfirmButton = document.querySelector("#hot-intent-confirm-button");
const hotIntentRetestButton = document.querySelector("#hot-intent-retest-button");
const hotIntentExitPreviewButton = document.querySelector("#hot-intent-exit-preview-button");
const analyzeButton = document.querySelector("#analyze-button");
const downloadButton = document.querySelector("#download-button");
const analysisError = document.querySelector("#analysis-error");
const resultPlaceholder = document.querySelector("#result-placeholder");
const analysisResults = document.querySelector("#analysis-results");
const unknownAnalyzeButton = document.querySelector("#unknown-analyze-button");
const unknownDownloadButton = document.querySelector("#unknown-download-button");
const unknownCycleSelect = document.querySelector("#unknown-cycle-select");
const unknownConfirmButton = document.querySelector("#unknown-confirm-button");
const unknownEditButton = document.querySelector("#unknown-edit-button");
const unknownAddCustomButton = document.querySelector("#unknown-add-custom-button");
const unknownAnalysisError = document.querySelector("#unknown-analysis-error");
const unknownResultPlaceholder = document.querySelector("#unknown-result-placeholder");
const unknownAnalysisResults = document.querySelector("#unknown-analysis-results");
const reportCycleSelect = document.querySelector("#report-cycle-select");
const reportCycleGenerateButton = document.querySelector("#report-cycle-generate-button");
const reportKnowledgeSnapshot = document.querySelector("#report-knowledge-snapshot");
const reportKnowledgeSnapshotFile = document.querySelector("#report-knowledge-snapshot-file");
const reportKnowledgeSnapshotButton = document.querySelector("#report-knowledge-snapshot-button");
const reportGenerateButton = document.querySelector("#report-generate-button");
const reportOpenButton = document.querySelector("#report-open-button");
const reportDownloadButton = document.querySelector("#report-download-button");
const reportAiReadDownloadButton = document.querySelector("#report-ai-read-download-button");
const reportGenerationError = document.querySelector("#report-generation-error");
const reportResultPlaceholder = document.querySelector("#report-result-placeholder");
const reportGenerationResults = document.querySelector("#report-generation-results");
const reportNewQuestions = document.querySelector("#report-new-questions");
const reportAiReadAction = document.querySelector("#report-ai-read-action");
const monthlyReportPeriodKey = document.querySelector("#monthly-report-period-key");
const monthlyReportGenerateButton = document.querySelector("#monthly-report-generate-button");
const cleanStartButton = document.querySelector("#clean-start-button");
const cleanConfirmButton = document.querySelector("#clean-confirm-button");
const cleanMonthlyAiMonth = document.querySelector("#clean-monthly-ai-month");
const cleanMonthlyAiRate = document.querySelector("#clean-monthly-ai-rate");
const cleanMonthlyAiError = document.querySelector("#clean-monthly-ai-error");
const kongtongCleanPeriodKey = document.querySelector("#kongtong-clean-period-key");
const kongtongCleanConfirmButton = document.querySelector("#kongtong-clean-confirm-button");
const kongtongCleanRetestButton = document.querySelector("#kongtong-clean-retest-button");
const kongtongCleanExitPreviewButton = document.querySelector("#kongtong-clean-exit-preview-button");
const kongtongUnknownPeriodKey = document.querySelector("#kongtong-unknown-period-key");
const kongtongUnknownPeriodDisplay = document.querySelector("#kongtong-unknown-period-display");
const kongtongUnknownAnalyzeButton = document.querySelector("#kongtong-unknown-analyze-button");
const kongtongUnknownError = document.querySelector("#kongtong-unknown-error");
const kongtongUnknownStageAConfirm = document.querySelector("#kongtong-unknown-stage-a-confirm");
const kongtongUnknownStageBRun = document.querySelector("#kongtong-unknown-stage-b-run");
const kongtongUnknownFinalConfirm = document.querySelector("#kongtong-unknown-final-confirm");
const kongtongUnknownStageADownload = document.querySelector("#kongtong-unknown-stage-a-download");
const kongtongUnknownFinalDownload = document.querySelector("#kongtong-unknown-final-download");
const kongtongUnknownFinalFile = document.querySelector("#kongtong-unknown-final-file");
const kongtongUnknownFinalFileName = document.querySelector("#kongtong-unknown-final-file-name");
const kongtongUnknownFinalImportButton = document.querySelector("#kongtong-unknown-final-import-button");
const kongtongUnknownFinalTemplateDownload = document.querySelector("#kongtong-unknown-final-template-download");
const kongtongUnknownImportNote = document.querySelector("#kongtong-unknown-import-note");
const kongtongCleanExportButton = document.querySelector("#kongtong-clean-export-button");
const monthlyReportPreviewButton = document.querySelector("#monthly-report-preview-button");
const monthlyReportDownloadButton = document.querySelector("#monthly-report-download-button");
const monthlyReportMasterFile = document.querySelector("#monthly-report-master-file");
const monthlyReportMasterName = document.querySelector("#monthly-report-master-name");
const monthlyReportMasterUpload = document.querySelector("#monthly-report-master-upload");
const historyDataFile = document.querySelector("#history-data-file");
const historyInitializeButton = document.querySelector("#history-initialize-button");
const historyInitializationError = document.querySelector("#history-initialization-error");
let toastTimer;
let modalOpener = null;

function navigate(viewName) {
  const normalizedView = legacyViewRoutes[viewName] || viewName;
  const requestedView = viewMeta[normalizedView] ? normalizedView : "home";
  const safeView = isViewAvailable(requestedView) ? requestedView : "home";
  const meta = viewMeta[safeView];
  const renderedView = meta.view || safeView;
  const isHome = safeView === "home";
  const isDataCleaning = renderedView === "data-cleaning";
  const isHotIntent = renderedView === "hot-intent";
  const isUnknownQuestion = renderedView === "unknown-question";
  const isWeeklyReport = renderedView === "weekly-report";

  document.querySelectorAll(".nav-item").forEach((item) => {
    item.classList.toggle("active", item.dataset.view === safeView);
  });
  document.querySelector("#view-home").classList.toggle("active", isHome);
  document.querySelector("#view-data-cleaning").classList.toggle("active", isDataCleaning);
  document.querySelector("#view-hot-intent").classList.toggle("active", isHotIntent);
  document.querySelector("#view-unknown-question").classList.toggle("active", isUnknownQuestion);
  document.querySelector("#view-weekly-report").classList.toggle("active", isWeeklyReport);
  document.querySelector("#breadcrumb-current").textContent = isWeeklyReport && isKongtongMonthlyReportMode()
    ? "月报生成" : meta.title;
  document.querySelector("#help-button").hidden = !isHotIntent;
  if (isHotIntent) {
    configureHotIntentMode();
    if (!isMultiClientMonthlyMode()) loadHotIntentCycles();
    else if (isMonthlyCycleMode() && state.periodKey) loadSelectedMonthlyHotIntentResult();
  }
  if (isDataCleaning) configureDataCleaningMode();
  if (isUnknownQuestion) {
    configureUnknownIssueMode();
    if (!isKongtongMonthlyUnknownIssueMode()) loadUnknownCycles();
  }
  if (isWeeklyReport) {
    configureReportGenerationMode();
    if (isKongtongMonthlyReportMode()) {
      ensureMonthlyReportPeriod();
    } else loadReportCycles();
  }

  if (window.location.hash !== `#${safeView}`) {
    history.replaceState(null, "", `#${safeView}`);
  }
  sidebar.classList.remove("open");
  document.querySelector("#mobile-menu").setAttribute("aria-expanded", "false");
}

function isViewAvailable(viewName) {
  const normalizedView = legacyViewRoutes[viewName] || viewName;
  if (normalizedView === "home") return true;
  const requiredFeatures = viewFeatures[normalizedView] || [];
  return requiredFeatures.some((feature) => workspaceState.features.has(feature));
}

function renderModuleEntrypoints() {
  const navigation = document.querySelector("#module-navigation");
  const homeGrid = document.querySelector("#home-feature-grid");
  navigation.replaceChildren();
  homeGrid.replaceChildren();

  WORKBENCH_MODULES.forEach((module) => {
    const navButton = document.createElement("button");
    navButton.className = "nav-item";
    navButton.type = "button";
    navButton.dataset.view = module.route;
    navButton.dataset.feature = module.feature;
    navButton.hidden = true;
    navButton.innerHTML = `<span class="nav-icon">${module.icon}</span><span>${module.title}</span><span class="nav-indicator"></span>`;
    navigation.appendChild(navButton);

    const homeButton = document.createElement("button");
    homeButton.className = "home-feature-card";
    homeButton.type = "button";
    homeButton.dataset.homeView = module.route;
    homeButton.dataset.feature = module.feature;
    homeButton.hidden = true;
    homeButton.innerHTML = `<span class="home-feature-icon">${module.icon}</span><span><b>${module.title}</b><small>${module.description}</small></span><svg class="home-feature-arrow" viewBox="0 0 24 24"><path d="m9 18 6-6-6-6"/></svg>`;
    homeGrid.appendChild(homeButton);
  });
}

function isMultiClientMonthlyMode() {
  return workspaceState.reportType === "monthly"
    && workspaceState.features.has("hot_intent");
}

function isMonthlyCycleMode() {
  return workspaceState.customerId === "kongtong"
    && workspaceState.reportType === "monthly";
}

function isKongtongMonthlyCleaningMode() {
  return workspaceState.customerId === "kongtong"
    && workspaceState.reportType === "monthly";
}

function isKongtongMonthlyReportMode() {
  return workspaceState.customerId === "kongtong"
    && workspaceState.reportType === "monthly";
}

function configureReportGenerationMode() {
  const monthly = isKongtongMonthlyReportMode();
  document.querySelectorAll("[data-report-weekly-only]").forEach((element) => {
    element.hidden = monthly;
  });
  document.querySelectorAll("[data-report-monthly-only]").forEach((element) => {
    element.hidden = !monthly;
  });
  document.querySelector("#weekly-report-title").textContent = monthly ? "月报生成" : "周报生成";
  document.querySelectorAll('[data-feature="report_generation"]').forEach((element) => {
    const title = element.matches(".nav-item") ? element.querySelector("span:nth-child(2)") : element.querySelector("b");
    if (title) title.textContent = monthly ? "月报生成" : "周报生成";
  });
}

function configureHotIntentMode() {
  const monthly = isMultiClientMonthlyMode();
  const contextKey = `${workspaceState.customerId}:${workspaceState.reportType}`;
  if (state.contextKey !== contextKey) {
    state.contextKey = contextKey;
    state.current = null;
    state.previous = null;
    state.periodKey = "";
    resetMonthAssertion();
    hotIntentPeriodKey.value = "";
    document.querySelectorAll("#view-hot-intent .dropzone").forEach((zone) => {
      zone.classList.remove("has-file");
      zone.querySelector("input").value = "";
      zone.querySelector(".drop-empty").hidden = false;
      zone.querySelector(".file-selected").hidden = true;
    });
  }
  document.querySelector("#hot-intent-period-fields").dataset.mode = monthly ? "monthly" : "weekly";
  document.querySelector("#hot-intent-cycle-copy").hidden = monthly;
  document.querySelector("#hot-intent-cycle-field").hidden = monthly;
  document.querySelector("#hot-intent-cycle-summary").hidden = monthly;
  document.querySelector("#hot-intent-month-field").hidden = !monthly;
  document.querySelector("#hot-intent-confirm-step").hidden = monthly && !isMonthlyCycleMode();
  document.querySelector("#hot-intent-confirm-connector").hidden = monthly && !isMonthlyCycleMode();
  document.querySelector("#hot-intent-review-bar").hidden = monthly && !isMonthlyCycleMode();
  document.querySelector("#hot-intent-current-label").textContent = monthly ? "本月热门意图" : "本期数据";
  document.querySelector("#hot-intent-current-copy").textContent = monthly ? "用于统计当前月份" : "用于统计当前周期";
  document.querySelector("#hot-intent-previous-label").textContent = monthly ? "上月热门意图" : "上期数据";
  document.querySelector("#hot-intent-previous-copy").textContent = monthly ? "用于生成月度对比" : "用于生成周期对比";
  document.querySelector("#hot-intent-period-requirement-label").textContent = monthly ? "报告月份" : "本期报告周期";
  document.querySelector("#view-hot-intent .workflow-step:first-child small").textContent = monthly ? "选择本月与上月文件" : "选择两个统计周期";
  document.querySelector("#view-hot-intent .rule-callout p").textContent = monthly
    ? "当前客户直接调用已验证的多客户意图引擎与客户配置，Excel保持原导出格式。"
    : "网页分析和Excel下载均直接调用已验证的同一套Python处理模块。";
  if (monthly) {
    state.selectedCycle = null;
    state.hotIntentStatus = "missing";
  }
  state.officialPayload = null;
  state.previewPayload = null;
  state.isPreviewMode = false;
  resetResults();
  hideError();
  syncMonthAssertionVisibility();
  updateReadiness();
  updateHotIntentMonthlyAccess();
}

function populateReportTypes(customer, preferredType = null) {
  const reportTypes = supportedReportTypes(customer);
  homeReportTypeSelect.replaceChildren();
  reportTypes.forEach((reportType) => {
    homeReportTypeSelect.appendChild(new Option(REPORT_TYPE_LABELS[reportType], reportType));
  });
  workspaceState.reportType = reportTypes.includes(preferredType) ? preferredType : reportTypes[0] || null;
  homeReportTypeSelect.value = workspaceState.reportType || "";
  homeReportTypeSelect.disabled = reportTypes.length <= 1;
}

function applyWorkspaceConfiguration({ keepCurrentView = true } = {}) {
  const customer = customerById(workspaceState.customerId) || CUSTOMER_CONFIGS[0];
  const renderedView = viewMeta[legacyViewRoutes[window.location.hash.slice(1) || "home"]
    || (window.location.hash.slice(1) || "home")]?.view;
  const reportTypes = supportedReportTypes(customer);
  if (!reportTypes.includes(workspaceState.reportType)) populateReportTypes(customer);
  workspaceState.features = new Set(featuresFor(customer, workspaceState.reportType));

  document.querySelectorAll("[data-feature]").forEach((element) => {
    element.hidden = !workspaceState.features.has(element.dataset.feature);
  });
  configureReportGenerationMode();
  document.querySelector("#home-context-summary").textContent = `${customer.name} · ${REPORT_TYPE_LABELS[workspaceState.reportType] || ""}`;
  rememberWorkspaceSelection();
  // A customer/report-type switch must never leave another context's monthly
  // state on screen.
  const contextKey = `${workspaceState.customerId}:${workspaceState.reportType}`;
  if (monthlyReportState.contextKey !== contextKey) {
    monthlyReportState.contextKey = contextKey;
    resetMonthlyReportState();
  }
  if ((window.location.hash.slice(1) || "home") === "hot-intent") configureHotIntentMode();
  if ((window.location.hash.slice(1) || "home") === "data-cleaning") configureDataCleaningMode();
  if (renderedView === "unknown-question") {
    configureUnknownIssueMode();
    if (!isKongtongMonthlyUnknownIssueMode()) loadUnknownCycles();
  }
  if ((window.location.hash.slice(1) || "home") === "weekly-report") configureReportGenerationMode();

  const currentView = window.location.hash.slice(1) || "home";
  if (keepCurrentView && !isViewAvailable(currentView)) navigate("home");
}

function initializeWorkspaceConfiguration() {
  CUSTOMER_CONFIGS.forEach((customer) => {
    homeCustomerSelect.appendChild(new Option(customer.name, customer.id));
  });
  // Restore the last customer/report type so a refresh never silently falls back
  // to the first configured customer.
  const stored = readStorage(WORKSPACE_STORAGE_KEY, null);
  if (stored && customerById(stored.customerId)) {
    workspaceState.customerId = canonicalCustomerId(stored.customerId);
  }
  homeCustomerSelect.value = workspaceState.customerId;
  populateReportTypes(customerById(workspaceState.customerId), stored?.reportType || null);
  applyWorkspaceConfiguration({ keepCurrentView: false });
}

function formatSize(bytes) {
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function formatNumber(value) {
  return Number(value).toLocaleString("zh-CN", { maximumFractionDigits: 2 });
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (character) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[character]);
}

function showToast(message) {
  window.clearTimeout(toastTimer);
  toast.textContent = message;
  toast.classList.add("show");
  toastTimer = window.setTimeout(() => toast.classList.remove("show"), 3200);
}

function showError(message) {
  analysisError.textContent = message;
  analysisError.hidden = false;
  showToast(message);
}

function hideError() {
  analysisError.hidden = true;
  analysisError.textContent = "";
}

function isValidExcel(file) {
  return /\.xlsx?$/i.test(file.name);
}

function setWorkflow(stage) {
  document.querySelectorAll("#view-hot-intent .workflow-step").forEach((step, index) => {
    const stepNumber = index + 1;
    step.classList.toggle("done", stepNumber < stage);
    step.classList.toggle("current", stepNumber === stage);
  });
}

function cycleKey(cycle) {
  return `${cycle.client}\u0000${cycle.start_date}\u0000${cycle.end_date}`;
}

function cycleOptionLabel(cycle) {
  const suffix = cycle.hot_intent_status === "confirmed" ? "热门意图已确认"
    : cycle.hot_intent_status === "draft" ? "热门意图待确认" : "热门意图尚未分析";
  return `${cycle.client}｜${cycle.display_text}｜基础数据已确认｜${suffix}`;
}

function renderCycleSelection() {
  const cycle = state.selectedCycle;
  const summary = document.querySelector("#hot-intent-cycle-summary");
  if (!cycle) {
    summary.dataset.status = "empty";
    summary.querySelector("span").textContent = "没有可用报告周期";
    summary.querySelector("strong").textContent = "请先完成并确认数据清洗";
    summary.querySelector("small").textContent = "";
    summary.querySelector("em").textContent = "热门意图：尚未分析";
    return;
  }
  summary.dataset.status = "confirmed";
  summary.querySelector("span").textContent = `客户：${cycle.client}`;
  summary.querySelector("strong").textContent = "基础数据：✓ 已确认";
  summary.querySelector("small").textContent = cycle.display_text;
  summary.querySelector("em").textContent = cycle.hot_intent_status === "confirmed"
    ? "热门意图：已确认" : cycle.hot_intent_status === "draft" ? "热门意图：待确认" : "热门意图：尚未分析";
}

function renderHotIntentReview(binding) {
  const status = binding?.status || "missing";
  state.hotIntentStatus = status;
  state.confirmedAt = binding?.confirmed_at || null;
  const bar = document.querySelector("#hot-intent-review-bar");
  bar.dataset.status = status;
  document.querySelector("#hot-intent-review-status").textContent = status === "confirmed"
    ? "热门意图结果已确认"
    : status === "draft" ? "热门意图结果待确认" : "尚未分析";
  const cycle = state.selectedCycle;
  const customer = customerById(workspaceState.customerId);
  document.querySelector("#hot-intent-review-cycle").textContent = cycle
    ? `${cycle.client}｜${cycle.display_text}`
    : isMonthlyCycleMode() && state.periodKey
      ? `${customer?.name || workspaceState.customerId}｜${state.periodKey}`
      : "请选择报告周期";
  document.querySelector("#hot-intent-confirmed-at").textContent = state.confirmedAt
    ? `确认时间：${state.confirmedAt}` : "确认时间：待确认";
  hotIntentConfirmButton.disabled = status !== "draft" || state.isAnalyzing;
  hotIntentConfirmButton.querySelector("span").textContent = status === "confirmed"
    ? "已确认" : "确认热门意图结果";
  if (cycle) {
    cycle.hot_intent_status = status;
    const option = Array.from(hotIntentCycleSelect.options).find((item) => item.value === cycleKey(cycle));
    if (option) option.textContent = cycleOptionLabel(cycle);
    renderCycleSelection();
  }
  if (status === "confirmed") setWorkflow(4);
  updateHotIntentMonthlyAccess();
}

function updateHotIntentMonthlyAccess() {
  const confirmedReadonly = hotIntentUploadBlocked();
  document.querySelector("#hot-intent-confirmed-readonly").hidden = !confirmedReadonly;
  document.querySelector("#hot-intent-preview-notice").hidden
    = !(isMonthlyCycleMode() && state.isPreviewMode);
  document.querySelectorAll("#view-hot-intent .dropzone input, #view-hot-intent .remove-file")
    .forEach((element) => { element.disabled = confirmedReadonly || state.isAnalyzing; });
  document.querySelector("#hot-intent-period-key").disabled = state.isAnalyzing;
}

function hotIntentUploadBlocked() {
  return isMonthlyCycleMode()
    && state.hotIntentStatus === "confirmed"
    && !state.isPreviewMode;
}

function enterHotIntentPreviewMode() {
  state.isPreviewMode = true;
  state.previewPayload = null;
  resetResults();
  resetMonthAssertion();
  syncMonthAssertionVisibility();
  hideError();
  updateHotIntentMonthlyAccess();
  updateReadiness();
  showToast("已进入重新测试模式；测试结果不会覆盖正式热门意图结果。");
}

function exitHotIntentPreviewMode() {
  state.isPreviewMode = false;
  state.previewPayload = null;
  const official = state.officialPayload;
  if (official) {
    renderResults(official);
    renderHotIntentReview(official.cycle_binding);
    downloadButton.disabled = true;
    document.querySelector("#download-description").textContent =
      "已恢复该月份正式结果；如需Excel，请重新运行分析后导出。";
  } else {
    resetResults();
  }
  resetMonthAssertion();
  syncMonthAssertionVisibility();
  hideError();
  updateHotIntentMonthlyAccess();
  updateReadiness();
  showToast("已返回正式数据。");
}
async function loadSelectedMonthlyHotIntentResult() {
  if (!isMonthlyCycleMode() || !state.periodKey) return;
  try {
    const response = await fetch(
      `/api/v1/hot-intent/monthly-cycle/${encodeURIComponent(workspaceState.customerId)}/${state.periodKey}`,
    );
    if (!response.ok) throw new Error(await responseMessage(response));
    const payload = await response.json();
    if (payload.status === "missing") {
      state.officialPayload = null;
      renderHotIntentReview(payload.cycle_binding);
      return;
    }
    state.analysisId = null;
    state.downloadUrl = null;
    state.downloadName = null;
    renderResults(payload);
    renderHotIntentReview(payload.cycle_binding);
    state.officialPayload = payload.status === "confirmed" ? payload : null;
    downloadButton.disabled = true;
    document.querySelector("#download-description").textContent = "已恢复该月份保存的结果；如需Excel，请重新运行分析后导出。";
    if (payload.status !== "confirmed") setWorkflow(3);
  } catch (error) {
    showError(/fetch/i.test(error.message) ? "无法读取月报周期状态，请确认服务正在运行。" : error.message);
  }
}

async function loadSelectedHotIntentResult() {
  const cycle = state.selectedCycle;
  if (!cycle) return;
  try {
    const response = await fetch(
      `/api/v1/hot-intent/cycle/${encodeURIComponent(cycle.client)}/${cycle.start_date}/${cycle.end_date}`,
    );
    if (!response.ok) throw new Error(await responseMessage(response));
    const payload = await response.json();
    if (payload.status === "missing") {
      renderHotIntentReview(payload.cycle_binding);
      return;
    }
    state.analysisId = null;
    state.downloadUrl = null;
    state.downloadName = null;
    renderResults(payload);
    renderHotIntentReview(payload.cycle_binding);
    downloadButton.disabled = true;
    document.querySelector("#download-description").textContent = "已保存结果可直接审核确认；如需Excel，请重新运行本期分析后导出。";
    if (payload.status !== "confirmed") setWorkflow(3);
  } catch (error) {
    showError(/fetch/i.test(error.message) ? "无法读取报告周期状态，请确认服务正在运行。" : error.message);
  }
}

async function selectHotIntentCycle(value) {
  const selected = state.cycles.find((cycle) => cycleKey(cycle) === value) || null;
  state.selectedCycle = selected;
  resetResults();
  renderCycleSelection();
  renderHotIntentReview(selected ? {
    status: selected.hot_intent_status,
    confirmed_at: null,
  } : null);
  hideError();
  updateReadiness();
  if (selected) await loadSelectedHotIntentResult();
}

async function loadHotIntentCycles() {
  const previousSelection = state.selectedCycle ? cycleKey(state.selectedCycle) : "";
  hotIntentCycleSelect.disabled = true;
  hotIntentCycleSelect.innerHTML = '<option value="">正在读取可用周期…</option>';
  try {
    const response = await fetch("/api/v1/hot-intent/report-cycles");
    if (!response.ok) throw new Error(await responseMessage(response));
    const payload = await response.json();
    state.cycles = payload.cycles || [];
    state.cyclesLoaded = true;
    hotIntentCycleSelect.replaceChildren();
    if (!state.cycles.length) {
      hotIntentCycleSelect.appendChild(new Option("暂无基础数据已确认的周期", ""));
      await selectHotIntentCycle("");
      return;
    }
    state.cycles.forEach((cycle) => hotIntentCycleSelect.appendChild(
      new Option(cycleOptionLabel(cycle), cycleKey(cycle)),
    ));
    const selection = state.cycles.some((cycle) => cycleKey(cycle) === previousSelection)
      ? previousSelection
      : cycleKey(state.cycles[0]);
    hotIntentCycleSelect.value = selection;
    await selectHotIntentCycle(hotIntentCycleSelect.value);
  } catch (error) {
    state.cyclesLoaded = false;
    hotIntentCycleSelect.innerHTML = '<option value="">周期读取失败</option>';
    showError(/fetch/i.test(error.message) ? "无法读取报告周期，请确认服务正在运行。" : error.message);
  } finally {
    hotIntentCycleSelect.disabled = false;
    updateReadiness();
  }
}

function resetResults() {
  state.analysisId = null;
  state.downloadUrl = null;
  state.downloadName = null;
  downloadButton.disabled = true;
  analysisResults.hidden = true;
  resultPlaceholder.hidden = false;
  resultPlaceholder.classList.remove("analyzing");
  document.querySelector("#empty-title").textContent = "结果区等待数据";
  document.querySelector("#empty-copy").textContent = isMultiClientMonthlyMode()
    ? "选择报告月份、上传本月与上月Excel并运行分析后，结果将在此呈现。"
    : "选择已确认报告周期、上传两期Excel并运行分析后，结果将在此呈现。";
  document.querySelector("#result-description").textContent = `运行分析后，这里将展示核心指标和${isMultiClientMonthlyMode() ? "本月" : "本周"}Top20`;
  document.querySelector("#download-description").textContent = isMultiClientMonthlyMode()
    ? "Excel保持原多客户工作台的工作表、字段、样式和命名规则。"
    : "Excel仅用于留档和人工复核；不下载也可确认并保存结果。";
  setWorkflow(1);
}

function setFile(kind, file) {
  if (!file || state.isAnalyzing) return;
  if (hotIntentUploadBlocked()) {
    const input = document.querySelector(`[data-dropzone="${kind}"] input`);
    if (input) input.value = "";
    showError("该月份正式结果已确认；如需验证新文件，请先点击“重新测试”。");
    return;
  }
  if (!isValidExcel(file)) {
    showError("仅支持 XLS / XLSX Excel 文件。");
    return;
  }
  if (file.size > 50 * 1024 * 1024) {
    showError("单个Excel文件不能超过50 MB。");
    return;
  }

  resetResults();
  state[kind] = file;
  const zone = document.querySelector(`[data-dropzone="${kind}"]`);
  zone.classList.add("has-file");
  zone.querySelector(".drop-empty").hidden = true;
  zone.querySelector(".file-selected").hidden = false;
  zone.querySelector(".file-name").textContent = file.name;
  zone.querySelector(".file-size").textContent = `${formatSize(file.size)} · 已选择，待分析`;
  syncDateError();
  resetMonthAssertion();
  updateReadiness();
}

function clearFile(kind) {
  if (state.isAnalyzing) return;
  resetResults();
  state[kind] = null;
  const zone = document.querySelector(`[data-dropzone="${kind}"]`);
  zone.classList.remove("has-file");
  zone.querySelector("input").value = "";
  zone.querySelector(".drop-empty").hidden = false;
  zone.querySelector(".file-selected").hidden = true;
  syncDateError();
  resetMonthAssertion();
  updateReadiness();
}

function setRequirement(name, complete, pendingText, completeText) {
  const item = document.querySelector(`[data-requirement="${name}"]`);
  item.classList.toggle("done", complete);
  item.querySelector("i").innerHTML = complete ? CHECK_ICON : "";
  item.querySelector("em").textContent = complete ? completeText : pendingText;
}

function getReadiness() {
  const periodReady = isMultiClientMonthlyMode() ? Boolean(state.periodKey) : Boolean(state.selectedCycle);
  return {
    periodReady,
    dateOrderValid: true,
    allReady: Boolean(state.current && state.previous && periodReady),
  };
}

// 月份人工确认（仅崆峒胜境月报的正式分析；重新测试不受此约束）
function monthAssertionRequired() {
  return isMonthlyCycleMode() && !state.isPreviewMode;
}

function monthAssertionSatisfied() {
  return Boolean(hotIntentMonthAssert && hotIntentMonthAssert.checked);
}

function resetMonthAssertion() {
  if (hotIntentMonthAssert) hotIntentMonthAssert.checked = false;
  // 月份/客户/文件变化时，跨月重复风险的二次确认同样立即失效
  resetReuseAcknowledgement();
}

function syncMonthAssertionVisibility() {
  if (!hotIntentMonthAssertBlock) return;
  hotIntentMonthAssertBlock.hidden = !isMonthlyCycleMode();
}

// 跨月份重复文件风险（第三道防错）：命中后必须由操作人二次确认
function resetReuseAcknowledgement() {
  state.reuseAcknowledged = false;
  if (hotIntentReuseWarning) hotIntentReuseWarning.hidden = true;
}

async function monthReuseRisk(response) {
  try {
    const payload = await response.clone().json();
    const detail = payload?.detail;
    if (detail && detail.code === "HISTORICAL_MONTH_REUSE_SUSPECTED") return detail;
  } catch (_) {
    // 非 JSON 响应按普通错误处理
  }
  return null;
}

function showMonthReuseWarning(detail) {
  const months = (detail?.matched_months || []).map((value) => {
    const match = /^(\d{4})-(\d{2})$/.exec(String(value));
    return match ? `${match[1]}年${Number(match[2])}月` : String(value);
  });
  if (hotIntentReuseWarningText) {
    hotIntentReuseWarningText.textContent = months.length
      ? `当前本月文件与${months.join("、")}已确认的本月文件完全相同，请核实是否重复使用了历史月份数据。`
      : (detail?.message || "当前本月文件与历史已确认月份的本月文件完全相同，请核实。");
  }
  if (hotIntentReuseWarning) hotIntentReuseWarning.hidden = false;
}

function syncDateError() {
  if (isMultiClientMonthlyMode() && !state.periodKey) showError("请选择报告月份。");
  else if (!isMultiClientMonthlyMode() && !state.selectedCycle) showError("请选择基础数据已经确认的报告周期。");
  else hideError();
}

function updateReadiness() {
  const readiness = getReadiness();
  const assertionMissing = monthAssertionRequired() && !monthAssertionSatisfied();
  const inputCount = Number(Boolean(state.current)) + Number(Boolean(state.previous)) + Number(readiness.periodReady);
  const readinessCount = 1 + Number(Boolean(state.current)) + Number(Boolean(state.previous)) + Number(readiness.periodReady);
  const percent = readinessCount * 25;

  document.querySelector("#file-readiness").innerHTML = `<span>${inputCount} / 3</span> 项输入已完成`;
  document.querySelector("#score-value").textContent = String(percent);
  document.querySelector("#score-ring").style.background = `conic-gradient(var(--blue) 0 ${percent}%, #e2e8f0 ${percent}% 100%)`;
  document.querySelector("#readiness-title").textContent = readiness.allReady ? "可以开始分析" : "处理规则已就绪";
  document.querySelector("#readiness-copy").textContent = assertionMissing
    ? "请勾选下方“我已核对”确认数据月份后再开始分析"
    : readiness.allReady
      ? (isMultiClientMonthlyMode() ? "文件和报告月份均已准备" : "文件和报告周期均已准备")
      : (isMultiClientMonthlyMode() ? "请选择报告月份并补充两份文件" : "请选择已确认周期并补充两份文件");
  setRequirement("current", Boolean(state.current), "待上传", "已选择");
  setRequirement("previous", Boolean(state.previous), "待上传", "已选择");
  setRequirement("period", readiness.periodReady, "待选择", isMultiClientMonthlyMode() ? "已选择" : "基础数据已确认");
  setRequirement("rules", true, "待配置", "已配置");

  analyzeButton.disabled = !readiness.allReady || state.isAnalyzing || assertionMissing;
  const label = analyzeButton.querySelector("span");
  if (state.isAnalyzing) label.textContent = "正在分析…";
  else if (isMonthlyCycleMode() && state.isPreviewMode && readiness.allReady) label.textContent = "运行测试分析";
  else if (assertionMissing) label.textContent = "请先确认数据月份";
  else if (state.analysisId) label.textContent = "重新分析";
  else if (readiness.allReady) label.textContent = "开始分析";
  else label.textContent = "请完成全部输入";
}

function setAnalyzing(isAnalyzing) {
  state.isAnalyzing = isAnalyzing;
  analyzeButton.setAttribute("aria-busy", String(isAnalyzing));
  analyzeButton.classList.toggle("loading", isAnalyzing);
  document.querySelectorAll("#view-hot-intent .dropzone input, #view-hot-intent .remove-file, #hot-intent-cycle-select, #hot-intent-period-key").forEach((element) => {
    element.disabled = isAnalyzing;
  });
  hotIntentConfirmButton.disabled = isAnalyzing || state.hotIntentStatus !== "draft";
  updateReadiness();
}

function showAnalyzingState() {
  analysisResults.hidden = true;
  resultPlaceholder.hidden = false;
  resultPlaceholder.classList.add("analyzing");
  document.querySelector("#empty-title").textContent = "正在分析";
  document.querySelector("#empty-copy").textContent = "正在清洗、汇总并生成Excel，请稍候…";
  document.querySelector("#result-description").textContent = "正在调用已验证的数据处理模块";
}

function rankChangeClass(value) {
  if (value?.startsWith("↑")) return "rank-up";
  if (value?.startsWith("↓")) return "rank-down";
  if (value === "新上榜") return "rank-new";
  return "rank-same";
}

function rankChangeMagnitude(value) {
  const match = String(value || "").match(/^[↑↓](\d+)$/);
  return match ? Number(match[1]) : 0;
}

function createSummaryListItem(text, className = "") {
  const item = document.createElement("li");
  item.textContent = text;
  if (className) item.classList.add(className);
  return item;
}

function renderSummary(payload) {
  const rows = payload.top_twenty;
  const { total_hit_count: totalHitCount, intent_count: intentCount } = payload.summary;
  document.querySelector("#summary-overview").textContent = `本周期共识别${formatNumber(intentCount)}个有效意图，总命中次数${formatNumber(totalHitCount)}次。`;

  const topThreeList = document.querySelector("#summary-top-three");
  topThreeList.replaceChildren();
  rows.slice(0, 3).forEach((item) => {
    topThreeList.appendChild(createSummaryListItem(`${item.intent_name}（${formatNumber(item.hit_count)}次，占比${item.share_display}）`));
  });
  if (!topThreeList.children.length) {
    topThreeList.appendChild(createSummaryListItem("本周期暂无有效意图。", "summary-empty"));
  }

  const movements = [];
  const rising = rows.filter((item) => item.rank_change?.startsWith("↑"));
  const falling = rows.filter((item) => item.rank_change?.startsWith("↓"));
  const newcomers = rows.filter((item) => item.rank_change === "新上榜");

  if (rising.length) {
    const largestRise = Math.max(...rising.map((item) => rankChangeMagnitude(item.rank_change)));
    const leaders = rising.filter((item) => rankChangeMagnitude(item.rank_change) === largestRise);
    movements.push({ text: `上升最多：${leaders.map((item) => `${item.intent_name}（${item.rank_change}）`).join("、")}`, className: "movement-up" });
  }
  if (falling.length) {
    const largestFall = Math.max(...falling.map((item) => rankChangeMagnitude(item.rank_change)));
    const leaders = falling.filter((item) => rankChangeMagnitude(item.rank_change) === largestFall);
    movements.push({ text: `下降幅度最大：${leaders.map((item) => `${item.intent_name}（${item.rank_change}）`).join("、")}`, className: "movement-down" });
  }
  if (newcomers.length) {
    movements.push({ text: `新上榜：${newcomers.map((item) => item.intent_name).join("、")}`, className: "movement-new" });
  }

  const movementSection = document.querySelector("#summary-movements");
  const movementList = document.querySelector("#summary-movement-list");
  movementList.replaceChildren(...movements.map((item) => createSummaryListItem(item.text, item.className)));
  movementSection.hidden = movements.length === 0;
  movementSection.parentElement.classList.toggle("without-movements", movements.length === 0);
}

function renderResults(payload) {
  const topIntent = payload.summary.top_intent;
  const displayedCount = payload.top_twenty.length;
  const totalCount = payload.summary.intent_count;
  document.querySelector("#metric-total").textContent = formatNumber(payload.summary.total_hit_count);
  document.querySelector("#metric-count").textContent = formatNumber(payload.summary.intent_count);
  document.querySelector("#metric-top-name").textContent = topIntent?.intent_name || "暂无有效意图";
  document.querySelector("#metric-top-hits").textContent = topIntent ? `${formatNumber(topIntent.hit_count)} 次命中` : "";
  document.querySelector("#result-period").textContent = payload.report_period;
  document.querySelector("#ranking-title").textContent = `${isMultiClientMonthlyMode() ? "本月" : "本周"}热门意图 Top${displayedCount}`;
  document.querySelector("#ranking-description").textContent = displayedCount
    ? `页面展示本周期排名前${displayedCount}的重点意图，完整结果共${formatNumber(totalCount)}条，支持下载Excel查看全部明细。`
    : "本周期暂无有效意图，支持下载Excel查看完整结果。";
  document.querySelector("#download-description").textContent = `Excel包含本周期全部${formatNumber(totalCount)}条有效意图，仅用于导出、留档和人工复核。`;
  renderSummary(payload);

  const tableBody = document.querySelector("#result-table-body");
  tableBody.replaceChildren();
  payload.top_twenty.forEach((item) => {
    const row = document.createElement("tr");
    row.classList.toggle("top-ranked", Number(item.rank) === 1);
    const values = [item.rank, item.intent_name, formatNumber(item.hit_count), item.share_display, item.rank_change || ""];
    values.forEach((value, index) => {
      const cell = document.createElement("td");
      if (index === 0) {
        const rankBadge = document.createElement("span");
        rankBadge.className = "rank-badge";
        rankBadge.textContent = value;
        cell.appendChild(rankBadge);
      } else {
        cell.textContent = value;
      }
      if (index === 1) cell.classList.add("intent-name");
      if (index === 4) cell.classList.add(rankChangeClass(item.rank_change));
      row.appendChild(cell);
    });
    tableBody.appendChild(row);
  });

  resultPlaceholder.hidden = true;
  resultPlaceholder.classList.remove("analyzing");
  analysisResults.hidden = false;
  document.querySelector("#result-description").textContent = `分析完成 · 已展示${isMultiClientMonthlyMode() ? "本月" : "本周"}前${displayedCount}名`;
  downloadButton.disabled = !state.downloadUrl;
}

async function responseMessage(response) {
  try {
    const payload = await response.json();
    if (typeof payload.detail === "string") return payload.detail;
    if (payload.detail?.message) return payload.detail.message;
    if (payload.message) return payload.message;
  } catch (_) {
    // Non-JSON server responses are converted to a stable business message below.
  }
  return "分析未完成，请检查文件和日期后重试。";
}

async function unknownResponseMessage(response) {
  try {
    const payload = await response.json();
    if (payload.detail?.code === "AI_PROVIDER_NOT_CONFIGURED") {
      return "AI分析服务未配置，请完成配置后运行。";
    }
    if (typeof payload.detail === "string") return payload.detail;
    if (payload.detail?.message) return payload.detail.message;
    if (payload.message) return payload.message;
  } catch (_) {
    // Non-JSON server responses are converted to a stable business message below.
  }
  return "分析未完成，请检查文件和AI配置后重试。";
}

async function runAnalysis() {
  const readiness = getReadiness();
  if (!readiness.allReady || state.isAnalyzing) {
    showError(isMultiClientMonthlyMode()
      ? "请先选择报告月份并上传本月、上月两份Excel。"
      : "请先选择基础数据已确认的报告周期并上传两份Excel。");
    return;
  }
  if (isMonthlyCycleMode() && state.hotIntentStatus === "confirmed" && !state.isPreviewMode) {
    showError("该月份正式结果已确认；如需验证新文件，请先点击“重新测试”。");
    return;
  }
  if (monthAssertionRequired() && !monthAssertionSatisfied()) {
    showError("请先勾选“我已核对”确认数据月份后再开始分析。");
    return;
  }

  hideError();
  downloadButton.disabled = true;
  setAnalyzing(true);
  setWorkflow(2);
  showAnalyzingState();

  const formData = new FormData();
  formData.append("current_file", state.current);
  formData.append("previous_file", state.previous);
  formData.append("customer_id", workspaceState.customerId);
  formData.append("report_type", workspaceState.reportType);
  if (isMultiClientMonthlyMode()) {
    formData.append("period_key", state.periodKey);
  } else {
    formData.append("start_date", state.selectedCycle.start_date);
    formData.append("end_date", state.selectedCycle.end_date);
    formData.append("client", state.selectedCycle.client);
  }
  if (monthAssertionRequired()) {
    // 仅崆峒胜境月报的正式分析需要操作人的月份声明；服务端会再次强校验。
    formData.append("month_asserted", "true");
    formData.append("asserted_period_key", state.periodKey);
    // 跨月重复文件风险的二次确认（服务端同样强校验，未确认不会生成草稿）
    formData.append("reused_file_acknowledged", state.reuseAcknowledged ? "true" : "false");
  }

  const controller = new AbortController();
  const timeoutId = window.setTimeout(() => controller.abort(), 120000);
  try {
    const endpoint = isMonthlyCycleMode() && state.isPreviewMode
      ? "/api/v1/hot-intent/preview"
      : "/api/v1/hot-intent/analyze";
    const response = await fetch(endpoint, {
      method: "POST",
      body: formData,
      signal: controller.signal,
    });
    if (!response.ok) {
      const risk = await monthReuseRisk(response);
      if (risk) {
        // 跨月重复：提示风险并等待操作人二次确认，不生成草稿
        showMonthReuseWarning(risk);
        return;
      }
      throw new Error(await responseMessage(response));
    }

    const payload = await response.json();
    state.analysisId = payload.analysis_id;
    state.downloadUrl = payload.download_url;
    state.downloadName = payload.file_name;
    renderResults(payload);
    if (state.isPreviewMode) {
      state.previewPayload = payload;
      document.querySelector("#download-description").textContent =
        "测试结果可导出Excel留档；正式结果未被修改。";
    } else {
      if (!isMultiClientMonthlyMode() || payload.cycle_binding) renderHotIntentReview(payload.cycle_binding);
      if (payload.status === "confirmed") state.officialPayload = payload;
    }
    setWorkflow(3);
    showToast(state.isPreviewMode
      ? "测试分析完成；正式热门意图结果未修改。"
      : isMultiClientMonthlyMode()
      ? (payload.cycle_binding
        ? "月报热门意图分析完成并保存为待确认，可下载原格式Excel。"
        : "月报热门意图分析完成，可下载原格式Excel。")
      : "分析完成并保存为待确认，请核对结果。Excel可按需导出留档。");
  } catch (error) {
    const message = error.name === "AbortError"
      ? "分析等待时间过长，请检查文件大小后重试。"
      : (/fetch/i.test(error.message) ? "无法连接本地分析服务，请确认服务正在运行。" : error.message);
    state.analysisId = null;
    state.downloadUrl = null;
    state.downloadName = null;
    resultPlaceholder.classList.remove("analyzing");
    document.querySelector("#empty-title").textContent = "分析未完成";
    document.querySelector("#empty-copy").textContent = message;
    document.querySelector("#result-description").textContent = "请根据提示检查输入后重试";
    setWorkflow(1);
    showError(message);
  } finally {
    window.clearTimeout(timeoutId);
    setAnalyzing(false);
  }
}

async function confirmHotIntentResult() {
  if ((!state.selectedCycle && !isMonthlyCycleMode()) || state.hotIntentStatus !== "draft" || state.isAnalyzing) return;
  hotIntentConfirmButton.disabled = true;
  hotIntentConfirmButton.querySelector("span").textContent = "正在确认…";
  hideError();
  try {
    const cycle = state.selectedCycle;
    const requestBody = isMonthlyCycleMode()
      ? {
        customer_id: workspaceState.customerId,
        report_type: workspaceState.reportType,
        period_key: state.periodKey,
      }
      : {
        client: cycle.client,
        start_date: cycle.start_date,
        end_date: cycle.end_date,
      };
    const response = await fetch("/api/v1/hot-intent/confirm", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(requestBody),
    });
    if (!response.ok) throw new Error(await responseMessage(response));
    const payload = await response.json();
    renderHotIntentReview(payload.cycle_binding);
    if (state.selectedCycle) state.selectedCycle.hot_intent_status = "confirmed";
    showToast("热门意图结果已确认，可供后续报告流程读取。");
  } catch (error) {
    showError(/fetch/i.test(error.message) ? "无法连接本地确认服务，请确认服务正在运行。" : error.message);
    renderHotIntentReview({ status: "draft", confirmed_at: null });
  }
}

function openRequirements(opener) {
  modalOpener = opener || document.activeElement;
  modal.hidden = false;
  document.body.style.overflow = "hidden";
  modal.querySelector(".modal-close").focus();
}

function closeRequirements() {
  modal.hidden = true;
  document.body.style.overflow = "";
  if (modalOpener instanceof HTMLElement) modalOpener.focus();
  modalOpener = null;
}

async function downloadResult() {
  if (!state.downloadUrl || downloadButton.disabled) return;
  const label = downloadButton.querySelector("span");
  downloadButton.disabled = true;
  label.textContent = "正在下载…";
  try {
    const response = await fetch(state.downloadUrl);
    if (!response.ok) throw new Error(await responseMessage(response));
    const blob = await response.blob();
    const objectUrl = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = objectUrl;
    link.download = state.downloadName || "同仁医院本期热门意图--新.xlsx";
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(objectUrl);
    showToast("Excel下载已开始。");
  } catch (error) {
    const message = /fetch/i.test(error.message) ? "无法连接本地下载服务，请确认服务正在运行。" : error.message;
    showError(message);
  } finally {
    downloadButton.disabled = !state.downloadUrl;
    label.textContent = "下载 Excel";
  }
}

function showUnknownError(message) {
  unknownAnalysisError.textContent = message;
  unknownAnalysisError.hidden = false;
  showToast(message);
}

function hideUnknownError() {
  unknownAnalysisError.hidden = true;
  unknownAnalysisError.textContent = "";
}

function renderUnknownCycleSelection() {
  const cycle = unknownState.selectedCycle;
  const summary = document.querySelector("#unknown-cycle-summary");
  if (!cycle) {
    summary.dataset.status = "empty";
    summary.querySelector("span").textContent = "没有可用报告周期";
    summary.querySelector("strong").textContent = "请先完成并确认数据清洗";
    summary.querySelector("small").textContent = "";
    summary.querySelector("em").textContent = "热门意图：—｜未知问题：尚未分析";
    return;
  }
  summary.dataset.status = "confirmed";
  summary.querySelector("span").textContent = `客户：${cycle.client}`;
  summary.querySelector("strong").textContent = "数据清洗：✓ 已确认";
  summary.querySelector("small").textContent = cycle.display_text;
  summary.querySelector("em").textContent = `热门意图：${moduleStatusLabel(cycle.hot_intent_status)}｜未知问题：${moduleStatusLabel(cycle.unknown_issue_status)}`;
}

function moduleStatusLabel(status) {
  return status === "confirmed" ? "已确认" : status === "draft" ? "待确认" : "尚未完成";
}

function unknownCycleLabel(cycle) {
  const status = cycle.unknown_issue_status === "confirmed" ? "未知问题已确认"
    : cycle.unknown_issue_status === "draft" ? "未知问题待审核" : "未知问题尚未分析";
  return `${cycle.client}｜${cycle.display_text}｜基础数据已确认｜${status}`;
}

function updateUnknownReviewReadiness() {
  const selects = Array.from(document.querySelectorAll("[data-unknown-review-decision]"));
  const reviewed = selects.filter((select) => select.value === "keep" || select.value === "reject").length;
  const extras = Array.from(document.querySelectorAll('.unknown-review-item[data-source-type]:not([data-source-type="ai_candidate"])'));
  const completedExtras = extras.filter((item) => item.querySelector("[data-unknown-final-question]").value.trim()).length;
  document.querySelector("#unknown-review-count").textContent = `${reviewed + completedExtras} / ${selects.length + extras.length} 已审核`;
  unknownConfirmButton.disabled = unknownState.status !== "draft" || reviewed !== selects.length
    || completedExtras !== extras.length || unknownState.isAnalyzing;
  unknownAddCustomButton.disabled = unknownState.status !== "draft" || unknownState.isAnalyzing;
  unknownEditButton.hidden = unknownState.status !== "confirmed";
  unknownEditButton.disabled = unknownState.status !== "confirmed" || unknownState.isAnalyzing;
}

function unknownReviewSourceLabel(sourceType) {
  if (sourceType === "manual_confirm") return "部分匹配 / 人工加入";
  if (sourceType === "manual_add") return "人工自定义";
  return "系统新增FAQ候选";
}

function retainedUnknownQuestionTexts() {
  return Array.from(document.querySelectorAll(".unknown-review-item")).flatMap((item) => {
    const decision = item.querySelector("[data-unknown-review-decision]");
    if (decision && decision.value !== "keep") return [];
    const text = item.querySelector("[data-unknown-final-question]").value.trim();
    return text ? [text] : [];
  });
}

function syncManualReviewAddButtons() {
  const added = new Set(unknownState.extraReviewItems
    .filter((item) => item.sourceType === "manual_confirm")
    .map((item) => item.sourceId));
  document.querySelectorAll("[data-add-manual-question]").forEach((button) => {
    const isAdded = added.has(button.dataset.addManualQuestion);
    button.disabled = isAdded || unknownState.status !== "draft";
    button.textContent = isAdded ? "已加入" : "加入本期新增问题";
  });
}

function appendUnknownExtraReviewItem(review, confirmed) {
  document.querySelector("#unknown-review-list .unknown-review-empty")?.remove();
  const item = document.createElement("article");
  item.className = "unknown-review-item unknown-review-extra";
  item.dataset.issueId = review.issueId || review.sourceId;
  item.dataset.sourceType = review.sourceType;
  item.dataset.sourceId = review.sourceId;
  item.innerHTML = `<div class="unknown-review-evidence"><b>${escapeHtml(unknownReviewSourceLabel(review.sourceType))}</b><span>${escapeHtml(review.sourceStandardQuestion || "人工补充")}</span><p>可修改最终问题文本；不需要时可从确认区删除。</p></div><label class="unknown-final-question"><span>最终问题文本</span><input data-unknown-final-question type="text" maxlength="500" value="${escapeHtml(review.questionText || "")}" /></label><button class="unknown-review-remove" type="button">删除</button>`;
  const input = item.querySelector("[data-unknown-final-question]");
  const remove = item.querySelector(".unknown-review-remove");
  input.disabled = confirmed;
  remove.hidden = confirmed;
  input.addEventListener("input", updateUnknownReviewReadiness);
  remove.addEventListener("click", () => {
    unknownState.extraReviewItems = unknownState.extraReviewItems.filter(
      (entry) => !(entry.sourceType === review.sourceType && entry.sourceId === review.sourceId),
    );
    item.remove();
    const list = document.querySelector("#unknown-review-list");
    if (!list.querySelector(".unknown-review-item")) {
      const empty = document.createElement("p");
      empty.className = "unknown-review-empty";
      empty.textContent = "本期暂无候选新增问题，可直接确认。也可逐条自定义补充。";
      list.appendChild(empty);
    }
    syncManualReviewAddButtons();
    updateUnknownReviewReadiness();
  });
  document.querySelector("#unknown-review-list").appendChild(item);
  return item;
}

function addManualReviewQuestion(manualItem) {
  if (unknownState.status !== "draft") return;
  if (unknownState.extraReviewItems.some(
    (item) => item.sourceType === "manual_confirm" && item.sourceId === manualItem.issue_id,
  )) {
    showUnknownError("该问题已加入本期新增问题。");
    return;
  }
  const question = String(manualItem.standard_question || "").trim();
  if (retainedUnknownQuestionTexts().some((text) => text === question)) {
    showUnknownError("该问题已加入本期新增问题。");
    return;
  }
  hideUnknownError();
  const review = {
    issueId: manualItem.issue_id,
    sourceType: "manual_confirm",
    sourceId: manualItem.issue_id,
    questionText: question,
    retained: true,
    sourceStandardQuestion: question,
  };
  unknownState.extraReviewItems.push(review);
  const element = appendUnknownExtraReviewItem(review, false);
  syncManualReviewAddButtons();
  updateUnknownReviewReadiness();
  element.querySelector("[data-unknown-final-question]").focus();
  showToast("已加入本期新增问题确认区。");
}

function addCustomUnknownQuestion() {
  if (unknownState.status !== "draft" || unknownState.isAnalyzing) return;
  unknownState.customSequence += 1;
  const sourceId = `manual-add-${Date.now()}-${unknownState.customSequence}`;
  const review = {
    issueId: sourceId,
    sourceType: "manual_add",
    sourceId,
    questionText: "",
    retained: true,
    sourceStandardQuestion: "",
  };
  unknownState.extraReviewItems.push(review);
  const element = appendUnknownExtraReviewItem(review, false);
  updateUnknownReviewReadiness();
  element.querySelector("[data-unknown-final-question]").focus();
}

function renderUnknownReview(payload) {
  unknownState.status = payload.cycle_binding?.status || payload.status || "missing";
  unknownState.confirmedAt = payload.cycle_binding?.confirmed_at || null;
  unknownState.candidates = payload.new_faq_candidates || [];
  unknownState.candidateReviews = payload.candidate_reviews;
  const savedReviews = unknownState.candidateReviews || [];
  const reviews = new Map(savedReviews
    .filter((item) => (item.sourceType || "ai_candidate") === "ai_candidate")
    .map((item) => [item.sourceId || item.issueId, item]));
  unknownState.extraReviewItems = savedReviews
    .filter((item) => (item.sourceType || "ai_candidate") !== "ai_candidate")
    .map((item) => ({ ...item }));
  const list = document.querySelector("#unknown-review-list");
  list.replaceChildren();
  if (!unknownState.candidates.length && !unknownState.extraReviewItems.length) {
    const empty = document.createElement("p");
    empty.className = "unknown-review-empty";
    empty.textContent = "本期暂无候选新增问题，可直接确认。也可逐条自定义补充。";
    list.appendChild(empty);
  }
  unknownState.candidates.forEach((candidate) => {
    const saved = reviews.get(candidate.issue_id);
    const item = document.createElement("article");
    item.className = "unknown-review-item";
    item.dataset.issueId = candidate.issue_id;
    item.dataset.sourceType = "ai_candidate";
    item.dataset.sourceId = candidate.issue_id;
    item.innerHTML = `<div class="unknown-review-evidence"><b>${escapeHtml(candidate.standard_question)}</b><span>系统新增FAQ候选｜${escapeHtml(candidate.category || "未分类")}｜${formatNumber(candidate.inquiry_count)}次</span><p>${escapeHtml(candidate.reason || candidate.recommendation || "AI建议新增FAQ")}</p></div><label><span>审核决定</span><select data-unknown-review-decision><option value="">请选择</option><option value="keep">保留</option><option value="reject">不保留</option></select></label><label class="unknown-final-question"><span>最终问题文本</span><input data-unknown-final-question type="text" maxlength="500" value="${escapeHtml(saved?.questionText || candidate.standard_question)}" /></label>`;
    const select = item.querySelector("[data-unknown-review-decision]");
    if (saved) select.value = saved.retained ? "keep" : "reject";
    select.disabled = unknownState.status === "confirmed";
    item.querySelector("[data-unknown-final-question]").disabled = unknownState.status === "confirmed";
    select.addEventListener("change", updateUnknownReviewReadiness);
    item.querySelector("[data-unknown-final-question]").addEventListener("input", updateUnknownReviewReadiness);
    list.appendChild(item);
  });
  const confirmed = unknownState.status === "confirmed";
  unknownState.extraReviewItems.forEach((review) => appendUnknownExtraReviewItem(review, confirmed));
  document.querySelector("#unknown-review-title").textContent = confirmed
    ? "未知问题结果已确认"
    : unknownState.isEditingConfirmed ? "未知问题结果待重新确认" : "未知问题分析结果待确认";
  const cycle = unknownState.selectedCycle;
  const count = payload.cycle_binding?.final_new_question_count;
  document.querySelector("#unknown-review-cycle").textContent = cycle
    ? `${cycle.client}｜${cycle.display_text}${confirmed ? `｜最终新增${formatNumber(count || 0)}项` : ""}`
    : "请选择报告周期";
  document.querySelector("#unknown-confirmed-at").textContent = unknownState.confirmedAt
    ? `确认时间：${unknownState.confirmedAt}` : "确认时间：待确认";
  unknownConfirmButton.querySelector("span").textContent = confirmed ? "已确认" : "确认未知问题结果";
  syncManualReviewAddButtons();
  if (cycle) {
    cycle.unknown_issue_status = unknownState.status;
    const option = Array.from(unknownCycleSelect.options).find((entry) => entry.value === cycleKey(cycle));
    if (option) option.textContent = unknownCycleLabel(cycle);
    renderUnknownCycleSelection();
  }
  updateUnknownReviewReadiness();
}

async function loadSelectedUnknownResult() {
  const cycle = unknownState.selectedCycle;
  if (!cycle) return;
  try {
    const response = await fetch(`/api/v1/unknown-issue/cycle/${encodeURIComponent(cycle.client)}/${cycle.start_date}/${cycle.end_date}`);
    if (!response.ok) throw new Error(await responseMessage(response));
    const payload = await response.json();
    if (payload.status === "missing") {
      unknownState.status = "missing";
      return;
    }
    unknownState.analysisId = null;
    unknownState.downloadUrl = null;
    unknownState.downloadName = null;
    renderUnknownResults(payload);
    renderUnknownReview(payload);
    unknownDownloadButton.disabled = true;
  } catch (error) {
    showUnknownError(/fetch/i.test(error.message) ? "无法读取报告周期状态，请确认服务正在运行。" : error.message);
  }
}

async function selectUnknownCycle(value) {
  unknownState.selectedCycle = unknownState.cycles.find((cycle) => cycleKey(cycle) === value) || null;
  resetUnknownResults();
  renderUnknownCycleSelection();
  updateUnknownReadiness();
  if (unknownState.selectedCycle) await loadSelectedUnknownResult();
}

function isKongtongMonthlyUnknownIssueMode() {
  return workspaceState.customerId === "kongtong"
    && workspaceState.reportType === "monthly";
}

function configureUnknownIssueMode() {
  const monthly = isKongtongMonthlyUnknownIssueMode();
  const contextKey = `${workspaceState.customerId}:${workspaceState.reportType}`;
  document.querySelectorAll("[data-unknown-weekly-only]").forEach((element) => {
    element.classList.toggle("cleaning-mode-hidden", monthly);
  });
  document.querySelectorAll("[data-unknown-monthly-only]").forEach((element) => {
    element.hidden = !monthly;
  });
  if (!monthly) {
    kongtongUnknownState.contextKey = null;
    return;
  }
  if (kongtongUnknownState.contextKey !== contextKey) {
    kongtongUnknownState.contextKey = contextKey;
    kongtongUnknownState.periodKey = "";
    kongtongUnknownPeriodKey.value = "";
    kongtongUnknownState.unknown = null;
    kongtongUnknownState.knowledge = null;
    document.querySelectorAll("[data-kongtong-unknown-dropzone]").forEach((zone) => {
      zone.classList.remove("has-file");
      zone.querySelector("input").value = "";
      zone.querySelector(".drop-empty").hidden = false;
      zone.querySelector(".file-selected").hidden = true;
    });
  }
  renderKongtongUnknownContext();
  resetKongtongUnknownResults();
  hideKongtongUnknownError();
  updateKongtongUnknownReadiness();
  if (kongtongUnknownState.periodKey) loadKongtongUnknownStatus();
}

function renderKongtongUnknownContext() {
  kongtongUnknownPeriodDisplay.textContent = kongtongUnknownState.periodKey
    ? formatCleaningMonth(kongtongUnknownState.periodKey)
    : "—";
}

function hideKongtongUnknownError() {
  kongtongUnknownError.hidden = true;
  kongtongUnknownError.textContent = "";
}

function showKongtongUnknownError(message) {
  kongtongUnknownError.textContent = message;
  kongtongUnknownError.hidden = false;
}

const UNKNOWN_ISSUE_FRAMEWORK_DETAILS = new Set(["not found", "method not allowed"]);

async function kongtongUnknownResponseMessage(response) {
  try {
    const payload = await response.json();
    const detail = payload.detail;
    if (detail && typeof detail === "object") {
      if (Array.isArray(detail.errors) && detail.errors.length) {
        const first = detail.errors[0];
        return `${first.message || detail.message || "输入校验失败"}`;
      }
      if (detail.message) return detail.message;
    }
    if (typeof detail === "string" && detail.trim()) {
      // A bare framework 404/405 means this running service predates the
      // monthly unknown-issue routes; never surface the raw English string.
      if (UNKNOWN_ISSUE_FRAMEWORK_DETAILS.has(detail.trim().toLowerCase())) {
        return response.status === 404
          ? "当前运行的分析服务未包含崆峒月度未知问题接口，请重启工作台后再试。"
          : "当前运行的分析服务不支持该操作，请重启工作台后再试。";
      }
      return detail;
    }
    if (payload.message) return payload.message;
  } catch (_) {
    // Non-JSON responses fall back to a stable business message below.
  }
  return "未知问题分析未完成，请检查文件与配置后重试。";
}

function setKongtongUnknownRequirement(name, complete, pendingText, completeText) {
  const item = document.querySelector(`[data-kongtong-unknown-requirement="${name}"]`);
  if (!item) return;
  item.classList.toggle("done", complete);
  item.querySelector("i").innerHTML = complete ? CHECK_ICON : "";
  item.querySelector("em").textContent = complete ? completeText : pendingText;
}

function updateKongtongUnknownReadiness() {
  const monthly = isKongtongMonthlyUnknownIssueMode();
  if (!monthly) return;
  // Data cleaning is a parallel upstream module of the monthly report, not a
  // prerequisite here: the unknown-issue Excel carries its own month validation.
  const periodReady = Boolean(kongtongUnknownState.periodKey);
  const filesReady = Boolean(kongtongUnknownState.unknown) && Boolean(kongtongUnknownState.knowledge);
  const rulesReady = true;
  const stageAConfirmed = kongtongUnknownState.stageAStatus === "confirmed";
  const stageARunning = kongtongUnknownState.stageAStatus === "draft";
  const readyCount = Number(periodReady) + Number(Boolean(kongtongUnknownState.unknown))
    + Number(Boolean(kongtongUnknownState.knowledge)) + Number(rulesReady);
  const percent = Math.round((readyCount / 4) * 100);
  const allReady = periodReady && filesReady && rulesReady && !stageAConfirmed && !stageARunning;

  const fileCount = Number(Boolean(kongtongUnknownState.unknown)) + Number(Boolean(kongtongUnknownState.knowledge));
  document.querySelector("#kongtong-unknown-file-readiness").innerHTML = `<span>${fileCount} / 2</span> 项文件已选择`;
  document.querySelector("#kongtong-unknown-score-value").textContent = String(percent);
  document.querySelector("#kongtong-unknown-score-ring").style.background =
    `conic-gradient(var(--blue) 0 ${percent}%, #e2e8f0 ${percent}% 100%)`;
  document.querySelector("#kongtong-unknown-readiness-title").textContent =
    allReady ? "可以开始Stage A分析" : stageAConfirmed ? "Stage A 已确认" : stageARunning ? "Stage A 待确认" : "等待准备";
  document.querySelector("#kongtong-unknown-readiness-copy").textContent = stageAConfirmed
    ? "如需生成最终结果，请运行Stage B，或直接上传最终结果Excel。"
    : stageARunning ? "Stage A结果待确认；正式分析不会覆盖待确认结果。"
      : allReady ? "报告月份与两份文件均已准备"
        : "请选择报告月份并补充两份分析文件";

  setKongtongUnknownRequirement("period", periodReady, "待选择", "已选择");
  setKongtongUnknownRequirement("unknown", Boolean(kongtongUnknownState.unknown), "待选择", "已选择");
  setKongtongUnknownRequirement("knowledge", Boolean(kongtongUnknownState.knowledge), "待选择", "已选择");
  setKongtongUnknownRequirement("rules", rulesReady, "待配置", "已配置");


  kongtongUnknownAnalyzeButton.disabled = !allReady || kongtongUnknownState.isAnalyzing;
  const label = kongtongUnknownAnalyzeButton.querySelector("span");
  if (kongtongUnknownState.isAnalyzing) label.textContent = "正在分析…";
  else if (stageAConfirmed) label.textContent = "Stage A 已确认";
  else if (stageARunning) label.textContent = "Stage A 待确认";
  else if (allReady) label.textContent = "开始Stage A分析";
  else label.textContent = "请先完成全部输入";

  kongtongUnknownStageAConfirm.disabled = kongtongUnknownState.stageAStatus !== "draft"
    || kongtongUnknownState.isAnalyzing || kongtongUnknownState.isConfirming;
  kongtongUnknownFinalConfirm.disabled = kongtongUnknownState.finalStatus !== "draft"
    || kongtongUnknownState.isConfirming;
  kongtongUnknownStageBRun.hidden = !stageAConfirmed;
  kongtongUnknownStageBRun.disabled = kongtongUnknownState.finalStatus === "confirmed"
    || kongtongUnknownState.isConfirming;
  const stageBLabel = kongtongUnknownStageBRun.querySelector("span");
  stageBLabel.textContent = kongtongUnknownState.isConfirming ? "正在生成…"
    : kongtongUnknownState.finalStatus === "confirmed" ? "最终结果已确认" : "生成未覆盖问题";
}

function updateKongtongUnknownStatusCard() {
  const card = document.querySelector("#kongtong-unknown-status-card");
  const title = document.querySelector("#kongtong-unknown-status-title");
  const copy = document.querySelector("#kongtong-unknown-status-copy");
  if (!kongtongUnknownState.periodKey) {
    card.dataset.status = "empty";
    title.textContent = "等待上传";
    copy.textContent = "选择报告月份后读取该月份状态";
    return;
  }
  const stageALabel = kongtongUnknownState.stageAStatus === "confirmed" ? "Stage A：已确认"
    : kongtongUnknownState.stageAStatus === "draft" ? "Stage A：待确认" : "Stage A：未开始";
  const finalLabel = kongtongUnknownState.finalStatus === "confirmed" ? "知识库未覆盖问题：已确认"
    : kongtongUnknownState.finalStatus === "draft" ? "知识库未覆盖问题：待确认" : "知识库未覆盖问题：未开始";
  const sourceLabel = kongtongUnknownState.final?.source === "excel_import"
    ? "（Excel导入）"
    : kongtongUnknownState.final ? "（AI分析）" : "";
  card.dataset.status = kongtongUnknownState.finalStatus === "confirmed" ? "confirmed"
    : kongtongUnknownState.stageAStatus === "draft" || kongtongUnknownState.finalStatus === "draft" ? "draft" : "ready";
  title.textContent = kongtongUnknownState.finalStatus === "confirmed"
    ? "该月份未知问题分析已完成"
    : kongtongUnknownState.stageAStatus === "draft" ? "Stage A 待确认"
      : "该月份状态已读取";
  copy.textContent = `${stageALabel}｜${finalLabel}${sourceLabel}`;
}

async function loadKongtongUnknownStatus() {
  const periodKey = kongtongUnknownState.periodKey;
  if (!periodKey) return;
  const customerIdSnapshot = workspaceState.customerId;
  try {
    const response = await fetch(
      `/api/v1/monthly-unknown-issue/${encodeURIComponent(workspaceState.customerId)}/${encodeURIComponent(periodKey)}`,
    );
    if (!response.ok) throw new Error(await kongtongUnknownResponseMessage(response));
    const payload = await response.json();
    // A late response for another customer/month must not overwrite this page.
    if (customerIdSnapshot !== workspaceState.customerId
      || periodKey !== kongtongUnknownState.periodKey) return;
    applyKongtongUnknownStatus(payload);
    hideKongtongUnknownError();
  } catch (error) {
    if (customerIdSnapshot !== workspaceState.customerId
      || periodKey !== kongtongUnknownState.periodKey) return;
    const message = /fetch/i.test(error.message)
      ? "无法读取该月份未知问题状态，请确认服务正在运行。"
      : error.message;
    const card = document.querySelector("#kongtong-unknown-status-card");
    card.dataset.status = "error";
    document.querySelector("#kongtong-unknown-status-title").textContent = "状态读取失败";
    document.querySelector("#kongtong-unknown-status-copy").textContent = message;
    showKongtongUnknownError(message);
  }
}

function applyKongtongUnknownStatus(payload) {
  kongtongUnknownState.status = payload;
  kongtongUnknownState.stageAStatus = payload.stage_a_status || "missing";
  kongtongUnknownState.finalStatus = payload.final_status || "missing";
  kongtongUnknownState.stageA = payload.stage_a || null;
  kongtongUnknownState.final = payload.final || null;
  renderKongtongUnknownContext();
  renderKongtongUnknownResults();
  updateKongtongUnknownReadiness();
  updateKongtongUnknownStatusCard();
}

function resetKongtongUnknownResults() {
  kongtongUnknownState.stageA = null;
  kongtongUnknownState.final = null;
  kongtongUnknownState.stageAStatus = kongtongUnknownState.stageAStatus === "confirmed" ? "confirmed" : "missing";
  kongtongUnknownState.finalStatus = kongtongUnknownState.finalStatus === "confirmed" ? "confirmed" : "missing";
  document.querySelector("#kongtong-unknown-stage-a-results").hidden = true;
  document.querySelector("#kongtong-unknown-final-results").hidden = true;
  document.querySelector("#kongtong-unknown-result-placeholder").hidden = false;
  document.querySelector("#kongtong-unknown-empty-title").textContent = "结果区等待数据";
  document.querySelector("#kongtong-unknown-empty-copy").textContent =
    "选择报告月份并上传两份Excel后运行Stage A分析。";
  kongtongUnknownStageADownload.disabled = true;
  kongtongUnknownFinalDownload.disabled = true;
}


function renderKongtongUnknownResults() {
  const stageA = kongtongUnknownState.stageA;
  const final = kongtongUnknownState.final;
  const placeholder = document.querySelector("#kongtong-unknown-result-placeholder");
  const stageASection = document.querySelector("#kongtong-unknown-stage-a-results");
  const finalSection = document.querySelector("#kongtong-unknown-final-results");
  if (!stageA && !final) {
    placeholder.hidden = false;
    stageASection.hidden = true;
    finalSection.hidden = true;
    kongtongUnknownStageADownload.disabled = true;
    kongtongUnknownFinalDownload.disabled = true;
    return;
  }
  placeholder.hidden = true;
  if (stageA) {
    renderKongtongStageA(stageA);
    stageASection.hidden = false;
  } else {
    stageASection.hidden = true;
  }
  if (final) {
    renderKongtongFinal(final);
    finalSection.hidden = false;
  } else {
    finalSection.hidden = true;
  }
}

function renderKongtongStageA(payload) {
  const head = document.querySelector("#kongtong-unknown-stage-a-head");
  head.replaceChildren();
  (payload.review_columns || []).forEach((column) => {
    const cell = document.createElement("th");
    cell.textContent = column;
    head.appendChild(cell);
  });
  const body = document.querySelector("#kongtong-unknown-stage-a-body");
  body.replaceChildren();
  (payload.review_rows || []).forEach((row) => {
    const tr = document.createElement("tr");
    const values = [
      row.index,
      row.category,
      row.standard_question,
      (row.representative_questions || []).join("\n"),
      row.total_frequency,
      row.merged_question_count,
      null,
      (row.matched_questions || []).join("\n"),
      row.answer_summary,
      row.covered_part,
      row.missing_part,
      row.judgment_reason,
      row.suggested_action,
    ];
    values.forEach((value, index) => {
      const cell = document.createElement("td");
      if (index === 6) {
        const badge = document.createElement("span");
        badge.className = "unknown-coverage-badge";
        badge.dataset.status = row.coverage_status;
        badge.textContent = row.coverage_status;
        cell.appendChild(badge);
      } else {
        cell.textContent = value ?? "";
      }
      tr.appendChild(cell);
    });
    body.appendChild(tr);
  });
  const counts = payload.coverage_counts || {};
  const metrics = document.querySelector("#kongtong-unknown-stage-a-metrics");
  metrics.replaceChildren();
  const summary = [
    ["待审核问题", payload.item_count ?? 0],
    ["完整覆盖", counts["完整覆盖"] || 0],
    ["部分覆盖", counts["部分覆盖"] || 0],
    ["未覆盖", counts["未覆盖"] || 0],
  ];
  summary.forEach(([label, value]) => {
    const card = document.createElement("article");
    const span = document.createElement("span");
    span.textContent = label;
    const strong = document.createElement("strong");
    strong.textContent = String(value);
    card.append(span, strong);
    metrics.appendChild(card);
  });
  const confirmed = payload.stage_a_status === "confirmed";
  const banner = document.querySelector("#kongtong-unknown-stage-a-banner");
  banner.dataset.status = confirmed ? "confirmed" : "draft";
  document.querySelector("#kongtong-unknown-stage-a-banner-title").textContent =
    confirmed ? "Stage A 已确认" : "Stage A 待确认";
  document.querySelector("#kongtong-unknown-stage-a-banner-copy").textContent = confirmed
    ? `已确认，确认时间：${formatCleaningTimestamp(payload.confirmed_at)}。如需生成最终结果，请运行Stage B。`
    : "请审核下方13列匹配结果，确认后即可生成最终未覆盖问题。";
  kongtongUnknownStageAConfirm.hidden = confirmed;
  document.querySelector("#kongtong-unknown-result-title").textContent = "Stage A 审核结果";
  document.querySelector("#kongtong-unknown-result-description").textContent =
    `共${payload.item_count ?? 0}条标准问题，覆盖状态与建议处理方式见下表。`;
  kongtongUnknownStageADownload.disabled = !payload.download_url;
}

function renderKongtongFinal(payload) {
  const body = document.querySelector("#kongtong-unknown-final-body");
  body.replaceChildren();
  (payload.rows || []).forEach((row) => {
    const tr = document.createElement("tr");
    const cells = [row.index, row.category, row.natural_question, null];
    cells.forEach((value, index) => {
      const cell = document.createElement("td");
      if (index === 3) {
        const chip = document.createElement("span");
        chip.className = "unknown-status-chip";
        chip.textContent = row.current_status;
        cell.appendChild(chip);
      } else {
        cell.textContent = value ?? "";
      }
      tr.appendChild(cell);
    });
    body.appendChild(tr);
  });
  if (!(payload.rows || []).length) {
    const tr = document.createElement("tr");
    const cell = document.createElement("td");
    cell.colSpan = 4;
    cell.className = "unknown-table-empty";
    cell.textContent = "本月份没有需要新增的知识库未覆盖问题。";
    tr.appendChild(cell);
    body.appendChild(tr);
  }
  const confirmed = payload.final_status === "confirmed";
  const sourceLabel = payload.source === "excel_import" ? "Excel导入" : "AI分析";
  const banner = document.querySelector("#kongtong-unknown-final-banner");
  banner.dataset.status = confirmed ? "confirmed" : "draft";
  document.querySelector("#kongtong-unknown-final-banner-title").textContent =
    confirmed ? `知识库未覆盖问题：已确认（${sourceLabel}）` : `最终结果待确认（${sourceLabel}）`;
  document.querySelector("#kongtong-unknown-final-banner-copy").textContent = confirmed
    ? `该结果已可供月报生成读取。确认时间：${formatCleaningTimestamp(payload.confirmed_at)}。`
    : `来源：${sourceLabel}。确认后，该结果可供月报生成读取。`;
  kongtongUnknownFinalConfirm.hidden = confirmed;
  kongtongUnknownFinalDownload.disabled = !payload.download_url;
}

function formatCleaningTimestamp(value) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString("zh-CN", { hour12: false });
}

function setKongtongUnknownFile(kind, file) {
  if (!file || kongtongUnknownState.isAnalyzing) return;
  if (!isValidExcel(file)) {
    showKongtongUnknownError("仅支持 XLS / XLSX Excel 文件。");
    return;
  }
  if (file.size > 50 * 1024 * 1024) {
    showKongtongUnknownError("单个Excel文件不能超过50 MB。");
    return;
  }
  hideKongtongUnknownError();
  kongtongUnknownState[kind] = file;
  const zone = document.querySelector(`[data-kongtong-unknown-dropzone="${kind}"]`);
  zone.classList.add("has-file");
  zone.querySelector(".drop-empty").hidden = true;
  zone.querySelector(".file-selected").hidden = false;
  zone.querySelector(".file-name").textContent = file.name;
  zone.querySelector(".file-size").textContent = `${formatSize(file.size)} · 已选择，待分析`;
  updateKongtongUnknownReadiness();
}

function clearKongtongUnknownFile(kind) {
  if (kongtongUnknownState.isAnalyzing) return;
  kongtongUnknownState[kind] = null;
  const zone = document.querySelector(`[data-kongtong-unknown-dropzone="${kind}"]`);
  zone.classList.remove("has-file");
  zone.querySelector("input").value = "";
  zone.querySelector(".drop-empty").hidden = false;
  zone.querySelector(".file-selected").hidden = true;
  updateKongtongUnknownReadiness();
}

function setKongtongUnknownAnalyzing(isAnalyzing) {
  kongtongUnknownState.isAnalyzing = isAnalyzing;
  kongtongUnknownAnalyzeButton.setAttribute("aria-busy", String(isAnalyzing));
  kongtongUnknownAnalyzeButton.classList.toggle("loading", isAnalyzing);
  document.querySelectorAll(
    "#kongtong-unknown-monthly .unknown-dropzone input, #kongtong-unknown-monthly .remove-file, #kongtong-unknown-period-key",
  ).forEach((element) => { element.disabled = isAnalyzing; });
  updateKongtongUnknownReadiness();
}

async function runKongtongStageAAnalysis() {
  if (!isKongtongMonthlyUnknownIssueMode()) return;
  if (!kongtongUnknownState.periodKey) {
    showKongtongUnknownError("请先选择报告月份。");
    return;
  }
  if (!kongtongUnknownState.unknown || !kongtongUnknownState.knowledge) {
    showKongtongUnknownError("请先选择未知问题Excel与景区知识库Excel。");
    return;
  }
  if (kongtongUnknownState.isAnalyzing) return;

  hideKongtongUnknownError();
  setKongtongUnknownAnalyzing(true);
  const placeholder = document.querySelector("#kongtong-unknown-result-placeholder");
  placeholder.hidden = false;
  document.querySelector("#kongtong-unknown-empty-title").textContent = "正在运行Stage A分析";
  document.querySelector("#kongtong-unknown-empty-copy").textContent =
    "正在清洗归并问题、召回知识库候选并判断覆盖情况；真实AI分析可能需要较长时间，请保持页面打开…";
  document.querySelector("#kongtong-unknown-result-description").textContent =
    "正在调用已验证的崆峒未知问题Stage A模块";

  const formData = new FormData();
  formData.append("customer_id", workspaceState.customerId);
  formData.append("period_key", kongtongUnknownState.periodKey);
  formData.append("unknown_issue_file", kongtongUnknownState.unknown);
  formData.append("knowledge_base_file", kongtongUnknownState.knowledge);

  const controller = new AbortController();
  const timeoutId = window.setTimeout(() => controller.abort(), UNKNOWN_ANALYSIS_TIMEOUT_MS);
  try {
    const response = await fetch("/api/v1/monthly-unknown-issue/stage-a/analyze", {
      method: "POST",
      body: formData,
      signal: controller.signal,
    });
    if (!response.ok) throw new Error(await kongtongUnknownResponseMessage(response));
    const payload = await response.json();
    kongtongUnknownState.stageAStatus = payload.stage_a_status;
    kongtongUnknownState.stageA = payload;
    renderKongtongUnknownResults();
    updateKongtongUnknownReadiness();
    updateKongtongUnknownStatusCard();
    hideKongtongUnknownError();
    showToast("Stage A分析完成，请审核13列匹配结果后确认。");
  } catch (error) {
    const message = error.name === "AbortError"
      ? "分析等待超过30分钟，后端可能仍在处理。请先查看启动窗口日志，不要立即重复提交。"
      : (/fetch/i.test(error.message) ? "无法连接本地分析服务，请确认服务正在运行。" : error.message);
    placeholder.hidden = false;
    document.querySelector("#kongtong-unknown-empty-title").textContent = "Stage A分析未完成";
    document.querySelector("#kongtong-unknown-empty-copy").textContent = message;
    document.querySelector("#kongtong-unknown-result-description").textContent =
      "请根据提示检查报告月份、输入文件或服务状态后重试";
    showKongtongUnknownError(message);
  } finally {
    window.clearTimeout(timeoutId);
    setKongtongUnknownAnalyzing(false);
  }
}


async function confirmKongtongStageA() {
  if (kongtongUnknownState.stageAStatus !== "draft" || kongtongUnknownState.isConfirming) return;
  kongtongUnknownState.isConfirming = true;
  hideKongtongUnknownError();
  updateKongtongUnknownReadiness();
  try {
    const response = await fetch("/api/v1/monthly-unknown-issue/stage-a/confirm", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        customer_id: workspaceState.customerId,
        period_key: kongtongUnknownState.periodKey,
      }),
    });
    if (!response.ok) throw new Error(await kongtongUnknownResponseMessage(response));
    const payload = await response.json();
    kongtongUnknownState.stageAStatus = payload.stage_a_status;
    kongtongUnknownState.stageA = payload;
    renderKongtongUnknownResults();
    updateKongtongUnknownReadiness();
    updateKongtongUnknownStatusCard();
    showToast("Stage A已确认。可以运行Stage B生成最终未覆盖问题。");
  } catch (error) {
    showKongtongUnknownError(/fetch/i.test(error.message)
      ? "无法连接本地确认服务，请确认服务正在运行。"
      : error.message);
  } finally {
    kongtongUnknownState.isConfirming = false;
    updateKongtongUnknownReadiness();
  }
}

async function runKongtongStageB() {
  if (kongtongUnknownState.stageAStatus !== "confirmed") {
    showKongtongUnknownError("请先确认Stage A审核结果，再生成最终未覆盖问题。");
    return;
  }
  if (kongtongUnknownState.finalStatus === "confirmed") {
    showKongtongUnknownError("该月份最终未覆盖问题已确认；禁止无提示覆盖。");
    return;
  }
  hideKongtongUnknownError();
  kongtongUnknownState.isConfirming = true;
  updateKongtongUnknownReadiness();
  document.querySelector("#kongtong-unknown-result-description").textContent =
    "正在运行Stage B二次复核与知识缺口归并…";
  try {
    const response = await fetch("/api/v1/monthly-unknown-issue/stage-b/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        customer_id: workspaceState.customerId,
        period_key: kongtongUnknownState.periodKey,
      }),
    });
    if (!response.ok) throw new Error(await kongtongUnknownResponseMessage(response));
    const payload = await response.json();
    kongtongUnknownState.finalStatus = payload.final_status;
    kongtongUnknownState.final = payload;
    renderKongtongUnknownResults();
    updateKongtongUnknownReadiness();
    updateKongtongUnknownStatusCard();
    showToast("最终知识库未覆盖问题已生成，请确认。");
  } catch (error) {
    showKongtongUnknownError(/fetch/i.test(error.message)
      ? "无法连接本地分析服务，请确认服务正在运行。"
      : error.message);
  } finally {
    kongtongUnknownState.isConfirming = false;
    updateKongtongUnknownReadiness();
  }
}

async function confirmKongtongFinal() {
  if (kongtongUnknownState.finalStatus !== "draft" || kongtongUnknownState.isConfirming) return;
  kongtongUnknownState.isConfirming = true;
  hideKongtongUnknownError();
  updateKongtongUnknownReadiness();
  try {
    const response = await fetch("/api/v1/monthly-unknown-issue/final/confirm", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        customer_id: workspaceState.customerId,
        period_key: kongtongUnknownState.periodKey,
      }),
    });
    if (!response.ok) throw new Error(await kongtongUnknownResponseMessage(response));
    const payload = await response.json();
    kongtongUnknownState.finalStatus = payload.final_status;
    kongtongUnknownState.final = payload;
    renderKongtongUnknownResults();
    updateKongtongUnknownReadiness();
    updateKongtongUnknownStatusCard();
    showToast("最终结果已确认，该结果已可供月报生成读取。");
  } catch (error) {
    showKongtongUnknownError(/fetch/i.test(error.message)
      ? "无法连接本地确认服务，请确认服务正在运行。"
      : error.message);
  } finally {
    kongtongUnknownState.isConfirming = false;
    updateKongtongUnknownReadiness();
  }
}

async function downloadKongtongUnknownArtifact(button, url, fallbackName, successText) {
  if (!url || button.disabled) return;
  const label = button.querySelector("span");
  const originalLabel = label.textContent;
  button.disabled = true;
  label.textContent = "正在下载…";
  try {
    const response = await fetch(url);
    if (!response.ok) throw new Error(await kongtongUnknownResponseMessage(response));
    const blob = await response.blob();
    const objectUrl = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = objectUrl;
    link.download = fallbackName;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(objectUrl);
    showToast(successText);
  } catch (error) {
    showKongtongUnknownError(/fetch/i.test(error.message)
      ? "无法连接本地下载服务，请确认服务正在运行。"
      : error.message);
  } finally {
    button.disabled = false;
    label.textContent = originalLabel;
  }
}

async function loadUnknownCycles() {
  unknownCycleSelect.disabled = true;
  unknownCycleSelect.innerHTML = '<option value="">正在读取可用周期…</option>';
  try {
    const response = await fetch("/api/v1/unknown-issue/report-cycles");
    if (!response.ok) throw new Error(await responseMessage(response));
    const payload = await response.json();
    unknownState.cycles = payload.cycles || [];
    unknownState.cyclesLoaded = true;
    unknownCycleSelect.replaceChildren();
    if (!unknownState.cycles.length) {
      unknownCycleSelect.appendChild(new Option("暂无基础数据已确认的周期", ""));
      await selectUnknownCycle("");
      return;
    }
    unknownState.cycles.forEach((cycle) => unknownCycleSelect.appendChild(new Option(unknownCycleLabel(cycle), cycleKey(cycle))));
    unknownCycleSelect.value = cycleKey(unknownState.cycles[0]);
    await selectUnknownCycle(unknownCycleSelect.value);
  } catch (error) {
    unknownState.cyclesLoaded = false;
    unknownCycleSelect.innerHTML = '<option value="">周期读取失败</option>';
    showUnknownError(/fetch/i.test(error.message) ? "无法读取报告周期，请确认服务正在运行。" : error.message);
  } finally {
    unknownCycleSelect.disabled = false;
    updateUnknownReadiness();
  }
}

function resetUnknownResults() {
  unknownState.analysisId = null;
  unknownState.downloadUrl = null;
  unknownState.downloadName = null;
  unknownState.status = "missing";
  unknownState.confirmedAt = null;
  unknownState.candidates = [];
  unknownState.candidateReviews = null;
  unknownState.manualReview = [];
  unknownState.extraReviewItems = [];
  unknownState.isEditingConfirmed = false;
  unknownDownloadButton.disabled = true;
  unknownAnalysisResults.hidden = true;
  unknownResultPlaceholder.hidden = false;
  unknownResultPlaceholder.classList.remove("analyzing");
  document.querySelector("#unknown-empty-title").textContent = "结果区等待数据";
  document.querySelector("#unknown-empty-copy").textContent = "上传两个Excel并开始分析后，结果将在三个分类中呈现。";
  document.querySelector("#unknown-result-description").textContent = "运行分析后，可按结果类型查看并下载完整Excel";
  document.querySelector("#unknown-review-list").replaceChildren();
  document.querySelector("#unknown-review-count").textContent = "0 / 0 已审核";
  unknownConfirmButton.disabled = true;
  unknownAddCustomButton.disabled = true;
  unknownEditButton.hidden = true;
  unknownEditButton.disabled = true;
}

function setUnknownFile(kind, file) {
  if (!file || unknownState.isAnalyzing) return;
  if (!isValidExcel(file)) {
    showUnknownError("仅支持 XLS / XLSX Excel 文件。");
    return;
  }
  if (file.size > 50 * 1024 * 1024) {
    showUnknownError("单个Excel文件不能超过50 MB。");
    return;
  }

  resetUnknownResults();
  hideUnknownError();
  unknownState[kind] = file;
  const zone = document.querySelector(`[data-unknown-dropzone="${kind}"]`);
  zone.classList.add("has-file");
  zone.querySelector(".drop-empty").hidden = true;
  zone.querySelector(".file-selected").hidden = false;
  zone.querySelector(".file-name").textContent = file.name;
  zone.querySelector(".file-size").textContent = `${formatSize(file.size)} · 已选择，待分析`;
  updateUnknownReadiness();
}

function clearUnknownFile(kind) {
  if (unknownState.isAnalyzing) return;
  resetUnknownResults();
  hideUnknownError();
  unknownState[kind] = null;
  const zone = document.querySelector(`[data-unknown-dropzone="${kind}"]`);
  zone.classList.remove("has-file");
  zone.querySelector("input").value = "";
  zone.querySelector(".drop-empty").hidden = false;
  zone.querySelector(".file-selected").hidden = true;
  updateUnknownReadiness();
}

function setUnknownRequirement(name, complete) {
  const item = document.querySelector(`[data-unknown-requirement="${name}"]`);
  item.classList.toggle("done", complete);
  item.querySelector("i").innerHTML = complete ? CHECK_ICON : "";
  item.querySelector("em").textContent = complete ? "已选择" : "待选择";
}

function updateUnknownReadiness() {
  const selectedCount = Number(Boolean(unknownState.unknown)) + Number(Boolean(unknownState.knowledge));
  const cycleReady = Boolean(unknownState.selectedCycle);
  const readyCount = selectedCount + Number(cycleReady) + 1;
  const percent = Math.round((readyCount / 4) * 100);
  const allReady = selectedCount === 2 && cycleReady;

  document.querySelector("#unknown-file-readiness").innerHTML = `<span>${selectedCount} / 2</span> 项文件已选择`;
  document.querySelector("#unknown-score-value").textContent = String(percent);
  document.querySelector("#unknown-score-ring").style.background = `conic-gradient(var(--blue) 0 ${percent}%, #e2e8f0 ${percent}% 100%)`;
  document.querySelector("#unknown-readiness-title").textContent = allReady ? "可以开始分析" : "分析规则已就绪";
  document.querySelector("#unknown-readiness-copy").textContent = allReady ? "报告周期和两个分析文件均已准备" : "请选择报告周期并补充两份分析文件";
  setUnknownRequirement("unknown", Boolean(unknownState.unknown));
  setUnknownRequirement("knowledge", Boolean(unknownState.knowledge));

  unknownAnalyzeButton.disabled = !allReady || unknownState.isAnalyzing;
  const label = unknownAnalyzeButton.querySelector("span");
  if (unknownState.isAnalyzing) label.textContent = "正在分析…";
  else if (unknownState.analysisId) label.textContent = "重新分析";
  else if (allReady) label.textContent = "开始分析";
  else label.textContent = "请先选择两个文件";
}

function setUnknownAnalyzing(isAnalyzing) {
  unknownState.isAnalyzing = isAnalyzing;
  unknownAnalyzeButton.setAttribute("aria-busy", String(isAnalyzing));
  unknownAnalyzeButton.classList.toggle("loading", isAnalyzing);
  document.querySelectorAll("#view-unknown-question .unknown-dropzone input, #view-unknown-question .remove-file").forEach((element) => {
    element.disabled = isAnalyzing;
  });
  unknownCycleSelect.disabled = isAnalyzing;
  updateUnknownReadiness();
  updateUnknownReviewReadiness();
}

function appendUnknownRows(body, rows, columns, emptyText) {
  body.replaceChildren();
  if (!rows.length) {
    const row = document.createElement("tr");
    const cell = document.createElement("td");
    cell.colSpan = columns.length;
    cell.className = "unknown-table-empty";
    cell.textContent = emptyText;
    row.appendChild(cell);
    body.appendChild(row);
    return;
  }
  rows.forEach((item) => {
    const row = document.createElement("tr");
    columns.forEach((column) => {
      const cell = document.createElement("td");
      const value = column.value(item);
      cell.textContent = value ?? "";
      if (column.className) cell.classList.add(column.className);
      row.appendChild(cell);
    });
    body.appendChild(row);
  });
}

function renderUnknownManualRows(rows) {
  const body = document.querySelector("#unknown-manual-body");
  body.replaceChildren();
  if (!rows.length) {
    const row = document.createElement("tr");
    const cell = document.createElement("td");
    cell.colSpan = 5;
    cell.className = "unknown-table-empty";
    cell.textContent = "本次没有需要人工确认的问题。";
    row.appendChild(cell);
    body.appendChild(row);
    return;
  }
  rows.forEach((item) => {
    const row = document.createElement("tr");
    [
      item.original_questions.join("\n"),
      formatInferredQuestion(item.standard_question),
      item.uncertain_reason,
      item.confirmation_point,
    ].forEach((value, index) => {
      const cell = document.createElement("td");
      cell.textContent = value || "";
      if (index === 0) cell.classList.add("original-questions");
      if (index === 1) cell.classList.add("inferred-question");
      row.appendChild(cell);
    });
    const actionCell = document.createElement("td");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "unknown-add-manual-button";
    button.dataset.addManualQuestion = item.issue_id;
    button.textContent = "加入本期新增问题";
    button.addEventListener("click", () => addManualReviewQuestion(item));
    actionCell.appendChild(button);
    row.appendChild(actionCell);
    body.appendChild(row);
  });
  syncManualReviewAddButtons();
}

function formatInferredQuestion(value) {
  const text = String(value || "").trim();
  if (!text) return "";
  return text.endsWith("（推断）") ? text : `${text}（推断）`;
}

function selectUnknownTab(name) {
  document.querySelectorAll("[data-unknown-tab]").forEach((button) => {
    const active = button.dataset.unknownTab === name;
    button.classList.toggle("active", active);
    button.setAttribute("aria-selected", String(active));
  });
  document.querySelectorAll("[data-unknown-panel]").forEach((panel) => {
    const active = panel.dataset.unknownPanel === name;
    panel.classList.toggle("active", active);
    panel.hidden = !active;
  });
}

function renderUnknownResults(payload) {
  const summary = payload.summary;
  document.querySelector("#unknown-new-count").textContent = formatNumber(summary.new_faq_count);
  document.querySelector("#unknown-covered-count").textContent = formatNumber(summary.covered_count);
  document.querySelector("#unknown-manual-count").textContent = formatNumber(summary.manual_review_count);
  document.querySelector("#unknown-new-tab-count").textContent = formatNumber(summary.new_faq_count);
  document.querySelector("#unknown-covered-tab-count").textContent = formatNumber(summary.covered_count);
  document.querySelector("#unknown-manual-tab-count").textContent = formatNumber(summary.manual_review_count);

  appendUnknownRows(
    document.querySelector("#unknown-new-faq-body"),
    payload.new_faq_candidates,
    [
      { value: (item) => item.standard_question },
      { value: (item) => item.category },
      { value: (item) => item.original_questions.join("\n"), className: "original-questions" },
      { value: (item) => formatNumber(item.inquiry_count), className: "number-cell" },
      { value: (item) => item.recommendation, className: "recommendation-cell" },
    ],
    "本次没有进入最终筛选的新增FAQ候选。",
  );
  appendUnknownRows(
    document.querySelector("#unknown-covered-body"),
    payload.covered_faqs,
    [
      { value: (item) => item.standard_question },
      { value: (item) => item.matched_knowledge_question },
      { value: (item) => `${item.match_rate}%`, className: "match-rate-cell" },
      { value: (item) => item.reason },
    ],
    "本次没有判定为已有FAQ覆盖的问题。",
  );
  unknownState.manualReview = payload.manual_review || [];
  renderUnknownManualRows(unknownState.manualReview);

  selectUnknownTab("new");
  unknownResultPlaceholder.hidden = true;
  unknownResultPlaceholder.classList.remove("analyzing");
  unknownAnalysisResults.hidden = false;
  unknownDownloadButton.disabled = false;
  document.querySelector("#unknown-result-description").textContent = `分析完成 · 高频疑似新增问题${formatNumber(summary.high_frequency_count)}项`;
}

async function runUnknownAnalysis() {
  if (!unknownState.selectedCycle || !unknownState.unknown || !unknownState.knowledge || unknownState.isAnalyzing) {
    showUnknownError("请先选择基础数据已确认的报告周期、未知问题Excel和AI知识库Excel。");
    return;
  }

  hideUnknownError();
  unknownDownloadButton.disabled = true;
  setUnknownAnalyzing(true);
  unknownAnalysisResults.hidden = true;
  unknownResultPlaceholder.hidden = false;
  unknownResultPlaceholder.classList.add("analyzing");
  document.querySelector("#unknown-empty-title").textContent = "正在分析";
  document.querySelector("#unknown-empty-copy").textContent = "正在清洗归纳、匹配知识库并生成完整Excel；真实AI分析可能需要较长时间，请保持页面打开…";
  document.querySelector("#unknown-result-description").textContent = "正在调用已验证的未知问题处理模块";

  const formData = new FormData();
  formData.append("unknown_file", unknownState.unknown);
  formData.append("knowledge_file", unknownState.knowledge);
  formData.append("client", unknownState.selectedCycle.client);
  formData.append("start_date", unknownState.selectedCycle.start_date);
  formData.append("end_date", unknownState.selectedCycle.end_date);

  const controller = new AbortController();
  const timeoutId = window.setTimeout(() => controller.abort(), UNKNOWN_ANALYSIS_TIMEOUT_MS);
  try {
    const response = await fetch("/api/v1/unknown-issue/analyze", {
      method: "POST",
      body: formData,
      signal: controller.signal,
    });
    if (!response.ok) throw new Error(await unknownResponseMessage(response));

    const payload = await response.json();
    unknownState.isEditingConfirmed = false;
    unknownState.analysisId = payload.analysis_id;
    unknownState.downloadUrl = payload.download_url;
    unknownState.downloadName = payload.file_name;
    renderUnknownResults(payload);
    renderUnknownReview(payload);
    showToast("未知问题分析完成并保存为待确认，请逐项审核候选问题。");
  } catch (error) {
    const message = error.name === "AbortError"
      ? "分析等待超过30分钟，后端可能仍在处理。请先查看启动窗口日志，不要立即重复提交。"
      : (/fetch/i.test(error.message) ? "无法连接本地分析服务，请确认服务正在运行。" : error.message);
    unknownState.analysisId = null;
    unknownState.downloadUrl = null;
    unknownState.downloadName = null;
    unknownResultPlaceholder.classList.remove("analyzing");
    document.querySelector("#unknown-empty-title").textContent = "分析未完成";
    document.querySelector("#unknown-empty-copy").textContent = message;
    document.querySelector("#unknown-result-description").textContent = "请根据提示检查配置或输入文件后重试";
    showUnknownError(message);
  } finally {
    window.clearTimeout(timeoutId);
    setUnknownAnalyzing(false);
  }
}

async function confirmUnknownResult() {
  if (!unknownState.selectedCycle || unknownState.status !== "draft" || unknownState.isAnalyzing) return;
  const items = Array.from(document.querySelectorAll(".unknown-review-item"));
  const decisions = [];
  const retainedTexts = new Set();
  for (const item of items) {
    const decisionInput = item.querySelector("[data-unknown-review-decision]");
    const decision = decisionInput ? decisionInput.value : "keep";
    const questionText = item.querySelector("[data-unknown-final-question]").value.trim();
    if (!decision) return showUnknownError("请先完成所有候选问题的保留或不保留判断。");
    if (decision === "keep" && !questionText) return showUnknownError("保留的问题必须填写最终问题文本。");
    if (decision === "keep") {
      const normalized = questionText;
      if (retainedTexts.has(normalized)) return showUnknownError("存在完全相同的新增问题，请删除或修改重复项。");
      retainedTexts.add(normalized);
    }
    decisions.push({
      issueId: item.dataset.issueId,
      sourceType: item.dataset.sourceType || "ai_candidate",
      sourceId: item.dataset.sourceId || item.dataset.issueId,
      questionText,
      retained: decision === "keep",
    });
  }
  unknownConfirmButton.disabled = true;
  unknownConfirmButton.querySelector("span").textContent = "正在确认…";
  hideUnknownError();
  const cycle = unknownState.selectedCycle;
  try {
    const reviewResponse = await fetch("/api/v1/unknown-issue/review-final-questions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ client: cycle.client, start_date: cycle.start_date, end_date: cycle.end_date, decisions }),
    });
    if (!reviewResponse.ok) throw new Error(await responseMessage(reviewResponse));
    const confirmResponse = await fetch("/api/v1/unknown-issue/confirm", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ client: cycle.client, start_date: cycle.start_date, end_date: cycle.end_date }),
    });
    if (!confirmResponse.ok) throw new Error(await responseMessage(confirmResponse));
    const payload = await confirmResponse.json();
    unknownState.isEditingConfirmed = false;
    renderUnknownResults(payload);
    renderUnknownReview(payload);
    showToast(payload.final_new_questions.length ? "本期新增问题已确认并保存。" : "已确认：本期暂无新增问题。");
  } catch (error) {
    showUnknownError(/fetch/i.test(error.message) ? "无法连接本地确认服务，请确认服务正在运行。" : error.message);
    updateUnknownReviewReadiness();
  }
}

async function editConfirmedUnknownResult() {
  if (!unknownState.selectedCycle || unknownState.status !== "confirmed" || unknownState.isAnalyzing) return;
  const cycle = unknownState.selectedCycle;
  unknownEditButton.disabled = true;
  hideUnknownError();
  try {
    const response = await fetch("/api/v1/unknown-issue/edit-confirmed", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ client: cycle.client, start_date: cycle.start_date, end_date: cycle.end_date }),
    });
    if (!response.ok) throw new Error(await responseMessage(response));
    const payload = await response.json();
    unknownState.isEditingConfirmed = true;
    renderUnknownResults(payload);
    renderUnknownReview(payload);
    unknownDownloadButton.disabled = !unknownState.downloadUrl;
    showToast("已进入编辑状态，修改后请重新确认未知问题结果。");
  } catch (error) {
    showUnknownError(/fetch/i.test(error.message) ? "无法连接本地服务，请确认服务正在运行。" : error.message);
    updateUnknownReviewReadiness();
  }
}

async function downloadUnknownResult() {
  if (!unknownState.downloadUrl || unknownDownloadButton.disabled) return;
  const label = unknownDownloadButton.querySelector("span");
  unknownDownloadButton.disabled = true;
  label.textContent = "正在下载…";
  try {
    const response = await fetch(unknownState.downloadUrl);
    if (!response.ok) throw new Error(await responseMessage(response));
    const blob = await response.blob();
    const objectUrl = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = objectUrl;
    link.download = unknownState.downloadName || "未知问题分析结果.xlsx";
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(objectUrl);
    showToast("完整分析Excel下载已开始。");
  } catch (error) {
    const message = /fetch/i.test(error.message) ? "无法连接本地下载服务，请确认服务正在运行。" : error.message;
    showUnknownError(message);
  } finally {
    unknownDownloadButton.disabled = !unknownState.downloadUrl;
    label.textContent = "下载完整分析Excel";
  }
}

function showReportError(message) {
  reportGenerationError.textContent = message;
  reportGenerationError.hidden = false;
  showToast(message);
}

function setCleaningError(message = "") {
  const error = document.querySelector("#cleaning-error");
  error.textContent = message;
  error.hidden = !message;
  if (message) showToast(message);
}

function setCleanMonthlyError(message = "") {
  cleanMonthlyAiError.textContent = message;
  cleanMonthlyAiError.hidden = !message;
}

function setHistoryInitializationError(message = "") {
  historyInitializationError.textContent = message;
  historyInitializationError.hidden = !message;
}

function showHistoryInitializationRequired() {
  cleaningState.historyRequired = true;
  document.querySelector("#history-initialization").hidden = false;
  const status = document.querySelector("#history-status");
  status.dataset.status = "missing";
  document.querySelector("#history-status-text").textContent = "⚠ 未初始化";
  document.querySelector("#history-status-period").textContent = "请选择上一期已生成的结构化周报数据";
  updateCleaningReadiness();
}

function setHistoryFile(file) {
  if (!file || cleaningState.isInitializingHistory) return;
  if (!/\.(html|json)$/i.test(file.name)) {
    historyDataFile.value = "";
    cleaningState.historyFile = null;
    setHistoryInitializationError("文件类型不支持，请选择.html或.json文件。");
    historyInitializeButton.disabled = true;
    return;
  }
  if (file.size > 50 * 1024 * 1024) {
    historyDataFile.value = "";
    cleaningState.historyFile = null;
    setHistoryInitializationError("上一期周报数据不能超过50 MB。");
    historyInitializeButton.disabled = true;
    return;
  }
  cleaningState.historyFile = file;
  setHistoryInitializationError();
  document.querySelector("#history-file-name").textContent = `${file.name} · ${formatSize(file.size)}`;
  historyInitializeButton.disabled = false;
}

async function initializeHistory() {
  if (!cleaningState.historyFile || cleaningState.isInitializingHistory) return;
  cleaningState.isInitializingHistory = true;
  historyInitializeButton.disabled = true;
  historyInitializeButton.querySelector("span").textContent = "正在初始化…";
  historyDataFile.disabled = true;
  setHistoryInitializationError();
  const formData = new FormData();
  formData.append("history_file", cleaningState.historyFile);
  try {
    const response = await fetch("/api/v1/report-cycle/initialize-history", { method: "POST", body: formData });
    if (!response.ok) throw new Error(await responseMessage(response));
    const payload = await response.json();
    cleaningState.historyRequired = false;
    const status = document.querySelector("#history-status");
    status.dataset.status = "ready";
    document.querySelector("#history-status-text").textContent = "✓ 已找到";
    document.querySelector("#history-status-period").textContent = `${payload.client}｜${payload.report_period.displayText}`;
    setCleaningError();
    cleaningState.status = "empty";
    document.querySelector("#clean-status-card").dataset.status = "ready";
    document.querySelector("#clean-status-title").textContent = "上一期历史数据已找到";
    document.querySelector("#clean-status-copy").textContent = "三份本期文件已保留，可以直接开始数据清洗";
    showToast(`历史数据初始化完成：${payload.client}｜${payload.report_period.displayText}`);
  } catch (error) {
    setHistoryInitializationError(/fetch/i.test(error.message) ? "无法连接本地初始化服务，请确认服务正在运行。" : error.message);
  } finally {
    cleaningState.isInitializingHistory = false;
    historyDataFile.disabled = false;
    historyInitializeButton.disabled = !cleaningState.historyFile;
    historyInitializeButton.querySelector("span").textContent = "初始化历史数据";
    updateCleaningReadiness();
  }
}

function cleanMonthlyUpdate() {
  const month = cleanMonthlyAiMonth.value.trim();
  const rateText = cleanMonthlyAiRate.value.trim();
  if (!month && !rateText) return { valid: true, month: null, rate: null, message: "" };
  if (!month || !rateText) {
    return { valid: false, month, rate: rateText, message: "请同时填写月份和月度AI解决率，或全部留空。" };
  }
  if (!/^\d{4}-(0[1-9]|1[0-2])$/.test(month)) {
    return { valid: false, month, rate: rateText, message: "月份格式不正确，请选择明确月份。" };
  }
  const isPercent = rateText.endsWith("%");
  const numericText = isPercent ? rateText.slice(0, -1).trim() : rateText;
  const numericValue = Number(numericText);
  const normalizedRate = isPercent ? numericValue / 100 : numericValue;
  if (!numericText || !Number.isFinite(normalizedRate) || normalizedRate < 0 || normalizedRate > 1) {
    return { valid: false, month, rate: rateText, message: "月度AI解决率请输入0%到100%的百分比，例如75.3%。" };
  }
  return { valid: true, month, rate: rateText, message: "" };
}

function configureDataCleaningMode() {
  const monthly = isKongtongMonthlyCleaningMode();
  const customer = customerById(workspaceState.customerId);
  document.querySelectorAll("[data-cleaning-weekly-only]").forEach((element) => {
    element.classList.toggle("cleaning-mode-hidden", monthly);
  });
  document.querySelectorAll("[data-cleaning-monthly-only]").forEach((element) => {
    element.hidden = !monthly;
  });
  document.querySelector("#data-cleaning-context").textContent = `${customer?.name || workspaceState.customerId} · ${REPORT_TYPE_LABELS[workspaceState.reportType] || ""}`;
  document.querySelector("#data-cleaning-description").textContent = monthly
    ? "将4份月度原始数据自动整理为可审核、可确认的标准月度数据。"
    : "将三份本期原始数据整理为可审核、可确认的标准周期数据。";
  document.querySelector("#clean-files-step-copy").textContent = monthly
    ? "选择月份并准备4份原始数据"
    : "准备三份本期原始数据";
  document.querySelector("#clean-upload-title").textContent = monthly ? "上传月度源文件" : "上传本期源文件";
  document.querySelector("#clean-upload-copy").textContent = monthly
    ? "请选择报告月份并上传4份原始数据，支持 XLS / XLSX"
    : "只需三份原始数据，支持 XLS / XLSX";
  document.querySelector("#clean-review-results").hidden = monthly || !cleaningState.lastPayload;
  document.querySelector("#kongtong-clean-review-results").hidden = !monthly || !kongtongCleaningState.lastPayload;
  setCleaningError();
  if (monthly) {
    if (kongtongCleaningState.lastPayload) renderKongtongCleanReview(kongtongCleaningState.lastPayload);
    else resetKongtongCleanReview();
    updateKongtongCleaningReadiness();
    if (kongtongCleaningState.periodKey) loadKongtongCleaningResult();
  } else {
    cleanStartButton.closest(".panel-actions").hidden = false;
    if (cleaningState.lastPayload) renderCleanReview(cleaningState.lastPayload);
    else resetCleanReview();
    updateCleaningReadiness();
  }
}

function formatCleanPercent(value) {
  return value === null || value === undefined ? "—" : `${(Number(value) * 100).toFixed(1)}%`;
}

function formatCleaningMonth(periodKey) {
  const match = /^(\d{4})-(\d{2})$/.exec(periodKey || "");
  return match ? `${match[1]}年${Number(match[2])}月` : periodKey || "—";
}

function resetKongtongCleanReview({ message = "选择报告月份并上传4份源数据后开始自动清洗。" } = {}) {
  kongtongCleaningState.status = "empty";
  kongtongCleaningState.confirmedAt = null;
  kongtongCleaningState.lastPayload = null;
  kongtongCleaningState.officialPayload = null;
  kongtongCleaningState.previewPayload = null;
  kongtongCleaningState.isPreviewMode = false;
  document.querySelector("#clean-review-placeholder").hidden = false;
  document.querySelector("#clean-review-placeholder b").textContent = "等待清洗结果";
  document.querySelector("#clean-review-placeholder p").textContent = message;
  document.querySelector("#clean-review-results").hidden = true;
  document.querySelector("#kongtong-clean-review-results").hidden = true;
  const badge = document.querySelector("#clean-review-badge");
  badge.textContent = "尚未清洗";
  badge.dataset.status = "empty";
  kongtongCleanConfirmButton.hidden = false;
  kongtongCleanConfirmButton.disabled = true;
  kongtongCleanConfirmButton.querySelector("span").textContent = "确认保存";
  setCleanWorkflow("files");
}

function clearKongtongCleanFiles() {
  KONGTONG_CLEAN_REQUIRED_FILES.forEach(([kind]) => {
    kongtongCleaningState[kind] = null;
    const zone = document.querySelector(`[data-kongtong-clean-dropzone="${kind}"]`);
    zone.classList.remove("has-file");
    zone.querySelector("input").value = "";
    zone.querySelector(".drop-empty").hidden = false;
    zone.querySelector(".file-selected").hidden = true;
  });
}

function setKongtongCleanFile(kind, file) {
  if (!file || kongtongCleaningState.isCleaning || kongtongCleaningState.isConfirming) return;
  if (kongtongCleaningState.status === "confirmed" && !kongtongCleaningState.isPreviewMode) {
    const zone = document.querySelector(`[data-kongtong-clean-dropzone="${kind}"]`);
    zone.querySelector("input").value = "";
    return setCleaningError("该月份正式数据为只读状态，请点击“重新测试”后上传文件。");
  }
  if (!isValidExcel(file)) return setCleaningError("仅支持 XLS / XLSX Excel 文件。");
  if (file.size > 50 * 1024 * 1024) return setCleaningError("单个Excel文件不能超过50 MB。");
  if (kongtongCleaningState.status !== "confirmed") resetKongtongCleanReview();
  setCleaningError();
  kongtongCleaningState[kind] = file;
  const zone = document.querySelector(`[data-kongtong-clean-dropzone="${kind}"]`);
  zone.classList.add("has-file");
  zone.querySelector(".drop-empty").hidden = true;
  zone.querySelector(".file-selected").hidden = false;
  zone.querySelector(".file-name").textContent = file.name;
  zone.querySelector(".file-size").textContent = `${formatSize(file.size)} · 已选择，待清洗`;
  if (kongtongCleaningState.isPreviewMode) setCleanWorkflow("files");
  updateKongtongCleaningReadiness();
}

function clearKongtongCleanFile(kind) {
  if (kongtongCleaningState.isCleaning || kongtongCleaningState.isConfirming
    || (kongtongCleaningState.status === "confirmed" && !kongtongCleaningState.isPreviewMode)) return;
  if (kongtongCleaningState.status !== "confirmed") resetKongtongCleanReview();
  kongtongCleaningState[kind] = null;
  const zone = document.querySelector(`[data-kongtong-clean-dropzone="${kind}"]`);
  zone.classList.remove("has-file");
  zone.querySelector("input").value = "";
  zone.querySelector(".drop-empty").hidden = false;
  zone.querySelector(".file-selected").hidden = true;
  if (kongtongCleaningState.isPreviewMode) setCleanWorkflow("files");
  setCleaningError();
  updateKongtongCleaningReadiness();
}

function updateKongtongCleaningReadiness() {
  const selected = KONGTONG_CLEAN_REQUIRED_FILES.reduce(
    (count, [kind]) => count + Number(Boolean(kongtongCleaningState[kind])), 0,
  );
  const periodReady = /^\d{4}-(0[1-9]|1[0-2])$/.test(kongtongCleaningState.periodKey);
  const allReady = selected === KONGTONG_CLEAN_REQUIRED_FILES.length;
  document.querySelector("#clean-file-readiness").innerHTML = `<span>${selected} / 4</span> 项文件已选择`;
  const periodRequirement = document.querySelector('[data-kongtong-clean-requirement="period"]');
  periodRequirement.classList.toggle("done", periodReady);
  periodRequirement.querySelector("i").innerHTML = periodReady ? CHECK_ICON : "";
  periodRequirement.querySelector("em").textContent = periodReady ? formatCleaningMonth(kongtongCleaningState.periodKey) : "待选择";
  KONGTONG_CLEAN_REQUIRED_FILES.forEach(([kind]) => {
    const complete = Boolean(kongtongCleaningState[kind]);
    const item = document.querySelector(`[data-kongtong-clean-requirement="${kind}"]`);
    item.classList.toggle("done", complete);
    item.querySelector("i").innerHTML = complete ? CHECK_ICON : "";
    item.querySelector("em").textContent = complete ? "已选择" : "待选择";
  });
  const confirmed = kongtongCleaningState.status === "confirmed";
  const confirmedReadonly = confirmed && !kongtongCleaningState.isPreviewMode;
  const busy = kongtongCleaningState.isCleaning || kongtongCleaningState.isConfirming;
  cleanStartButton.disabled = !periodReady || !allReady || confirmedReadonly || busy;
  const label = cleanStartButton.querySelector("span");
  if (kongtongCleaningState.isCleaning) label.textContent = "正在清洗…";
  else if (confirmedReadonly) label.textContent = "该月份已确认";
  else if (kongtongCleaningState.isPreviewMode && allReady) label.textContent = "运行测试清洗";
  else if (allReady && periodReady) label.textContent = kongtongCleaningState.status === "draft" ? "重新自动清洗" : "自动清洗";
  else if (!periodReady) label.textContent = "请先选择报告月份";
  else label.textContent = "请先选择四份文件";
  document.querySelectorAll("[data-kongtong-clean-dropzone] input, [data-kongtong-clean-dropzone] .remove-file").forEach((element) => {
    element.disabled = busy || confirmedReadonly;
  });
  kongtongCleanConfirmButton.disabled = confirmed || kongtongCleaningState.status !== "draft" || busy;
  document.querySelector("#kongtong-clean-confirmed-readonly").hidden = !confirmedReadonly;
  document.querySelector("#kongtong-clean-preview-notice").hidden = !kongtongCleaningState.isPreviewMode;
  document.querySelector("#kongtong-clean-upload-grid").hidden = confirmedReadonly;
  const monthlyRequirements = document.querySelector('[data-cleaning-monthly-only].requirements-mini');
  if (monthlyRequirements) monthlyRequirements.hidden = confirmedReadonly;
  cleanStartButton.closest(".panel-actions").hidden = confirmedReadonly;
  if (kongtongCleaningState.status === "empty") {
    const card = document.querySelector("#clean-status-card");
    card.dataset.status = allReady && periodReady ? "ready" : "empty";
    document.querySelector("#clean-status-title").textContent = allReady && periodReady ? "文件已准备" : "等待上传";
    document.querySelector("#clean-status-copy").textContent = allReady && periodReady ? "可以开始自动清洗" : "请选择报告月份和4份源文件";
  }
}

function renderKongtongDailyRows(target, rows, columns) {
  target.innerHTML = rows.map((row) => {
    const missing = row.source_record_present === false;
    const dateCell = `${escapeHtml(row.date)}${missing ? '<small class="clean-source-note">源数据无记录，已按0补齐</small>' : ""}`;
    const values = columns.map(({ key, type = "number" }) => (
      type === "rate" ? formatCleanPercent(row[key]) : formatNumber(row[key])
    ));
    return `<tr${missing ? ' class="source-missing"' : ""}><td>${dateCell}</td>${values.map((value) => `<td>${value}</td>`).join("")}</tr>`;
  }).join("");
}

function renderKongtongCleanReview(payload, { preview = false } = {}) {
  const data = payload.data;
  const inbound = data.inbound.monthly;
  const outbound = data.outbound.monthly;
  const ai = data.ai.monthly;
  const im = data.im.monthly;
  kongtongCleaningState.periodKey = payload.period_key;
  kongtongCleanPeriodKey.value = payload.period_key;
  if (preview) {
    kongtongCleaningState.previewPayload = payload;
  } else {
    kongtongCleaningState.status = payload.status;
    kongtongCleaningState.confirmedAt = payload.confirmed_at;
    kongtongCleaningState.lastPayload = payload;
    if (payload.status === "confirmed") kongtongCleaningState.officialPayload = payload;
  }
  document.querySelector("#clean-review-placeholder").hidden = true;
  document.querySelector("#clean-review-results").hidden = true;
  document.querySelector("#kongtong-clean-review-results").hidden = false;
  document.querySelector("#kongtong-clean-review-period").textContent = formatCleaningMonth(payload.period_key);
  document.querySelector("#kongtong-clean-review-confirmed-at").textContent = preview
    ? "测试运行（未保存）" : (payload.confirmed_at || "待确认");
  document.querySelector("#kongtong-clean-inbound-metrics").innerHTML = [
    ["呼入总量", formatNumber(inbound.total_calls)],
    ["人工接通量", formatNumber(inbound.human_answered_calls)],
    ["人工接通率", formatCleanPercent(inbound.human_answer_rate)],
    ["30秒内接通量", formatNumber(inbound.answered_within_30_seconds)],
    ["30秒内接通占比", formatCleanPercent(inbound.answered_within_30_seconds_rate)],
  ].map(([label, value]) => metricCard(label, value)).join("");
  document.querySelector("#kongtong-clean-outbound-metrics").innerHTML = [
    ["呼出总量", formatNumber(outbound.total_calls)],
    ["呼出成功量", formatNumber(outbound.successful_calls)],
    ["呼出成功率", formatCleanPercent(outbound.success_rate)],
  ].map(([label, value]) => metricCard(label, value)).join("");
  document.querySelector("#kongtong-clean-ai-metrics").innerHTML = [
    ["AI接入会话总数", formatNumber(ai.connected_sessions)],
    ["全自动解决会话数", formatNumber(ai.fully_resolved_sessions)],
    ["AI自助解决率", formatCleanPercent(ai.self_service_resolution_rate)],
  ].map(([label, value]) => metricCard(label, value)).join("");
  document.querySelector("#kongtong-clean-im-metrics").innerHTML = [
    ["IM会话总量", formatNumber(im.total_sessions)],
    ["机器人会话量", formatNumber(im.robot_sessions)],
    ["人工会话量", formatNumber(im.human_sessions)],
    ["会话自动解决率", formatCleanPercent(im.auto_resolution_rate)],
  ].map(([label, value]) => metricCard(label, value)).join("");
  renderKongtongDailyRows(document.querySelector("#kongtong-clean-inbound-daily"), data.inbound.daily, [
    { key: "total_calls" }, { key: "human_answered_calls" },
    { key: "human_answer_rate", type: "rate" }, { key: "answered_within_30_seconds" },
    { key: "answered_within_30_seconds_rate", type: "rate" },
  ]);
  renderKongtongDailyRows(document.querySelector("#kongtong-clean-outbound-daily"), data.outbound.daily, [
    { key: "total_calls" }, { key: "successful_calls" }, { key: "success_rate", type: "rate" },
  ]);
  renderKongtongDailyRows(document.querySelector("#kongtong-clean-ai-daily"), data.ai.daily, [
    { key: "connected_sessions" }, { key: "fully_resolved_sessions" },
    { key: "self_service_resolution_rate", type: "rate" },
  ]);
  renderKongtongDailyRows(document.querySelector("#kongtong-clean-im-daily"), data.im.daily, [
    { key: "total_sessions" }, { key: "robot_sessions" }, { key: "human_sessions" },
    { key: "auto_resolution_rate", type: "rate" },
  ]);
  const warnings = payload.warnings || payload.validation?.warnings || [];
  const warningPanel = document.querySelector("#kongtong-clean-warnings");
  warningPanel.hidden = warnings.length === 0;
  document.querySelector("#kongtong-clean-warning-title").textContent = `数据已完成清洗，但有${warnings.length}项需要注意。`;
  document.querySelector("#kongtong-clean-warning-list").innerHTML = warnings
    .map((warning) => `<li>${escapeHtml(warning.message || "数据需要人工注意")}</li>`).join("");
  const confirmed = !preview && payload.status === "confirmed";
  const badge = document.querySelector("#clean-review-badge");
  badge.dataset.status = preview ? "preview" : payload.status;
  badge.textContent = preview ? "测试结果" : (confirmed ? "已确认" : "待确认");
  document.querySelector("#kongtong-clean-confirm-title").textContent = preview
    ? "测试结果，不会覆盖正式数据" : (confirmed ? "数据已确认" : "数据待确认");
  document.querySelector("#kongtong-clean-confirm-copy").textContent = preview
    ? "本次结果仅用于测试查看，未写入正式artifact或metadata。"
    : confirmed
    ? `${formatCleaningMonth(payload.period_key)}数据清洗结果已确认保存。`
    : "确认后，该月份数据才能供后续模块读取。";
  kongtongCleanConfirmButton.disabled = confirmed || preview;
  kongtongCleanConfirmButton.hidden = confirmed || preview;
  const card = document.querySelector("#clean-status-card");
  card.dataset.status = preview ? "preview" : payload.status;
  document.querySelector("#clean-status-title").textContent = preview
    ? "测试清洗完成" : (confirmed ? "数据已确认" : "等待人工确认");
  document.querySelector("#clean-status-copy").textContent = preview
    ? "仅展示测试结果，正式数据保持不变"
    : confirmed ? "该月份标准数据已确认保存" : "请核对下方月度及每日数据";
  setCleanWorkflow(preview ? "review" : (confirmed ? "confirmed" : "review"));
  updateKongtongCleaningReadiness();
}

function enterKongtongPreviewMode() {
  if (kongtongCleaningState.status !== "confirmed" || !kongtongCleaningState.officialPayload) return;
  kongtongCleaningState.isPreviewMode = true;
  kongtongCleaningState.previewPayload = null;
  clearKongtongCleanFiles();
  setCleaningError();
  setCleanWorkflow("files");
  updateKongtongCleaningReadiness();
}

function exitKongtongPreviewMode() {
  if (!kongtongCleaningState.officialPayload || kongtongCleaningState.isCleaning) return;
  kongtongCleaningState.isPreviewMode = false;
  kongtongCleaningState.previewPayload = null;
  clearKongtongCleanFiles();
  setCleaningError();
  renderKongtongCleanReview(kongtongCleaningState.officialPayload);
}

async function monthlyCleaningResponseError(response) {
  let problem = null;
  try { problem = await response.json(); } catch (_) { /* Use fallback below. */ }
  const detail = problem?.detail || {};
  const context = [
    detail.source ? `来源：${detail.source}` : "",
    detail.date ? `日期：${detail.date}` : "",
    detail.field ? `字段：${detail.field}` : "",
    detail.row ? `行：${detail.row}` : "",
  ].filter(Boolean);
  const error = new Error(`${detail.message || "数据清洗未完成，请检查文件后重试。"}${context.length ? `（${context.join("；")}）` : ""}`);
  error.code = detail.code || "";
  return error;
}

async function loadKongtongCleaningResult() {
  const periodKey = kongtongCleaningState.periodKey;
  if (!periodKey || !isKongtongMonthlyCleaningMode()) return;
  setCleaningError();
  try {
    const response = await fetch(`/api/v1/monthly-data-cleaning/${encodeURIComponent(workspaceState.customerId)}/${encodeURIComponent(workspaceState.reportType)}/${encodeURIComponent(periodKey)}`);
    if (kongtongCleaningState.periodKey !== periodKey || !isKongtongMonthlyCleaningMode()) return;
    if (response.status === 404) {
      resetKongtongCleanReview({ message: `${formatCleaningMonth(periodKey)}尚未进行数据清洗，请上传4份源数据。` });
      kongtongCleaningState.periodKey = periodKey;
      kongtongCleanPeriodKey.value = periodKey;
      updateKongtongCleaningReadiness();
      return;
    }
    if (!response.ok) throw await monthlyCleaningResponseError(response);
    renderKongtongCleanReview(await response.json());
  } catch (error) {
    if (kongtongCleaningState.periodKey !== periodKey) return;
    setCleaningError(/fetch/i.test(error.message) ? "无法连接本地清洗服务，请确认服务正在运行。" : error.message);
  }
}

function setKongtongCleaningBusy(isBusy) {
  kongtongCleaningState.isCleaning = isBusy;
  cleanStartButton.classList.toggle("loading", isBusy);
  if (isBusy) {
    document.querySelector("#clean-status-card").dataset.status = "cleaning";
    document.querySelector("#clean-status-title").textContent = "正在清洗";
    document.querySelector("#clean-status-copy").textContent = kongtongCleaningState.isPreviewMode
      ? "正在隔离运行清洗，不会保存正式数据"
      : "正在读取4份源文件并保存月度草稿";
    setCleanWorkflow("cleaning");
  }
  updateKongtongCleaningReadiness();
}

async function runKongtongDataCleaning() {
  if (kongtongCleaningState.isCleaning || kongtongCleaningState.isConfirming) return;
  if (kongtongCleaningState.status === "confirmed" && !kongtongCleaningState.isPreviewMode) {
    return setCleaningError("该月份正式数据为只读状态，请点击“重新测试”。");
  }
  if (!/^\d{4}-(0[1-9]|1[0-2])$/.test(kongtongCleaningState.periodKey)) {
    return setCleaningError("请先选择报告月份。");
  }
  const missing = KONGTONG_CLEAN_REQUIRED_FILES.filter(([kind]) => !kongtongCleaningState[kind]);
  if (missing.length) return setCleaningError(`请先选择${missing.map(([, label]) => label).join("、")}。`);
  setCleaningError();
  setKongtongCleaningBusy(true);
  const formData = new FormData();
  formData.append("customer_id", workspaceState.customerId);
  formData.append("report_type", workspaceState.reportType);
  formData.append("period_key", kongtongCleaningState.periodKey);
  formData.append("inbound_file", kongtongCleaningState.inbound);
  formData.append("outbound_file", kongtongCleaningState.outbound);
  formData.append("ai_file", kongtongCleaningState.ai);
  formData.append("im_file", kongtongCleaningState.im);
  try {
    const endpoint = kongtongCleaningState.isPreviewMode
      ? "/api/v1/monthly-data-cleaning/preview"
      : "/api/v1/monthly-data-cleaning/clean";
    const response = await fetch(endpoint, { method: "POST", body: formData });
    if (!response.ok) throw await monthlyCleaningResponseError(response);
    const payload = await response.json();
    renderKongtongCleanReview(payload, { preview: kongtongCleaningState.isPreviewMode });
    showToast(kongtongCleaningState.isPreviewMode
      ? "测试清洗完成；正式数据未修改。"
      : "数据清洗完成，请核对月度及每日数据后确认保存。");
  } catch (error) {
    document.querySelector("#clean-status-card").dataset.status = "error";
    document.querySelector("#clean-status-title").textContent = "清洗失败";
    document.querySelector("#clean-status-copy").textContent = "请根据具体错误检查月份或源文件";
    setCleaningError(/fetch/i.test(error.message) ? "无法连接本地清洗服务，请确认服务正在运行。" : error.message);
  } finally {
    setKongtongCleaningBusy(false);
  }
}

async function confirmKongtongCleanData() {
  if (kongtongCleaningState.status !== "draft" || kongtongCleaningState.isConfirming) return;
  kongtongCleaningState.isConfirming = true;
  kongtongCleanConfirmButton.disabled = true;
  kongtongCleanConfirmButton.querySelector("span").textContent = "正在确认…";
  setCleaningError();
  try {
    const response = await fetch("/api/v1/monthly-data-cleaning/confirm", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        customer_id: workspaceState.customerId,
        report_type: workspaceState.reportType,
        period_key: kongtongCleaningState.periodKey,
      }),
    });
    if (!response.ok) throw await monthlyCleaningResponseError(response);
    const payload = await response.json();
    renderKongtongCleanReview(payload);
    showToast(`${formatCleaningMonth(payload.period_key)}数据清洗结果已确认保存。`);
  } catch (error) {
    setCleaningError(/fetch/i.test(error.message) ? "无法连接本地确认服务，请确认服务正在运行。" : error.message);
    kongtongCleanConfirmButton.disabled = false;
    kongtongCleanConfirmButton.querySelector("span").textContent = "确认保存";
  } finally {
    kongtongCleaningState.isConfirming = false;
    updateKongtongCleaningReadiness();
  }
}

function setCleanWorkflow(stage) {
  const order = ["files", "cleaning", "review", "confirmed"];
  const activeIndex = order.indexOf(stage);
  document.querySelectorAll("[data-clean-step]").forEach((step) => {
    const index = order.indexOf(step.dataset.cleanStep);
    step.classList.toggle("done", index < activeIndex || stage === "confirmed");
    step.classList.toggle("current", index === activeIndex);
  });
}

function resetCleanReview() {
  cleaningState.client = null;
  cleaningState.startDate = null;
  cleaningState.endDate = null;
  cleaningState.status = "empty";
  cleaningState.lastPayload = null;
  document.querySelector("#clean-review-placeholder").hidden = false;
  document.querySelector("#clean-review-results").hidden = true;
  document.querySelector("#kongtong-clean-review-results").hidden = true;
  document.querySelector("#clean-review-badge").textContent = "尚未清洗";
  document.querySelector("#clean-review-badge").dataset.status = "empty";
  setCleanWorkflow("files");
}

function setCleanFile(kind, file) {
  if (!file || cleaningState.isCleaning || cleaningState.isConfirming) return;
  if (!isValidExcel(file)) return setCleaningError("仅支持 XLS / XLSX Excel 文件。");
  if (file.size > 50 * 1024 * 1024) return setCleaningError("单个Excel文件不能超过50 MB。");
  if (cleaningState.status === "confirmed") {
    showToast("重新分析会将本周期恢复为待确认，请完成后重新审核。");
  }
  resetCleanReview();
  setCleaningError();
  cleaningState[kind] = file;
  const zone = document.querySelector(`[data-clean-dropzone="${kind}"]`);
  zone.classList.add("has-file");
  zone.querySelector(".drop-empty").hidden = true;
  zone.querySelector(".file-selected").hidden = false;
  zone.querySelector(".file-name").textContent = file.name;
  zone.querySelector(".file-size").textContent = `${formatSize(file.size)} · 已选择，待清洗`;
  updateCleaningReadiness();
}

function clearCleanFile(kind) {
  if (cleaningState.isCleaning || cleaningState.isConfirming) return;
  resetCleanReview();
  cleaningState[kind] = null;
  const zone = document.querySelector(`[data-clean-dropzone="${kind}"]`);
  zone.classList.remove("has-file");
  zone.querySelector("input").value = "";
  zone.querySelector(".drop-empty").hidden = false;
  zone.querySelector(".file-selected").hidden = true;
  setCleaningError();
  updateCleaningReadiness();
}

function updateCleaningReadiness() {
  if (isKongtongMonthlyCleaningMode()) return updateKongtongCleaningReadiness();
  const selected = CLEAN_REQUIRED_FILES.reduce((count, [kind]) => count + Number(Boolean(cleaningState[kind])), 0);
  const allReady = selected === CLEAN_REQUIRED_FILES.length;
  const monthly = cleanMonthlyUpdate();
  setCleanMonthlyError(monthly.message);
  document.querySelector("#clean-file-readiness").innerHTML = `<span>${selected} / 3</span> 项文件已选择`;
  CLEAN_REQUIRED_FILES.forEach(([kind]) => {
    const complete = Boolean(cleaningState[kind]);
    const item = document.querySelector(`[data-clean-requirement="${kind}"]`);
    item.classList.toggle("done", complete);
    item.querySelector("i").innerHTML = complete ? CHECK_ICON : "";
    item.querySelector("em").textContent = complete ? "已选择" : "待选择";
  });
  const busy = cleaningState.isCleaning || cleaningState.isConfirming || cleaningState.isInitializingHistory;
  cleanStartButton.disabled = !allReady || !monthly.valid || cleaningState.historyRequired || busy;
  const label = cleanStartButton.querySelector("span");
  if (cleaningState.isCleaning) label.textContent = "正在清洗…";
  else if (cleaningState.status === "draft") label.textContent = "重新分析";
  else if (cleaningState.status === "confirmed") label.textContent = "重新分析并复核";
  else if (cleaningState.historyRequired) label.textContent = "请先初始化历史数据";
  else if (allReady && monthly.valid) label.textContent = "开始数据清洗";
  else if (allReady) label.textContent = "请完善月度更新";
  else label.textContent = "请先选择三份文件";
  if (cleaningState.status === "empty") {
    const card = document.querySelector("#clean-status-card");
    card.dataset.status = allReady ? "ready" : "empty";
    document.querySelector("#clean-status-title").textContent = allReady ? "文件已准备" : "等待上传";
    document.querySelector("#clean-status-copy").textContent = allReady ? "可以开始数据清洗" : "请选择三份本期原始数据";
  }
}

function formatRate(value) {
  return value === null || value === undefined ? "—" : `${(Number(value) * 100).toFixed(2)}%`;
}

function formatDuration(seconds) {
  if (seconds === null || seconds === undefined) return "—";
  const total = Math.round(Number(seconds));
  return `${Math.floor(total / 60)}分${String(total % 60).padStart(2, "0")}秒`;
}

function metricCard(label, value) {
  return `<article><span>${label}</span><strong>${value}</strong></article>`;
}

function renderCleanReview(payload) {
  const data = payload.business_data;
  const summary = data.callOverview.summary;
  const within20 = data.answerWithin20Seconds;
  const satisfaction = data.satisfaction;
  const ai = data.aiAutoResolution;
  cleaningState.client = payload.client;
  cleaningState.startDate = payload.report_period.startDate;
  cleaningState.endDate = payload.report_period.endDate;
  cleaningState.status = payload.status;
  cleaningState.lastPayload = payload;
  document.querySelector("#clean-review-placeholder").hidden = true;
  document.querySelector("#clean-review-results").hidden = false;
  document.querySelector("#kongtong-clean-review-results").hidden = true;
  document.querySelector("#clean-review-client").textContent = payload.client;
  document.querySelector("#clean-review-period").textContent = payload.report_period.displayText;
  document.querySelector("#clean-review-confirmed-at").textContent = payload.confirmed_at || "待确认";
  document.querySelector("#clean-call-metrics").innerHTML = [
    ["总呼入电话量", formatNumber(summary.totalInboundCalls)],
    ["总机外线呼入", formatNumber(summary.switchboardExternalInboundCalls)],
    ["400呼入量", formatNumber(summary.inbound400Calls)],
    ["转400服务中心", formatNumber(summary.transferTo400ServiceCenterCalls)],
    ["400服务中心呼入", formatNumber(summary.serviceCenterInboundCalls)],
    ["呼出电话量", formatNumber(summary.outboundCalls)],
    ["呼入整体接通率", formatRate(summary.overallInboundAnswerRate)],
    ["人工接通率", formatRate(summary.manualAnswerRate)],
    ["20秒内接通量", formatNumber(within20.within20SecondsCalls)],
    ["20秒接通率", formatRate(within20.currentRate)],
    ["平均通话时长", formatDuration(summary.averageCallDurationSeconds)],
  ].map(([label, value]) => metricCard(label, value)).join("");
  const positiveRate = satisfaction.responseCount ? satisfaction.positiveCount / satisfaction.responseCount : null;
  document.querySelector("#clean-ai-metrics").innerHTML = [
    ["满意度参评数", formatNumber(satisfaction.responseCount)],
    ["好评数", formatNumber(satisfaction.positiveCount)],
    ["好评率", formatRate(positiveRate)],
    ["AI接入会话数", formatNumber(ai.aiSessions)],
    ["全自动解决会话数", formatNumber(ai.fullyResolvedSessions)],
    ["AI解决率", formatRate(ai.currentRate)],
  ].map(([label, value]) => metricCard(label, value)).join("");
  document.querySelector("#clean-comparison-list").innerHTML = data.callOverview.weekOverWeek.map((item) => {
    const value = item.unit === "rate" ? formatRate(item.previousValue) : item.unit === "seconds" ? formatDuration(item.previousValue) : formatNumber(item.previousValue);
    return `<div><span>${item.label}</span><strong>上期 ${value}</strong></div>`;
  }).concat([
    `<div><span>20秒接通率</span><strong>上期 ${formatRate(within20.previousRate)}</strong></div>`,
    `<div><span>AI解决率</span><strong>上期 ${formatRate(ai.previousRate)}</strong></div>`,
  ]).join("");
  const trend = ai.monthlyTrend || [];
  document.querySelector("#clean-monthly-summary").innerHTML = trend.length
    ? `<strong>${trend.length}个月</strong><p>${trend[0].month} 至 ${trend[trend.length - 1].month}</p><span>最新：${formatRate(trend[trend.length - 1].rate)}</span>`
    : "<p>暂无月度历史</p>";
  const confirmed = payload.status === "confirmed";
  const badge = document.querySelector("#clean-review-badge");
  badge.dataset.status = payload.status;
  badge.textContent = confirmed ? "数据已确认" : "数据待确认";
  document.querySelector("#clean-confirm-title").textContent = confirmed ? "数据已确认" : "数据待确认";
  cleanConfirmButton.disabled = confirmed;
  cleanConfirmButton.querySelector("span").textContent = confirmed ? "已确认" : "确认数据无误";
  const card = document.querySelector("#clean-status-card");
  card.dataset.status = payload.status;
  document.querySelector("#clean-status-title").textContent = confirmed ? "数据已确认" : "等待人工确认";
  document.querySelector("#clean-status-copy").textContent = confirmed ? "本周期数据可供后续模块读取" : "请核对下方关键指标";
  setCleanWorkflow(confirmed ? "confirmed" : "review");
  updateCleaningReadiness();
}

function setCleaningBusy(isBusy) {
  cleaningState.isCleaning = isBusy;
  document.querySelectorAll("#view-data-cleaning input, #view-data-cleaning .remove-file").forEach((element) => { element.disabled = isBusy; });
  cleanStartButton.classList.toggle("loading", isBusy);
  if (isBusy) {
    document.querySelector("#clean-status-card").dataset.status = "cleaning";
    document.querySelector("#clean-status-title").textContent = "正在清洗";
    document.querySelector("#clean-status-copy").textContent = "正在按已确认规则计算并保存草稿";
    setCleanWorkflow("cleaning");
  }
  updateCleaningReadiness();
}

async function runDataCleaning() {
  if (isKongtongMonthlyCleaningMode()) return runKongtongDataCleaning();
  if (cleaningState.isCleaning || cleaningState.isConfirming) return;
  const missing = CLEAN_REQUIRED_FILES.filter(([kind]) => !cleaningState[kind]);
  if (missing.length) return setCleaningError(`请先选择${missing.map(([, label]) => label).join("、")}。`);
  const monthly = cleanMonthlyUpdate();
  if (!monthly.valid) return setCleaningError(monthly.message);
  setCleaningError();
  setCleaningBusy(true);
  const formData = new FormData();
  formData.append("call_detail_file", cleaningState.callDetail);
  formData.append("service_ai_file", cleaningState.serviceAi);
  formData.append("ai_statistics_file", cleaningState.aiStatistics);
  if (monthly.month && monthly.rate) {
    formData.append("monthly_ai_month", monthly.month);
    formData.append("monthly_ai_resolution_rate", monthly.rate);
  }
  try {
    const response = await fetch("/api/v1/report-cycle/clean", { method: "POST", body: formData });
    if (!response.ok) {
      let problem = null;
      try { problem = await response.json(); } catch (_) { /* Use the stable fallback below. */ }
      const error = new Error(problem?.detail?.message || "数据清洗未完成，请检查文件后重试。");
      error.code = problem?.detail?.code || "";
      throw error;
    }
    cleaningState.historyRequired = false;
    document.querySelector("#history-initialization").hidden = true;
    renderCleanReview(await response.json());
    showToast("数据清洗完成，请核对关键指标后确认。");
  } catch (error) {
    resetCleanReview();
    cleaningState.status = error.code === "HISTORY_REQUIRED" ? "history-required" : "error";
    document.querySelector("#clean-status-card").dataset.status = "error";
    document.querySelector("#clean-status-title").textContent = error.code === "HISTORY_REQUIRED" ? "需要初始化历史数据" : "清洗失败";
    document.querySelector("#clean-status-copy").textContent = error.code === "HISTORY_REQUIRED" ? "三份本期文件已保留，请完成下方一次性初始化" : "请根据错误提示检查源文件";
    if (error.code === "HISTORY_REQUIRED") showHistoryInitializationRequired();
    setCleaningError(/fetch/i.test(error.message) ? "无法连接本地清洗服务，请确认服务正在运行。" : error.message);
  } finally {
    setCleaningBusy(false);
  }
}

async function confirmCleanData() {
  if (isKongtongMonthlyCleaningMode()) return confirmKongtongCleanData();
  if (cleaningState.status !== "draft" || cleaningState.isConfirming) return;
  cleaningState.isConfirming = true;
  cleanConfirmButton.disabled = true;
  cleanConfirmButton.querySelector("span").textContent = "正在确认…";
  setCleaningError();
  try {
    const response = await fetch("/api/v1/report-cycle/confirm", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ client: cleaningState.client, start_date: cleaningState.startDate, end_date: cleaningState.endDate }),
    });
    if (!response.ok) throw new Error(await responseMessage(response));
    renderCleanReview(await response.json());
    showToast("本周期数据已确认，可供后续模块读取。");
  } catch (error) {
    setCleaningError(/fetch/i.test(error.message) ? "无法连接本地确认服务，请确认服务正在运行。" : error.message);
    cleanConfirmButton.disabled = false;
    cleanConfirmButton.querySelector("span").textContent = "确认数据无误";
  } finally {
    cleaningState.isConfirming = false;
    updateCleaningReadiness();
  }
}

const REPORT_MODULES = [
  ["cleanedData", "cleaned_data_status", "数据清洗", "data-cleaning"],
  ["hotIntent", "hot_intent_status", "热门意图分析", "hot-intent"],
  ["unknownIssue", "unknown_issue_status", "未知问题分析", "unknown-issue"],
];

const MONTHLY_REPORT_MODULES = [
  ["dataCleaning", "数据清洗"],
  ["hotIntent", "热门意图分析"],
  ["unknownIssue", "未知问题分析"],
];

function formatMonthlyReportPeriod(periodKey) {
  const match = /^(\d{4})-(\d{2})$/.exec(periodKey || "");
  return match ? `${match[1]}年${match[2]}月` : "请选择月份";
}

function previousMonthKey(periodKey) {
  const match = /^(\d{4})-(\d{2})$/.exec(periodKey || "");
  if (!match) return "—";
  const value = new Date(Number(match[1]), Number(match[2]) - 2, 1);
  return `${value.getFullYear()}-${String(value.getMonth() + 1).padStart(2, "0")}`;
}

function monthlyReportStatusLabel(name, status) {
  if (status === "confirmed") return "✓ 已确认";
  if (status === "draft") return "● 待确认";
  if (status === "error") return "! 读取异常";
  if (status === "loading") return "正在读取状态";
  return name === "unknownIssue" ? "○ 未完成" : "○ 未开始";
}

function monthlyReportStatusDetail(name, moduleState) {
  if (moduleState.detail) return moduleState.detail;
  if (moduleState.status === "missing") {
    return name === "unknownIssue" ? "未知问题分析尚未完成" : "该月份尚未完成";
  }
  if (moduleState.status === "error") return "读取失败，请重新选择月份或检查服务";
  return formatMonthlyReportTimestamp(moduleState.updatedAt);
}

function formatMonthlyReportTimestamp(value) {
  if (!value) return "更新时间：—";
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? `更新时间：${value}`
    : `更新时间：${parsed.toLocaleString("zh-CN", { hour12: false })}`;
}

function renderMonthlyReportReadiness() {
  const hasPeriod = Boolean(monthlyReportState.periodKey);
  document.querySelector("#monthly-report-period-display").textContent = formatMonthlyReportPeriod(monthlyReportState.periodKey);
  document.querySelector("#monthly-report-previous-period").textContent = previousMonthKey(monthlyReportState.periodKey);
  let allConfirmed = hasPeriod;
  MONTHLY_REPORT_MODULES.forEach(([name]) => {
    const moduleState = monthlyReportState.modules[name];
    const item = document.querySelector(`[data-monthly-report-module="${name}"]`);
    item.dataset.status = moduleState.status;
    item.querySelector(".status-label").textContent = monthlyReportStatusLabel(name, moduleState.status);
    item.querySelector(".status-time").textContent = monthlyReportStatusDetail(name, moduleState);
    item.querySelector("button").hidden = moduleState.status === "confirmed";
    if (moduleState.status !== "confirmed") allConfirmed = false;
  });
  renderMonthlyReportTemplate();
  const message = document.querySelector("#monthly-report-ready-message");
  message.dataset.status = allConfirmed ? "ready" : (hasPeriod ? "blocked" : "empty");
  message.textContent = allConfirmed
    ? "月报数据已准备完成，可以进入生成阶段。"
    : hasPeriod ? monthlyReportBlockingHint() : "请选择报告月份。";
  document.querySelector("#monthly-report-generate-hint").textContent = allConfirmed
    ? "全部月报数据模块均已确认。"
    : monthlyReportBlockingHint();
  const readyToGenerate = allConfirmed && Boolean(monthlyReportState.template?.validated);
  monthlyReportGenerateButton.disabled = !readyToGenerate || monthlyReportState.isGenerating;
  monthlyReportGenerateButton.querySelector("span").textContent = monthlyReportState.isGenerating
    ? "正在生成月报…"
    : readyToGenerate
      ? (monthlyReportState.generation ? "重新生成月报" : "生成月报")
      : "等待数据准备完成";
  const generated = Boolean(monthlyReportState.generation);
  monthlyReportPreviewButton.hidden = !generated;
  monthlyReportDownloadButton.hidden = !generated;
  renderMonthlyReportSteps(readyToGenerate, generated);
}

function monthlyReportBlockingHint() {
  const missing = MONTHLY_REPORT_MODULES
    .filter(([name]) => monthlyReportState.modules[name].status !== "confirmed")
    .map(([name, label]) => {
      const moduleState = monthlyReportState.modules[name];
      return `${label}（${monthlyReportStatusLabel(name, moduleState.status)}）`;
    });
  if (monthlyReportState.template && !monthlyReportState.template.validated) {
    missing.push("上月报告母版");
  }
  return missing.length
    ? `请先完成：${missing.join("、")}。`
    : "请先完成并确认全部月报数据模块。";
}

function renderMonthlyReportSteps(readyToGenerate, generated) {
  const steps = document.querySelectorAll(".monthly-report-flow [data-step-status]");
  const statuses = generated
    ? ["active", "active", "active", "active", "active"]
    : readyToGenerate
      ? ["active", "active", "active", "pending", "pending"]
      : ["active", "active", "pending", "pending", "pending"];
  steps.forEach((step, index) => {
    if (statuses[index]) step.dataset.stepStatus = statuses[index];
  });
}

function renderMonthlyReportTemplate() {
  const state = document.querySelector("#monthly-report-template-state");
  const copy = document.querySelector("#monthly-report-template-copy");
  const template = monthlyReportState.template;
  if (!monthlyReportState.periodKey || !template) {
    state.textContent = "未读取";
    copy.textContent = "选择报告月份后自动检查该客户的上月最终HTML母版。";
    return;
  }
  if (template.validated) {
    state.textContent = "已就绪";
    copy.textContent = `已读取 ${template.expected_file_name}（${template.template_period_label}），生成时仅替换本月数据。`;
    return;
  }
  if (template.exists) {
    state.textContent = "结构校验失败";
    copy.textContent = template.validation_error || "母版文件结构不完整，请重新上传上月最终HTML。";
    return;
  }
  state.textContent = "未找到";
  copy.textContent = `未找到 ${template.expected_file_name}，请上传 ${template.template_period_label} 的最终月报HTML作为母版。`;
}

async function readMonthlyDataCleaningStatus(periodKey) {
  const response = await fetch(`/api/v1/monthly-data-cleaning/${encodeURIComponent(workspaceState.customerId)}/monthly/${encodeURIComponent(periodKey)}`);
  if (response.status === 404) {
    return { status: "missing", updatedAt: null, detail: "该月份尚未完成数据清洗" };
  }
  if (!response.ok) throw new Error(await responseMessage(response));
  const payload = await response.json();
  return {
    status: payload.status || "missing",
    updatedAt: payload.updated_at || payload.confirmed_at || null,
    detail: "",
  };
}

async function readMonthlyHotIntentStatus(periodKey) {
  const response = await fetch(`/api/v1/hot-intent/monthly-cycle/${encodeURIComponent(workspaceState.customerId)}/${encodeURIComponent(periodKey)}`);
  if (!response.ok) throw new Error(await responseMessage(response));
  const payload = await response.json();
  return {
    status: payload.cycle_binding?.status || payload.status || "missing",
    updatedAt: payload.cycle_binding?.confirmed_at || payload.confirmed_at || null,
    detail: "",
  };
}

async function readMonthlyUnknownIssueStatus(periodKey) {
  const response = await fetch(`/api/v1/monthly-unknown-issue/${encodeURIComponent(workspaceState.customerId)}/${encodeURIComponent(periodKey)}`);
  if (!response.ok) throw new Error(await kongtongUnknownResponseMessage(response));
  const payload = await response.json();
  const finalStatus = payload.final_status || "missing";
  const stageAStatus = payload.stage_a_status || "missing";
  const sourceSuffix = payload.final_source === "excel_import" ? "（Excel导入）" : "";
  let detail;
  if (finalStatus === "confirmed") {
    detail = payload.final_source === "excel_import"
      ? "Excel导入结果已确认"
      : "AI分析最终结果已确认";
  } else if (finalStatus === "draft") {
    detail = `最终结果待确认${sourceSuffix}`;
  } else if (stageAStatus === "confirmed") {
    detail = "Stage A 已确认，最终结果未完成";
  } else if (stageAStatus === "draft") {
    detail = "Stage A 待确认，最终结果未完成";
  } else {
    detail = "Stage A 与最终结果均未完成";
  }
  return {
    status: finalStatus,
    updatedAt: payload.final_confirmed_at || null,
    detail,
  };
}

async function readMonthlyReportTemplateStatus(periodKey) {
  const response = await fetch(`/api/v1/monthly-report/template/${encodeURIComponent(workspaceState.customerId)}/${encodeURIComponent(periodKey)}`);
  if (!response.ok) throw new Error(await responseMessage(response));
  const payload = await response.json();
  return payload.template || null;
}

function monthlyReportContextMatches(customerIdSnapshot, periodKey) {
  return customerIdSnapshot === workspaceState.customerId
    && periodKey === monthlyReportState.periodKey;
}

async function loadMonthlyReportDependencies() {
  const periodKey = monthlyReportState.periodKey;
  if (!periodKey || !isKongtongMonthlyReportMode()) return;
  const customerIdSnapshot = workspaceState.customerId;
  const requestSequence = ++monthlyReportState.requestSequence;
  monthlyReportState.modules.dataCleaning = { status: "loading", updatedAt: null, detail: "" };
  monthlyReportState.modules.hotIntent = { status: "loading", updatedAt: null, detail: "" };
  monthlyReportState.modules.unknownIssue = { status: "loading", updatedAt: null, detail: "" };
  renderMonthlyReportReadiness();
  const results = await Promise.allSettled([
    readMonthlyDataCleaningStatus(periodKey),
    readMonthlyHotIntentStatus(periodKey),
    readMonthlyUnknownIssueStatus(periodKey),
    readMonthlyReportTemplateStatus(periodKey),
  ]);
  // A late response for another customer/month must never overwrite this page.
  if (requestSequence !== monthlyReportState.requestSequence
    || !monthlyReportContextMatches(customerIdSnapshot, periodKey)) return;
  const names = ["dataCleaning", "hotIntent", "unknownIssue"];
  names.forEach((name, index) => {
    monthlyReportState.modules[name] = results[index].status === "fulfilled"
      ? results[index].value
      : { status: "error", updatedAt: null, detail: "" };
  });
  monthlyReportState.template = results[3].status === "fulfilled" ? results[3].value : null;
  monthlyReportState.generation = null;
  renderMonthlyReportReadiness();
}

function selectMonthlyReportPeriod(periodKey) {
  monthlyReportState.periodKey = periodKey;
  monthlyReportState.modules = {
    dataCleaning: { status: "missing", updatedAt: null, detail: "" },
    hotIntent: { status: "missing", updatedAt: null, detail: "" },
    unknownIssue: { status: "missing", updatedAt: null, detail: "" },
  };
  monthlyReportState.template = null;
  monthlyReportState.generation = null;
  rememberMonthlyPeriod(workspaceState.customerId, periodKey);
  renderMonthlyReportReadiness();
  if (periodKey) loadMonthlyReportDependencies();
}

async function loadAvailableMonthlyPeriods() {
  const customerIdSnapshot = workspaceState.customerId;
  let periods = [];
  try {
    const response = await fetch(`/api/v1/monthly-report/periods?customer_id=${encodeURIComponent(customerIdSnapshot)}`);
    if (!response.ok) throw new Error(await responseMessage(response));
    const payload = await response.json();
    periods = payload.periods || [];
  } catch (_) {
    return "";
  }
  if (customerIdSnapshot !== workspaceState.customerId) return "";
  const remembered = rememberedMonthlyPeriod(customerIdSnapshot);
  if (remembered) return remembered;
  return periods.length ? periods[0].period_key : "";
}

function resetMonthlyReportState() {
  monthlyReportState.requestSequence += 1;
  monthlyReportState.periodKey = "";
  monthlyReportState.modules = {
    dataCleaning: { status: "missing", updatedAt: null, detail: "" },
    hotIntent: { status: "missing", updatedAt: null, detail: "" },
    unknownIssue: { status: "missing", updatedAt: null, detail: "" },
  };
  monthlyReportState.template = null;
  monthlyReportState.generation = null;
  monthlyReportState.masterFile = null;
  if (monthlyReportPeriodKey) monthlyReportPeriodKey.value = "";
  if (monthlyReportMasterName) monthlyReportMasterName.textContent = "未选择文件";
  renderMonthlyReportReadiness();
}

async function ensureMonthlyReportPeriod() {
  if (monthlyReportState.periodKey) {
    monthlyReportPeriodKey.value = monthlyReportState.periodKey;
    loadMonthlyReportDependencies();
    return;
  }
  const periodKey = await loadAvailableMonthlyPeriods();
  if (!isKongtongMonthlyReportMode()) return;
  if (periodKey) {
    monthlyReportPeriodKey.value = periodKey;
    selectMonthlyReportPeriod(periodKey);
    return;
  }
  renderMonthlyReportReadiness();
}

function setMonthlyReportGenerationMessage(message, statusName = "empty") {
  const element = document.querySelector("#monthly-report-generation-message");
  element.hidden = !message;
  element.dataset.status = statusName;
  element.textContent = message || "";
}

async function generateMonthlyReport() {
  if (!isKongtongMonthlyReportMode() || monthlyReportState.isGenerating) return;
  const periodKey = monthlyReportState.periodKey;
  if (!periodKey) {
    showToast("请先选择报告月份。");
    return;
  }
  const customerIdSnapshot = workspaceState.customerId;
  monthlyReportState.isGenerating = true;
  renderMonthlyReportReadiness();
  setMonthlyReportGenerationMessage("正在生成月报：仅读取已确认的正式结果，不会重新运行前置分析。");
  try {
    const response = await fetch("/api/v1/monthly-report/generate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ customer_id: customerIdSnapshot, period_key: periodKey }),
    });
    if (!response.ok) throw new Error(await responseMessage(response));
    const payload = await response.json();
    if (!monthlyReportContextMatches(customerIdSnapshot, periodKey)) return;
    monthlyReportState.generation = payload;
    setMonthlyReportGenerationMessage(
      `已生成 ${payload.output_file_name}（母版：${payload.template_month}）；`
      + `本期未覆盖问题 ${payload.summary?.unknown_issue_count ?? 0} 条，`
      + `热门意图 ${payload.summary?.hot_intent_valid_count ?? 0} 项。`,
      "ready",
    );
    showToast("月报已生成，可预览或下载HTML。");
  } catch (error) {
    if (monthlyReportContextMatches(customerIdSnapshot, periodKey)) {
      setMonthlyReportGenerationMessage(error.message, "blocked");
    }
  } finally {
    monthlyReportState.isGenerating = false;
    renderMonthlyReportReadiness();
  }
}

function monthlyReportFileUrl(kind) {
  return `/api/v1/monthly-report/${kind}/${encodeURIComponent(workspaceState.customerId)}`
    + `/${encodeURIComponent(monthlyReportState.periodKey)}`;
}

function previewMonthlyReport() {
  if (!monthlyReportState.generation) return;
  window.open(monthlyReportFileUrl("open"), "_blank", "noopener");
}

function downloadGeneratedMonthlyReport() {
  if (!monthlyReportState.generation) return;
  const link = document.createElement("a");
  link.href = monthlyReportFileUrl("download");
  link.rel = "noopener";
  document.body.appendChild(link);
  link.click();
  link.remove();
}

function setMonthlyReportMasterFile(file) {
  monthlyReportState.masterFile = file || null;
  monthlyReportMasterName.textContent = file ? file.name : "未选择文件";
}

async function uploadMonthlyReportMaster() {
  if (!isKongtongMonthlyReportMode() || monthlyReportState.isUploadingMaster) return;
  const periodKey = monthlyReportState.periodKey;
  if (!periodKey) {
    showToast("请先选择报告月份。");
    return;
  }
  if (!monthlyReportState.masterFile) {
    showToast("请先选择上月最终HTML母版文件。");
    return;
  }
  const customerIdSnapshot = workspaceState.customerId;
  monthlyReportState.isUploadingMaster = true;
  monthlyReportMasterUpload.disabled = true;
  const formData = new FormData();
  formData.append("customer_id", customerIdSnapshot);
  formData.append("period_key", periodKey);
  formData.append("master_file", monthlyReportState.masterFile);
  try {
    const response = await fetch("/api/v1/monthly-report/template", {
      method: "POST",
      body: formData,
    });
    if (!response.ok) throw new Error(await responseMessage(response));
    const payload = await response.json();
    if (!monthlyReportContextMatches(customerIdSnapshot, periodKey)) return;
    monthlyReportState.template = payload.template;
    setMonthlyReportMasterFile(null);
    if (monthlyReportMasterFile) monthlyReportMasterFile.value = "";
    renderMonthlyReportReadiness();
    showToast("上月母版已保存并通过结构校验。");
  } catch (error) {
    showToast(error.message);
  } finally {
    monthlyReportState.isUploadingMaster = false;
    monthlyReportMasterUpload.disabled = false;
  }
}

async function exportKongtongCleaningResult() {
  const periodKey = kongtongCleaningState.periodKey;
  if (!periodKey) {
    showToast("请先选择报告月份。");
    return;
  }
  const url = `/api/v1/monthly-data-cleaning/export/${encodeURIComponent(workspaceState.customerId)}`
    + `/monthly/${encodeURIComponent(periodKey)}`;
  try {
    const response = await fetch(url);
    if (!response.ok) throw new Error(await monthlyCleaningResponseError(response));
    const blob = await response.blob();
    const disposition = response.headers.get("content-disposition") || "";
    const match = /filename\*?=(?:UTF-8'')?"?([^;"]+)"?/i.exec(disposition);
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = match ? decodeURIComponent(match[1]) : `崆峒胜境数据清洗结果_${periodKey}.xlsx`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(link.href);
    showToast("已导出完整清洗结果Excel。");
  } catch (error) {
    showToast(error.message);
  }
}

function setKongtongUnknownFinalFile(file) {
  kongtongUnknownState.finalFile = file || null;
  kongtongUnknownFinalFileName.textContent = file ? file.name : "未选择文件";
}

function setKongtongUnknownImportNote(message, statusName = "") {
  kongtongUnknownImportNote.dataset.status = statusName;
  kongtongUnknownImportNote.textContent = message
    || "工作表需为「知识库未覆盖问题」，字段：序号、分类、游客自然问法、回复答案（回复答案须为空）。";
}

async function importKongtongFinalExcel() {
  if (!isKongtongMonthlyUnknownIssueMode() || kongtongUnknownState.isImporting) return;
  const periodKey = kongtongUnknownState.periodKey;
  if (!periodKey) {
    setKongtongUnknownImportNote("请先选择报告月份。", "error");
    return;
  }
  if (!kongtongUnknownState.finalFile) {
    setKongtongUnknownImportNote("请先选择最终结果Excel文件。", "error");
    return;
  }
  const customerIdSnapshot = workspaceState.customerId;
  kongtongUnknownState.isImporting = true;
  kongtongUnknownFinalImportButton.disabled = true;
  setKongtongUnknownImportNote("正在导入并校验Excel，此过程不调用AI…");
  const formData = new FormData();
  formData.append("customer_id", customerIdSnapshot);
  formData.append("period_key", periodKey);
  formData.append("final_result_file", kongtongUnknownState.finalFile);
  try {
    const response = await fetch("/api/v1/monthly-unknown-issue/final/excel/import", {
      method: "POST",
      body: formData,
    });
    if (!response.ok) throw new Error(await kongtongUnknownResponseMessage(response));
    const payload = await response.json();
    if (customerIdSnapshot !== workspaceState.customerId
      || periodKey !== kongtongUnknownState.periodKey) return;
    kongtongUnknownState.finalStatus = payload.final_status;
    kongtongUnknownState.final = payload;
    renderKongtongUnknownResults();
    updateKongtongUnknownReadiness();
    updateKongtongUnknownStatusCard();
    setKongtongUnknownImportNote(
      `已导入 ${payload.item_count} 条未覆盖问题（来源：Excel导入）。请核对下方预览后点击“确认最终结果”。`,
      "ok",
    );
    hideKongtongUnknownError();
    showToast("Excel导入完成，请核对预览并确认最终结果。");
  } catch (error) {
    setKongtongUnknownImportNote(error.message, "error");
  } finally {
    kongtongUnknownState.isImporting = false;
    kongtongUnknownFinalImportButton.disabled = false;
  }
}

function reportCycleOptionLabel(cycle) {
  return `${cycle.client}｜${cycle.display_text}`;
}

function reportModuleHint(label, status) {
  if (status === "draft") return `请先完成并确认本周期的${label}。`;
  return `请先完成本周期的${label}。`;
}

function renderReportCycleReadiness() {
  const cycle = reportState.selectedCycle;
  document.querySelector("#report-cycle-client").textContent = cycle?.client || "—";
  document.querySelector("#report-cycle-period").textContent = cycle?.display_text || "—";
  document.querySelector("#report-cycle-selection").dataset.status = cycle ? "selected" : "empty";
  let firstIncomplete = null;
  REPORT_MODULES.forEach(([name, field, label]) => {
    const item = document.querySelector(`[data-report-module="${name}"]`);
    const status = cycle?.[field] || "missing";
    item.dataset.status = status;
    item.querySelector("small").textContent = status === "confirmed" ? "✓ 已确认"
      : status === "draft" ? "● 待确认" : "○ 未完成";
    item.querySelector("button").hidden = status === "confirmed";
    if (!firstIncomplete && status !== "confirmed") firstIncomplete = { label, status };
  });
  const knowledgeStatus = cycle?.knowledge_base_status || "missing";
  reportKnowledgeSnapshot.dataset.status = cycle ? knowledgeStatus : "missing";
  document.querySelector("#report-knowledge-snapshot-copy").textContent = cycle
    ? (cycle.knowledge_base_message || "尚未找到可用知识库快照。")
    : "选择报告周期后读取已保存版本。";
  reportKnowledgeSnapshotButton.disabled = !cycle || reportState.isGenerating;
  const ready = Boolean(cycle) && !firstIncomplete && knowledgeStatus === "confirmed";
  const message = document.querySelector("#report-cycle-ready-message");
  message.dataset.status = ready ? "ready" : (cycle ? "blocked" : "empty");
  message.textContent = ready
    ? "周报数据已准备完成，可以生成周报。"
    : cycle
      ? firstIncomplete
        ? reportModuleHint(firstIncomplete.label, firstIncomplete.status)
        : "请先上传一次完整的AI知识库Excel并保存快照。"
      : "请选择一个报告周期。";
  reportCycleGenerateButton.disabled = !ready || reportState.isGenerating;
  const label = reportCycleGenerateButton.querySelector("span");
  if (reportState.isGenerating) label.textContent = "正在生成周报…";
  else if (ready) label.textContent = reportState.reportId ? "重新生成周报" : "生成周报";
  else label.textContent = "等待数据准备完成";
}

async function uploadKnowledgeBaseSnapshot(file) {
  const cycle = reportState.selectedCycle;
  if (!cycle || !file || reportState.isGenerating) return;
  if (!isValidExcel(file)) {
    showReportError("仅支持 XLS / XLSX Excel 文件。");
    return;
  }
  if (file.size > 50 * 1024 * 1024) {
    showReportError("知识库Excel不能超过50 MB。");
    return;
  }
  hideReportError();
  reportKnowledgeSnapshotButton.disabled = true;
  reportKnowledgeSnapshotButton.querySelector("span").textContent = "正在保存知识库…";
  const formData = new FormData();
  formData.append("client", cycle.client);
  formData.append("start_date", cycle.start_date);
  formData.append("end_date", cycle.end_date);
  formData.append("knowledge_base_file", file);
  try {
    const response = await fetch("/api/v1/weekly-report/knowledge-base/upload", {
      method: "POST",
      body: formData,
    });
    if (!response.ok) throw new Error(await responseMessage(response));
    const payload = await response.json();
    cycle.knowledge_base_status = "confirmed";
    cycle.knowledge_base_message = payload.message;
    cycle.knowledge_base_snapshot_id = payload.snapshot_id;
    cycle.knowledge_base_item_count = payload.item_count;
    resetReportResult();
    renderReportCycleReadiness();
    showToast(`知识库快照已保存，共${formatNumber(payload.item_count)}条。`);
  } catch (error) {
    showReportError(/fetch/i.test(error.message) ? "无法连接本地知识库服务，请确认服务正在运行。" : error.message);
  } finally {
    reportKnowledgeSnapshotFile.value = "";
    reportKnowledgeSnapshotButton.querySelector("span").textContent = "上传知识库Excel";
    reportKnowledgeSnapshotButton.disabled = !reportState.selectedCycle || reportState.isGenerating;
  }
}

function selectReportCycle(value) {
  reportState.selectedCycle = reportState.cycles.find((cycle) => cycleKey(cycle) === value) || null;
  resetReportResult();
  hideReportError();
  renderReportCycleReadiness();
}

async function loadReportCycles() {
  reportCycleSelect.disabled = true;
  reportCycleSelect.innerHTML = '<option value="">正在读取报告周期…</option>';
  try {
    const response = await fetch("/api/v1/weekly-report/report-cycles");
    if (!response.ok) throw new Error(await responseMessage(response));
    const payload = await response.json();
    reportState.cycles = payload.cycles || [];
    reportState.cyclesLoaded = true;
    reportCycleSelect.replaceChildren();
    if (!reportState.cycles.length) {
      reportCycleSelect.appendChild(new Option("暂无可用报告周期", ""));
      selectReportCycle("");
      return;
    }
    reportState.cycles.forEach((cycle) => reportCycleSelect.appendChild(
      new Option(reportCycleOptionLabel(cycle), cycleKey(cycle)),
    ));
    reportCycleSelect.value = cycleKey(reportState.cycles[0]);
    selectReportCycle(reportCycleSelect.value);
  } catch (error) {
    reportState.cyclesLoaded = false;
    reportCycleSelect.innerHTML = '<option value="">周期读取失败</option>';
    showReportError(/fetch/i.test(error.message) ? "无法读取报告周期，请确认服务正在运行。" : error.message);
    renderReportCycleReadiness();
  } finally {
    reportCycleSelect.disabled = false;
  }
}

async function goToReportModule(viewName) {
  const cycle = reportState.selectedCycle;
  navigate(viewName);
  if (!cycle) return;
  const value = cycleKey(cycle);
  if (viewName === "hot-intent" && state.cyclesLoaded && state.cycles.some((item) => cycleKey(item) === value)) {
    hotIntentCycleSelect.value = value;
    await selectHotIntentCycle(value);
  }
  if (viewName === "unknown-issue" && unknownState.cyclesLoaded && unknownState.cycles.some((item) => cycleKey(item) === value)) {
    unknownCycleSelect.value = value;
    await selectUnknownCycle(value);
  }
}

function hideReportError() {
  reportGenerationError.hidden = true;
  reportGenerationError.textContent = "";
}

function resetReportResult() {
  reportState.reportId = null;
  reportState.openUrl = null;
  reportState.downloadUrl = null;
  reportState.downloadName = null;
  reportState.aiReadDownloadUrl = null;
  reportState.aiReadDownloadName = null;
  reportOpenButton.disabled = true;
  reportDownloadButton.disabled = true;
  reportAiReadDownloadButton.disabled = true;
  reportAiReadAction.hidden = true;
  reportGenerationResults.hidden = true;
  reportResultPlaceholder.hidden = false;
  reportResultPlaceholder.classList.remove("analyzing");
  document.querySelector("#report-empty-title").textContent = "等待生成周报";
  document.querySelector("#report-empty-copy").textContent = "选择报告周期并确认三个模块均已完成后，点击“生成周报”。";
  document.querySelector("#report-result-description").textContent = "生成完成后可直接打开或下载HTML周报";
  document.querySelector("#report-result-client").textContent = "—";
}

function setReportFile(kind, file) {
  if (!file || reportState.isGenerating) return;
  if (!isValidExcel(file)) {
    showReportError("仅支持 XLS / XLSX Excel 文件。");
    return;
  }
  if (file.size > 50 * 1024 * 1024) {
    showReportError("单个Excel文件不能超过50 MB。");
    return;
  }

  resetReportResult();
  hideReportError();
  reportState[kind] = file;
  const zone = document.querySelector(`[data-report-dropzone="${kind}"]`);
  zone.classList.add("has-file");
  zone.querySelector(".drop-empty").hidden = true;
  zone.querySelector(".file-selected").hidden = false;
  zone.querySelector(".file-name").textContent = file.name;
  zone.querySelector(".file-size").textContent = `${formatSize(file.size)} · 已选择，待生成`;
  updateReportReadiness();
}

function clearReportFile(kind) {
  if (reportState.isGenerating) return;
  resetReportResult();
  hideReportError();
  reportState[kind] = null;
  const zone = document.querySelector(`[data-report-dropzone="${kind}"]`);
  zone.classList.remove("has-file");
  zone.querySelector("input").value = "";
  zone.querySelector(".drop-empty").hidden = false;
  zone.querySelector(".file-selected").hidden = true;
  updateReportReadiness();
}

function setReportRequirement(name, complete) {
  const item = document.querySelector(`[data-report-requirement="${name}"]`);
  item.classList.toggle("done", complete);
  item.querySelector("i").innerHTML = complete ? CHECK_ICON : "";
  item.querySelector("em").textContent = complete ? (name === "rules" ? "已配置" : "已选择") : "待选择";
}

function updateReportReadiness() {
  const selectedCount = REPORT_REQUIRED_FILES.reduce(
    (count, [kind]) => count + Number(Boolean(reportState[kind])),
    0,
  );
  const percent = Math.round(((selectedCount + 1) / (REPORT_REQUIRED_FILES.length + 1)) * 100);
  const allReady = selectedCount === REPORT_REQUIRED_FILES.length;

  document.querySelector("#report-file-readiness").innerHTML = `<span>${selectedCount} / ${REPORT_REQUIRED_FILES.length}</span> 项文件已选择`;
  document.querySelector("#report-score-value").textContent = String(percent);
  document.querySelector("#report-score-ring").style.background = `conic-gradient(var(--blue) 0 ${percent}%, #e2e8f0 ${percent}% 100%)`;
  document.querySelector("#report-readiness-title").textContent = allReady ? "文件已准备，可以生成周报" : "规则与模板已就绪";
  document.querySelector("#report-readiness-copy").textContent = allReady ? "六份必需数据文件均已选择" : "请补充六份必需数据文件";
  REPORT_REQUIRED_FILES.forEach(([kind]) => setReportRequirement(kind, Boolean(reportState[kind])));
  setReportRequirement("rules", true);

  reportGenerateButton.disabled = !allReady || reportState.isGenerating;
  const label = reportGenerateButton.querySelector("span");
  if (reportState.isGenerating) label.textContent = "正在生成…";
  else if (reportState.reportId) label.textContent = "重新生成";
  else if (allReady) label.textContent = "生成周报";
  else label.textContent = "请先选择六份文件";
}

function setReportGenerating(isGenerating) {
  reportState.isGenerating = isGenerating;
  reportCycleSelect.disabled = isGenerating;
  reportKnowledgeSnapshotButton.disabled = isGenerating || !reportState.selectedCycle;
  reportKnowledgeSnapshotFile.disabled = isGenerating;
  reportCycleGenerateButton.setAttribute("aria-busy", String(isGenerating));
  reportCycleGenerateButton.classList.toggle("loading", isGenerating);
  reportGenerateButton.setAttribute("aria-busy", String(isGenerating));
  reportGenerateButton.classList.toggle("loading", isGenerating);
  document.querySelectorAll("#view-weekly-report .report-dropzone input, #view-weekly-report .remove-file, #report-new-questions").forEach((element) => {
    element.disabled = isGenerating;
  });
  updateReportReadiness();
  renderReportCycleReadiness();
}

function renderReportResult(payload) {
  reportResultPlaceholder.hidden = true;
  reportResultPlaceholder.classList.remove("analyzing");
  reportGenerationResults.hidden = false;
  reportOpenButton.disabled = false;
  reportDownloadButton.disabled = false;
  reportAiReadDownloadButton.disabled = !payload.ai_read_download_url;
  reportAiReadAction.hidden = !payload.ai_read_download_url;
  document.querySelector("#report-status").textContent = payload.message || "生成完成";
  document.querySelector("#report-result-client").textContent = payload.client || reportState.selectedCycle?.client || "—";
  document.querySelector("#report-period").textContent = payload.report_period.display_text;
  document.querySelector("#report-result-description").textContent = `生成完成 · ${payload.report_period.display_text}`;
}

async function runCycleReportGeneration() {
  if (reportState.isGenerating || !reportState.selectedCycle) return;
  const incomplete = REPORT_MODULES.find(([, field]) => reportState.selectedCycle[field] !== "confirmed");
  if (incomplete) {
    showReportError(reportModuleHint(incomplete[2], reportState.selectedCycle[incomplete[1]]));
    return;
  }
  if (reportState.selectedCycle.knowledge_base_status !== "confirmed") {
    showReportError("请先上传并保存本周期使用的AI知识库Excel。");
    return;
  }
  hideReportError();
  resetReportResult();
  setReportGenerating(true);
  reportResultPlaceholder.classList.add("analyzing");
  document.querySelector("#report-empty-title").textContent = "正在生成周报";
  document.querySelector("#report-empty-copy").textContent = "正在读取三个已确认模块并生成HTML，请稍候…";
  document.querySelector("#report-result-description").textContent = "正在汇总本报告周期的确认数据";
  const cycle = reportState.selectedCycle;
  try {
    const response = await fetch("/api/v1/weekly-report/generate-from-cycle", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        client: cycle.client,
        start_date: cycle.start_date,
        end_date: cycle.end_date,
      }),
    });
    if (!response.ok) throw new Error(await responseMessage(response));
    const payload = await response.json();
    reportState.reportId = payload.report_id;
    reportState.openUrl = payload.open_url;
    reportState.downloadUrl = payload.download_url;
    reportState.downloadName = payload.file_name;
    renderReportResult(payload);
    showToast("周报生成完成，可以打开或下载HTML。");
  } catch (error) {
    const message = /fetch/i.test(error.message) ? "无法连接本地生成服务，请确认服务正在运行。" : error.message;
    resetReportResult();
    document.querySelector("#report-empty-title").textContent = "周报生成失败";
    document.querySelector("#report-empty-copy").textContent = message;
    document.querySelector("#report-result-description").textContent = "请根据提示完成对应模块后重试";
    showReportError(message);
  } finally {
    setReportGenerating(false);
  }
}

async function runLegacyReportGeneration() {
  if (reportState.isGenerating) return;
  const missingFiles = REPORT_REQUIRED_FILES.filter(([kind]) => !reportState[kind]);
  if (missingFiles.length) {
    showReportError(`请先选择${missingFiles.map(([, label]) => label).join("、")}。`);
    return;
  }
  hideReportError();
  resetReportResult();
  setReportGenerating(true);
  reportResultPlaceholder.classList.add("analyzing");
  document.querySelector("#report-empty-title").textContent = "原始数据处理中";
  document.querySelector("#report-empty-copy").textContent = "本次请求将依次完成：原始数据处理中 → 周报数据生成中 → HTML周报生成中，请稍候…";
  document.querySelector("#report-result-description").textContent = "正在调用已验证的原始数据周报编排链路";

  const formData = new FormData();
  formData.append("call_detail_file", reportState.callDetail);
  formData.append("service_ai_file", reportState.serviceAi);
  formData.append("ai_statistics_file", reportState.aiStatistics);
  formData.append("previous_ai_read_file", reportState.previousAiRead);
  formData.append("hot_intent_file", reportState.hotIntent);
  formData.append("knowledge_base_file", reportState.knowledgeBase);
  if (reportNewQuestions.value.trim()) formData.append("new_questions", reportNewQuestions.value);

  const controller = new AbortController();
  const timeoutId = window.setTimeout(() => controller.abort(), 300000);
  try {
    const response = await fetch("/api/v1/weekly-report/generate-from-raw", {
      method: "POST",
      body: formData,
      signal: controller.signal,
    });
    if (!response.ok) throw new Error(await responseMessage(response));

    const payload = await response.json();
    reportState.reportId = payload.report_id;
    reportState.openUrl = payload.open_url;
    reportState.downloadUrl = payload.download_url;
    reportState.downloadName = payload.file_name;
    reportState.aiReadDownloadUrl = payload.ai_read_download_url;
    reportState.aiReadDownloadName = payload.ai_read_file_name;
    renderReportResult(payload);
    showToast("周报生成完成，可以打开或下载HTML。 ");
  } catch (error) {
    const message = error.name === "AbortError"
      ? "周报生成等待时间过长，请稍后重试。"
      : (/fetch/i.test(error.message) ? "无法连接本地生成服务，请确认服务正在运行。" : error.message);
    reportState.reportId = null;
    reportState.openUrl = null;
    reportState.downloadUrl = null;
    reportState.downloadName = null;
    reportState.aiReadDownloadUrl = null;
    reportState.aiReadDownloadName = null;
    reportResultPlaceholder.classList.remove("analyzing");
    document.querySelector("#report-empty-title").textContent = "周报生成失败";
    document.querySelector("#report-empty-copy").textContent = message;
    document.querySelector("#report-result-description").textContent = "请根据提示检查上传文件后重试";
    showReportError(message);
  } finally {
    window.clearTimeout(timeoutId);
    setReportGenerating(false);
  }
}

function openReportResult() {
  if (!reportState.openUrl || reportOpenButton.disabled) return;
  const opened = window.open(reportState.openUrl, "_blank");
  if (opened) opened.opener = null;
  else showReportError("浏览器阻止了新窗口，请允许弹出窗口后重试。");
}

async function downloadReportResult() {
  if (!reportState.downloadUrl || reportDownloadButton.disabled) return;
  const label = reportDownloadButton.querySelector("span");
  reportDownloadButton.disabled = true;
  label.textContent = "正在下载…";
  try {
    const response = await fetch(reportState.downloadUrl);
    if (!response.ok) throw new Error(await responseMessage(response));
    const blob = await response.blob();
    const objectUrl = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = objectUrl;
    link.download = reportState.downloadName || "同仁医院周报.html";
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(objectUrl);
    showToast("HTML周报下载已开始。");
  } catch (error) {
    const message = /fetch/i.test(error.message) ? "无法连接本地下载服务，请确认服务正在运行。" : error.message;
    showReportError(message);
  } finally {
    reportDownloadButton.disabled = !reportState.downloadUrl;
    label.textContent = "下载HTML";
  }
}

async function downloadReportAiReadResult() {
  if (!reportState.aiReadDownloadUrl || reportAiReadDownloadButton.disabled) return;
  const label = reportAiReadDownloadButton.querySelector("span");
  reportAiReadDownloadButton.disabled = true;
  label.textContent = "正在下载…";
  try {
    const response = await fetch(reportState.aiReadDownloadUrl);
    if (!response.ok) throw new Error(await responseMessage(response));
    const blob = await response.blob();
    const objectUrl = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = objectUrl;
    link.download = reportState.aiReadDownloadName || "本期AI读取数据表.xlsx";
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(objectUrl);
    showToast("本期AI读取数据下载已开始，请妥善保存用于下一期周报。 ");
  } catch (error) {
    const message = /fetch/i.test(error.message) ? "无法连接本地下载服务，请确认服务正在运行。" : error.message;
    showReportError(message);
  } finally {
    reportAiReadDownloadButton.disabled = !reportState.aiReadDownloadUrl;
    label.textContent = "下载本期AI读取数据";
  }
}

renderModuleEntrypoints();

document.querySelectorAll(".nav-item").forEach((item) => {
  item.addEventListener("click", () => navigate(item.dataset.view));
});

document.querySelectorAll(".dropzone").forEach((zone) => {
  const kind = zone.dataset.dropzone;
  const input = zone.querySelector("input");
  zone.addEventListener("click", (event) => {
    if (!state.isAnalyzing && !hotIntentUploadBlocked() && !event.target.closest(".remove-file")) input.click();
  });
  zone.addEventListener("keydown", (event) => {
    if ((event.key === "Enter" || event.key === " ") && !state.isAnalyzing && !hotIntentUploadBlocked()) {
      event.preventDefault();
      input.click();
    }
  });
  input.addEventListener("change", () => setFile(kind, input.files[0]));
  zone.querySelector(".remove-file").addEventListener("click", (event) => {
    event.stopPropagation();
    clearFile(kind);
  });
  ["dragenter", "dragover"].forEach((eventName) => {
    zone.addEventListener(eventName, (event) => {
      event.preventDefault();
      if (!state.isAnalyzing && !hotIntentUploadBlocked()) zone.classList.add("dragging");
    });
  });
  ["dragleave", "drop"].forEach((eventName) => {
    zone.addEventListener(eventName, (event) => {
      event.preventDefault();
      zone.classList.remove("dragging");
    });
  });
  zone.addEventListener("drop", (event) => setFile(kind, event.dataTransfer.files[0]));
});

document.querySelectorAll(".unknown-dropzone").forEach((zone) => {
  const kind = zone.dataset.unknownDropzone;
  const input = zone.querySelector("input");
  zone.addEventListener("click", (event) => {
    if (!unknownState.isAnalyzing && !event.target.closest(".remove-file")) input.click();
  });
  zone.addEventListener("keydown", (event) => {
    if ((event.key === "Enter" || event.key === " ") && !unknownState.isAnalyzing) {
      event.preventDefault();
      input.click();
    }
  });
  input.addEventListener("change", () => setUnknownFile(kind, input.files[0]));
  zone.querySelector(".remove-file").addEventListener("click", (event) => {
    event.stopPropagation();
    clearUnknownFile(kind);
  });
  ["dragenter", "dragover"].forEach((eventName) => {
    zone.addEventListener(eventName, (event) => {
      event.preventDefault();
      if (!unknownState.isAnalyzing) zone.classList.add("dragging");
    });
  });
  ["dragleave", "drop"].forEach((eventName) => {
    zone.addEventListener(eventName, (event) => {
      event.preventDefault();
      zone.classList.remove("dragging");
    });
  });
  zone.addEventListener("drop", (event) => setUnknownFile(kind, event.dataTransfer.files[0]));
});

document.querySelectorAll("[data-clean-dropzone]").forEach((zone) => {
  const kind = zone.dataset.cleanDropzone;
  const input = zone.querySelector("input");
  zone.addEventListener("click", (event) => {
    if (!cleaningState.isCleaning && !cleaningState.isConfirming && !event.target.closest(".remove-file")) input.click();
  });
  zone.addEventListener("keydown", (event) => {
    if ((event.key === "Enter" || event.key === " ") && !cleaningState.isCleaning && !cleaningState.isConfirming) {
      event.preventDefault();
      input.click();
    }
  });
  input.addEventListener("change", () => setCleanFile(kind, input.files[0]));
  zone.querySelector(".remove-file").addEventListener("click", (event) => {
    event.stopPropagation();
    clearCleanFile(kind);
  });
  ["dragenter", "dragover"].forEach((eventName) => zone.addEventListener(eventName, (event) => {
    event.preventDefault();
    if (!cleaningState.isCleaning && !cleaningState.isConfirming) zone.classList.add("dragging");
  }));
  ["dragleave", "drop"].forEach((eventName) => zone.addEventListener(eventName, (event) => {
    event.preventDefault();
    zone.classList.remove("dragging");
  }));
  zone.addEventListener("drop", (event) => setCleanFile(kind, event.dataTransfer.files[0]));
});

document.querySelectorAll("[data-kongtong-clean-dropzone]").forEach((zone) => {
  const kind = zone.dataset.kongtongCleanDropzone;
  const input = zone.querySelector("input");
  zone.addEventListener("click", (event) => {
    if (!kongtongCleaningState.isCleaning && !kongtongCleaningState.isConfirming
      && (kongtongCleaningState.status !== "confirmed" || kongtongCleaningState.isPreviewMode)
      && !event.target.closest(".remove-file")) input.click();
  });
  zone.addEventListener("keydown", (event) => {
    if ((event.key === "Enter" || event.key === " ") && !kongtongCleaningState.isCleaning
      && !kongtongCleaningState.isConfirming
      && (kongtongCleaningState.status !== "confirmed" || kongtongCleaningState.isPreviewMode)) {
      event.preventDefault();
      input.click();
    }
  });
  input.addEventListener("change", () => setKongtongCleanFile(kind, input.files[0]));
  zone.querySelector(".remove-file").addEventListener("click", (event) => {
    event.stopPropagation();
    clearKongtongCleanFile(kind);
  });
  ["dragenter", "dragover"].forEach((eventName) => zone.addEventListener(eventName, (event) => {
    event.preventDefault();
    if (!kongtongCleaningState.isCleaning && !kongtongCleaningState.isConfirming
      && (kongtongCleaningState.status !== "confirmed" || kongtongCleaningState.isPreviewMode)) zone.classList.add("dragging");
  }));
  ["dragleave", "drop"].forEach((eventName) => zone.addEventListener(eventName, (event) => {
    event.preventDefault();
    zone.classList.remove("dragging");
  }));
  zone.addEventListener("drop", (event) => setKongtongCleanFile(kind, event.dataTransfer.files[0]));
});

document.querySelectorAll("[data-kongtong-unknown-dropzone]").forEach((zone) => {
  const kind = zone.dataset.kongtongUnknownDropzone;
  const input = zone.querySelector("input");
  zone.addEventListener("click", (event) => {
    if (!kongtongUnknownState.isAnalyzing && !event.target.closest(".remove-file")) input.click();
  });
  zone.addEventListener("keydown", (event) => {
    if ((event.key === "Enter" || event.key === " ") && !kongtongUnknownState.isAnalyzing) {
      event.preventDefault();
      input.click();
    }
  });
  input.addEventListener("change", () => setKongtongUnknownFile(kind, input.files[0]));
  zone.querySelector(".remove-file").addEventListener("click", (event) => {
    event.stopPropagation();
    clearKongtongUnknownFile(kind);
  });
  ["dragenter", "dragover"].forEach((eventName) => zone.addEventListener(eventName, (event) => {
    event.preventDefault();
    if (!kongtongUnknownState.isAnalyzing) zone.classList.add("dragging");
  }));
  ["dragleave", "drop"].forEach((eventName) => zone.addEventListener(eventName, (event) => {
    event.preventDefault();
    zone.classList.remove("dragging");
  }));
  zone.addEventListener("drop", (event) => setKongtongUnknownFile(kind, event.dataTransfer.files[0]));
});

kongtongUnknownPeriodKey.addEventListener("change", () => {
  if (kongtongUnknownState.isAnalyzing || kongtongUnknownState.isConfirming) return;
  kongtongUnknownState.periodKey = kongtongUnknownPeriodKey.value;
  kongtongUnknownState.stageAStatus = "missing";
  kongtongUnknownState.finalStatus = "missing";
  hideKongtongUnknownError();
  resetKongtongUnknownResults();
  renderKongtongUnknownContext();
  updateKongtongUnknownReadiness();
  if (kongtongUnknownState.periodKey) loadKongtongUnknownStatus();
});

kongtongUnknownAnalyzeButton.addEventListener("click", runKongtongStageAAnalysis);
kongtongUnknownStageAConfirm.addEventListener("click", confirmKongtongStageA);
kongtongUnknownStageBRun.addEventListener("click", runKongtongStageB);
kongtongUnknownFinalConfirm.addEventListener("click", confirmKongtongFinal);
kongtongUnknownStageADownload.addEventListener("click", () => downloadKongtongUnknownArtifact(
  kongtongUnknownStageADownload,
  kongtongUnknownState.stageA && kongtongUnknownState.stageA.download_url,
  (kongtongUnknownState.stageA && kongtongUnknownState.stageA.download_name)
    || "景区未知问题知识库匹配审核.xlsx",
  "Stage A审核Excel已开始下载。",
));
kongtongUnknownFinalDownload.addEventListener("click", () => downloadKongtongUnknownArtifact(
  kongtongUnknownFinalDownload,
  kongtongUnknownState.final && kongtongUnknownState.final.download_url,
  (kongtongUnknownState.final && kongtongUnknownState.final.download_name)
    || `崆峒胜境_知识库未覆盖问题_${kongtongUnknownState.periodKey || ""}.xlsx`,
  "最终Excel已开始下载。",
));
document.querySelectorAll(".report-dropzone").forEach((zone) => {
  const kind = zone.dataset.reportDropzone;
  const input = zone.querySelector("input");
  zone.addEventListener("click", (event) => {
    if (!reportState.isGenerating && !event.target.closest(".remove-file")) input.click();
  });
  zone.addEventListener("keydown", (event) => {
    if ((event.key === "Enter" || event.key === " ") && !reportState.isGenerating) {
      event.preventDefault();
      input.click();
    }
  });
  input.addEventListener("change", () => setReportFile(kind, input.files[0]));
  zone.querySelector(".remove-file").addEventListener("click", (event) => {
    event.stopPropagation();
    clearReportFile(kind);
  });
  ["dragenter", "dragover"].forEach((eventName) => {
    zone.addEventListener(eventName, (event) => {
      event.preventDefault();
      if (!reportState.isGenerating) zone.classList.add("dragging");
    });
  });
  ["dragleave", "drop"].forEach((eventName) => {
    zone.addEventListener(eventName, (event) => {
      event.preventDefault();
      zone.classList.remove("dragging");
    });
  });
  zone.addEventListener("drop", (event) => setReportFile(kind, event.dataTransfer.files[0]));
});

document.querySelectorAll("[data-unknown-tab]").forEach((button) => {
  button.addEventListener("click", () => selectUnknownTab(button.dataset.unknownTab));
});

["dragover", "drop"].forEach((eventName) => {
  document.addEventListener(eventName, (event) => event.preventDefault());
});

analyzeButton.addEventListener("click", runAnalysis);
downloadButton.addEventListener("click", downloadResult);
hotIntentCycleSelect.addEventListener("change", () => selectHotIntentCycle(hotIntentCycleSelect.value));
hotIntentPeriodKey.addEventListener("change", () => {
  state.periodKey = hotIntentPeriodKey.value;
  state.isPreviewMode = false;
  state.previewPayload = null;
  state.officialPayload = null;
  resetResults();
  resetMonthAssertion();
  if (isMonthlyCycleMode()) {
    renderHotIntentReview({ status: "missing", confirmed_at: null });
    if (state.periodKey) loadSelectedMonthlyHotIntentResult();
  }
  syncDateError();
  updateReadiness();
});
hotIntentConfirmButton.addEventListener("click", confirmHotIntentResult);
hotIntentRetestButton.addEventListener("click", enterHotIntentPreviewMode);
hotIntentMonthAssert.addEventListener("change", updateReadiness);
hotIntentReuseContinue.addEventListener("click", () => {
  state.reuseAcknowledged = true;
  if (hotIntentReuseWarning) hotIntentReuseWarning.hidden = true;
  runAnalysis();
});
hotIntentExitPreviewButton.addEventListener("click", exitHotIntentPreviewMode);
unknownAnalyzeButton.addEventListener("click", runUnknownAnalysis);
unknownDownloadButton.addEventListener("click", downloadUnknownResult);
unknownCycleSelect.addEventListener("change", () => selectUnknownCycle(unknownCycleSelect.value));
unknownConfirmButton.addEventListener("click", confirmUnknownResult);
unknownEditButton.addEventListener("click", editConfirmedUnknownResult);
unknownAddCustomButton.addEventListener("click", addCustomUnknownQuestion);
reportCycleSelect.addEventListener("change", () => selectReportCycle(reportCycleSelect.value));
reportCycleGenerateButton.addEventListener("click", runCycleReportGeneration);
reportKnowledgeSnapshotButton.addEventListener("click", () => reportKnowledgeSnapshotFile.click());
reportKnowledgeSnapshotFile.addEventListener("change", () => uploadKnowledgeBaseSnapshot(reportKnowledgeSnapshotFile.files[0]));
document.querySelectorAll("[data-report-go]").forEach((button) => {
  button.addEventListener("click", () => goToReportModule(button.dataset.reportGo));
});
document.querySelectorAll("[data-monthly-report-go]").forEach((button) => {
  button.addEventListener("click", () => navigate(button.dataset.monthlyReportGo));
});
monthlyReportPeriodKey.addEventListener("change", () => selectMonthlyReportPeriod(monthlyReportPeriodKey.value));
monthlyReportGenerateButton.addEventListener("click", () => {
  if (!monthlyReportGenerateButton.disabled) generateMonthlyReport();
});
monthlyReportPreviewButton.addEventListener("click", previewMonthlyReport);
monthlyReportDownloadButton.addEventListener("click", downloadGeneratedMonthlyReport);
monthlyReportMasterFile.addEventListener("change", () => setMonthlyReportMasterFile(monthlyReportMasterFile.files[0]));
monthlyReportMasterUpload.addEventListener("click", uploadMonthlyReportMaster);
kongtongCleanExportButton.addEventListener("click", exportKongtongCleaningResult);
kongtongUnknownFinalFile.addEventListener("change", () => setKongtongUnknownFinalFile(kongtongUnknownFinalFile.files[0]));
kongtongUnknownFinalImportButton.addEventListener("click", importKongtongFinalExcel);
kongtongUnknownFinalTemplateDownload.addEventListener("click", () => {
  window.open("/api/v1/monthly-unknown-issue/final/excel/template", "_blank", "noopener");
});
document.querySelector("#home-brand").addEventListener("click", () => navigate("home"));
document.querySelector("#breadcrumb-home").addEventListener("click", () => navigate("home"));
homeCustomerSelect.addEventListener("change", () => {
  workspaceState.customerId = homeCustomerSelect.value;
  populateReportTypes(customerById(workspaceState.customerId));
  applyWorkspaceConfiguration();
});
homeReportTypeSelect.addEventListener("change", () => {
  workspaceState.reportType = homeReportTypeSelect.value;
  applyWorkspaceConfiguration();
});
document.querySelectorAll("[data-home-view]").forEach((card) => {
  card.addEventListener("click", () => navigate(card.dataset.homeView));
});
reportGenerateButton.addEventListener("click", runLegacyReportGeneration);
reportOpenButton.addEventListener("click", openReportResult);
reportDownloadButton.addEventListener("click", downloadReportResult);
reportAiReadDownloadButton.addEventListener("click", downloadReportAiReadResult);
cleanStartButton.addEventListener("click", runDataCleaning);
cleanConfirmButton.addEventListener("click", confirmCleanData);
kongtongCleanConfirmButton.addEventListener("click", confirmCleanData);
kongtongCleanRetestButton.addEventListener("click", enterKongtongPreviewMode);
kongtongCleanExitPreviewButton.addEventListener("click", exitKongtongPreviewMode);
kongtongCleanPeriodKey.addEventListener("change", () => {
  if (kongtongCleaningState.isCleaning || kongtongCleaningState.isConfirming) return;
  kongtongCleaningState.periodKey = kongtongCleanPeriodKey.value;
  clearKongtongCleanFiles();
  resetKongtongCleanReview();
  setCleaningError();
  updateKongtongCleaningReadiness();
  if (kongtongCleaningState.periodKey) loadKongtongCleaningResult();
});
historyDataFile.addEventListener("change", () => setHistoryFile(historyDataFile.files[0]));
historyInitializeButton.addEventListener("click", initializeHistory);
reportNewQuestions.addEventListener("input", () => {
  if (!reportState.isGenerating) resetReportResult();
});
[cleanMonthlyAiMonth, cleanMonthlyAiRate].forEach((input) => {
  input.addEventListener("input", () => {
    if (cleaningState.isCleaning || cleaningState.isConfirming) return;
    resetCleanReview();
    setCleaningError();
    updateCleaningReadiness();
  });
});

document.querySelectorAll("[data-open-requirements]").forEach((button) => {
  button.addEventListener("click", (event) => openRequirements(event.currentTarget));
});
document.querySelector("#help-button").addEventListener("click", (event) => openRequirements(event.currentTarget));
document.querySelector(".modal-close").addEventListener("click", closeRequirements);
document.querySelector(".modal-confirm").addEventListener("click", closeRequirements);
modal.addEventListener("click", (event) => {
  if (event.target === modal) closeRequirements();
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !modal.hidden) closeRequirements();
});

document.querySelector("#mobile-menu").addEventListener("click", (event) => {
  const isOpen = sidebar.classList.toggle("open");
  event.currentTarget.setAttribute("aria-expanded", String(isOpen));
});

import("./manual-issues-panel.js?v=20261012");
window.addEventListener("hashchange", () => navigate(window.location.hash.slice(1)));
initializeWorkspaceConfiguration();
updateReadiness();
updateUnknownReadiness();
updateReportReadiness();
updateCleaningReadiness();
navigate(window.location.hash.slice(1) || "home");
