// 「未知问题分析」页内的手动新增问题面板（同仁医院）。
// 直接注入到现有的 #view-unknown-question 视图内，不新增导航入口、不新建视图，
// 因此不需要改动 index.html / app.js 的视图结构，也不依赖全局 CSS 的视图选择器。

const MANUAL_ISSUES_API = "/api/v1/manual-issues";
const TONGREN_CLIENTS = new Set(["同仁医院", "tongren-hospital", "tongren"]);
const PANEL_ID = "manual-issue-panel";

const manualPanelState = {
  mode: "ai",
  cycles: [],
  selectedCycle: null,
  items: [],
  confirmed: false,
  confirmedAt: null,
  busy: false,
  loadedCycles: false,
};

function panelQuery(id) {
  return document.querySelector(`#${id}`);
}

function cycleKey(cycle) {
  return `${cycle.client}|${cycle.startDate}|${cycle.endDate}`;
}

function cycleLabel(cycle) {
  return `${cycle.client} · ${cycle.displayText || `${cycle.startDate} ~ ${cycle.endDate}`}`;
}

function ensurePanelStyles() {
  if (panelQuery("manual-issue-panel-styles")) return;
  const style = document.createElement("style");
  style.id = "manual-issue-panel-styles";
  style.textContent = `
#${PANEL_ID} .manual-issue-panel-tabs {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin: 0 0 14px;
  padding-bottom: 12px;
  border-bottom: 1px solid #e2e8f0;
}
#${PANEL_ID} .manual-issue-tab { opacity: 0.65; }
#${PANEL_ID} .manual-issue-tab.active { opacity: 1; }
#${PANEL_ID} .manual-issue-card {
  background: #ffffff;
  border: 1px solid #e2e8f0;
  border-radius: 12px;
  padding: 16px 18px;
}
#${PANEL_ID} .manual-issue-toolbar {
  display: flex;
  gap: 10px;
  align-items: center;
  flex-wrap: wrap;
  margin-top: 10px;
}
#${PANEL_ID} .manual-issue-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 0;
  border-bottom: 1px dashed #e2e8f0;
}
#${PANEL_ID} .manual-issue-row:last-child { border-bottom: none; }
#${PANEL_ID} .manual-issue-row span.manual-issue-text {
  flex: 1;
  word-break: break-all;
  line-height: 1.5;
}
#${PANEL_ID} .manual-issue-index { color: #64748b; flex: 0 0 28px; }
#${PANEL_ID} input[type="text"], #${PANEL_ID} select {
  border: 1px solid #cbd5e1;
  border-radius: 8px;
  padding: 8px 10px;
  font: inherit;
}
#${PANEL_ID} input[type="text"] { flex: 1; min-width: 260px; }
#${PANEL_ID} .manual-issue-muted { color: #64748b; font-size: 13px; }
#${PANEL_ID} .manual-issue-error { color: #b91c1c; margin-top: 8px; }
#${PANEL_ID} .manual-issue-message { color: #047857; margin-top: 8px; }
`;
  document.head.appendChild(style);
}

function setPanelFeedback({ message = "", error = "" } = {}) {
  const messageNode = panelQuery("manual-issue-message");
  const errorNode = panelQuery("manual-issue-error");
  if (messageNode) {
    messageNode.textContent = message;
    messageNode.hidden = !message;
  }
  if (errorNode) {
    errorNode.textContent = error;
    errorNode.hidden = !error;
  }
}

async function panelRequest(url, options = {}) {
  const response = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  let payload = null;
  try {
    payload = await response.json();
  } catch (_) {
    payload = null;
  }
  if (!response.ok) {
    const detail = payload && payload.detail;
    const message =
      (detail && typeof detail === "object" && detail.message) ||
      (typeof detail === "string" ? detail : "") ||
      `请求失败（HTTP ${response.status}）`;
    throw new Error(message);
  }
  return payload || {};
}

function addDraftRow(initial = "") {
  const container = panelQuery("manual-issue-drafts");
  if (!container) return;
  const row = document.createElement("div");
  row.className = "manual-issue-row";

  const input = document.createElement("input");
  input.type = "text";
  input.placeholder = "直接输入问题原文，例如：门诊开药需要带什么？";
  input.value = initial;
  row.appendChild(input);

  const remove = document.createElement("button");
  remove.type = "button";
  remove.className = "primary-button";
  remove.innerHTML = "<span>移除</span>";
  remove.addEventListener("click", () => row.remove());
  row.appendChild(remove);

  container.appendChild(row);
  input.focus();
}

function applyPanelStatus() {
  const node = panelQuery("manual-issue-status");
  if (!node) return;
  if (!manualPanelState.items.length) {
    node.textContent = "尚未保存任何问题";
    return;
  }
  node.textContent = manualPanelState.confirmed
    ? "已确认（手动）"
    : "有未确认改动，请再次点击「确认保存」";
}

function renderSavedItems() {
  applyPanelStatus();
  const container = panelQuery("manual-issue-list");
  if (!container) return;
  container.replaceChildren();
  const items = manualPanelState.items;
  const counter = panelQuery("manual-issue-count");
  if (counter) counter.textContent = `${items.length} 条`;
  if (!items.length) {
    const empty = document.createElement("p");
    empty.className = "manual-issue-muted";
    empty.textContent = manualPanelState.selectedCycle
      ? "该周期还没有手动新增问题。"
      : "请先选择报告周期。";
    container.appendChild(empty);
    return;
  }
  items.forEach((item, index) => {
    const row = document.createElement("div");
    row.className = "manual-issue-row";

    const order = document.createElement("span");
    order.className = "manual-issue-index";
    order.textContent = `${index + 1}.`;
    row.appendChild(order);

    const text = document.createElement("span");
    text.className = "manual-issue-text";
    text.textContent = item.questionText;
    row.appendChild(text);

    const edit = document.createElement("button");
    edit.type = "button";
    edit.className = "primary-button";
    edit.innerHTML = "<span>编辑</span>";
    edit.addEventListener("click", () => startItemEdit(row, item));
    row.appendChild(edit);

    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "primary-button";
    remove.innerHTML = "<span>删除</span>";
    remove.addEventListener("click", () => deleteItem(item));
    row.appendChild(remove);

    container.appendChild(row);
  });
}

function startItemEdit(row, item) {
  if (manualPanelState.busy) return;
  row.replaceChildren();
  const input = document.createElement("input");
  input.type = "text";
  input.value = item.questionText;
  row.appendChild(input);

  const save = document.createElement("button");
  save.type = "button";
  save.className = "primary-button";
  save.innerHTML = "<span>保存</span>";
  save.addEventListener("click", () => updateItem(item, input.value));
  row.appendChild(save);

  const cancel = document.createElement("button");
  cancel.type = "button";
  cancel.className = "primary-button";
  cancel.innerHTML = "<span>取消</span>";
  cancel.addEventListener("click", () => renderSavedItems());
  row.appendChild(cancel);
  input.focus();
}

async function loadCycles() {
  try {
    const payload = await panelRequest(`${MANUAL_ISSUES_API}/cycles`);
    manualPanelState.cycles = (payload.cycles || []).filter((cycle) =>
      TONGREN_CLIENTS.has(String(cycle.client || ""))
    );
  } catch (error) {
    manualPanelState.cycles = [];
    setPanelFeedback({ error: `报告周期读取失败：${error.message}` });
  }
  manualPanelState.loadedCycles = true;
  const select = panelQuery("manual-issue-cycle");
  if (!select) return;
  select.replaceChildren();
  if (!manualPanelState.cycles.length) {
    select.appendChild(new Option("暂无可绑定的报告周期", ""));
    manualPanelState.selectedCycle = null;
    manualPanelState.items = [];
    renderSavedItems();
    return;
  }
  manualPanelState.cycles.forEach((cycle) => {
    select.appendChild(new Option(cycleLabel(cycle), cycleKey(cycle)));
  });
  const preferred = manualPanelState.selectedCycle
    ? cycleKey(manualPanelState.selectedCycle)
    : cycleKey(manualPanelState.cycles[0]);
  select.value = preferred;
  manualPanelState.selectedCycle =
    manualPanelState.cycles.find((cycle) => cycleKey(cycle) === preferred) ||
    manualPanelState.cycles[0];
  await loadItems();
}

async function loadItems() {
  const cycle = manualPanelState.selectedCycle;
  if (!cycle) {
    manualPanelState.items = [];
    renderSavedItems();
    return;
  }
  try {
    const payload = await panelRequest(
      `${MANUAL_ISSUES_API}/${encodeURIComponent(cycle.client)}/${cycle.startDate}/${cycle.endDate}`
    );
    manualPanelState.items = payload.items || [];
    manualPanelState.confirmed = Boolean(payload.confirmed);
    manualPanelState.confirmedAt = payload.confirmedAt || null;
    setPanelFeedback();
  } catch (error) {
    manualPanelState.items = [];
    manualPanelState.confirmed = false;
    manualPanelState.confirmedAt = null;
    setPanelFeedback({ error: `读取已保存问题失败：${error.message}` });
  } finally {
    renderSavedItems();
  }
}

function collectDraftQuestions() {
  const container = panelQuery("manual-issue-drafts");
  if (!container) return [];
  return Array.from(container.querySelectorAll("input"))
    .map((input) => input.value.trim())
    .filter((text) => text.length > 0);
}

async function saveDrafts() {
  const cycle = manualPanelState.selectedCycle;
  if (!cycle || manualPanelState.busy) return;
  const questions = collectDraftQuestions();
  manualPanelState.busy = true;
  setPanelFeedback();
  try {
    const base = `${MANUAL_ISSUES_API}/${encodeURIComponent(cycle.client)}/${cycle.startDate}/${cycle.endDate}`;
    // 有输入 → 保存（后端会同时标记确认）；没有输入 → 直接走「确认」入口。
    const payload = questions.length
      ? await panelRequest(base, {
          method: "POST",
          body: JSON.stringify({ questions: questions.join("\n") }),
        })
      : await panelRequest(`${base}/confirm`, { method: "POST", body: "{}" });
    manualPanelState.items = payload.items || [];
    manualPanelState.confirmed = Boolean(payload.confirmed);
    manualPanelState.confirmedAt = payload.confirmedAt || null;
    if (questions.length) {
      const container = panelQuery("manual-issue-drafts");
      if (container) container.replaceChildren();
    }
    const duplicates = payload.duplicates || [];
    setPanelFeedback({
      message:
        payload.message ||
        `已保存 ${payload.addedCount || 0} 条` +
          (duplicates.length ? `，跳过重复 ${duplicates.length} 条` : ""),
    });
  } catch (error) {
    setPanelFeedback({ error: `保存失败：${error.message}` });
  } finally {
    manualPanelState.busy = false;
    renderSavedItems();
  }
}

async function updateItem(item, questionText) {
  const cycle = manualPanelState.selectedCycle;
  if (!cycle || manualPanelState.busy) return;
  if (!String(questionText || "").trim()) {
    setPanelFeedback({ error: "问题内容不能为空。" });
    return;
  }
  manualPanelState.busy = true;
  try {
    const payload = await panelRequest(
      `${MANUAL_ISSUES_API}/${encodeURIComponent(cycle.client)}/${cycle.startDate}/${cycle.endDate}/${encodeURIComponent(item.itemId)}`,
      { method: "PATCH", body: JSON.stringify({ questionText }) }
    );
    manualPanelState.items = payload.items || [];
    manualPanelState.confirmed = Boolean(payload.confirmed);
    manualPanelState.confirmedAt = payload.confirmedAt || null;
    setPanelFeedback({ message: "修改已保存。" });
  } catch (error) {
    setPanelFeedback({ error: `修改失败：${error.message}` });
  } finally {
    manualPanelState.busy = false;
    renderSavedItems();
  }
}

async function deleteItem(item) {
  const cycle = manualPanelState.selectedCycle;
  if (!cycle || manualPanelState.busy) return;
  manualPanelState.busy = true;
  try {
    const payload = await panelRequest(
      `${MANUAL_ISSUES_API}/${encodeURIComponent(cycle.client)}/${cycle.startDate}/${cycle.endDate}/${encodeURIComponent(item.itemId)}`,
      { method: "DELETE" }
    );
    manualPanelState.items = payload.items || [];
    manualPanelState.confirmed = Boolean(payload.confirmed);
    manualPanelState.confirmedAt = payload.confirmedAt || null;
    setPanelFeedback({ message: "已删除。" });
  } catch (error) {
    setPanelFeedback({ error: `删除失败：${error.message}` });
  } finally {
    manualPanelState.busy = false;
    renderSavedItems();
  }
}

function isKongtongMonthlyActive() {
  return Array.from(document.querySelectorAll("[data-unknown-monthly-only]")).some(
    (element) => element.hidden === false
  );
}

function applyPanelVisibility() {
  const panel = panelQuery(PANEL_ID);
  const host = panelQuery("view-unknown-question");
  if (!panel || !host) return;
  if (isKongtongMonthlyActive()) {
    panel.hidden = true;
    return;
  }
  panel.hidden = false;
  // 「手动新增问题」时隐藏原有 AI 内容；切回时恢复（用 style.display，避免与
  // 框架的 hidden 逻辑互相覆盖）。
  Array.from(host.children).forEach((child) => {
    if (child.id === PANEL_ID) return;
    child.style.display = manualPanelState.mode === "manual" ? "none" : "";
  });
  const manualArea = panelQuery("manual-issue-manual-area");
  if (manualArea) {
    manualArea.hidden = manualPanelState.mode !== "manual";
    manualArea.style.display = manualPanelState.mode === "manual" ? "" : "none";
  }
  const aiTab = panelQuery("manual-issue-tab-ai");
  const manualTab = panelQuery("manual-issue-tab-manual");
  if (aiTab) aiTab.classList.toggle("active", manualPanelState.mode === "ai");
  if (manualTab) manualTab.classList.toggle("active", manualPanelState.mode === "manual");
}

function setMode(mode) {
  manualPanelState.mode = mode === "manual" ? "manual" : "ai";
  applyPanelVisibility();
  if (manualPanelState.mode === "manual" && !manualPanelState.loadedCycles) {
    loadCycles();
  }
}

function ensurePanel() {
  ensurePanelStyles();
  if (panelQuery(PANEL_ID)) {
    applyPanelVisibility();
    return;
  }
  const host = panelQuery("view-unknown-question");
  if (!host) return;
  const panel = document.createElement("div");
  panel.id = PANEL_ID;
  panel.innerHTML = `
  <div class="manual-issue-panel-tabs">
    <button type="button" class="primary-button manual-issue-tab active" id="manual-issue-tab-ai"><span>AI 自动分析</span></button>
    <button type="button" class="primary-button manual-issue-tab" id="manual-issue-tab-manual"><span>手动新增问题</span></button>
    <span class="manual-issue-muted">手动新增问题无需上传未知问题/知识库 Excel，也不调用 AI。</span>
  </div>
  <div id="manual-issue-manual-area" hidden style="display:none">
    <div class="manual-issue-card">
      <label for="manual-issue-cycle"><strong>报告周期</strong></label>
      <div class="manual-issue-toolbar">
        <select id="manual-issue-cycle"></select>
        <span class="manual-issue-muted">客户：同仁医院</span>
      </div>
      <h3>当前周期已添加的问题</h3>
      <div id="manual-issue-list"></div>
      <div class="manual-issue-toolbar">
        <button type="button" class="primary-button" id="manual-issue-add-row"><span>+ 自定义添加问题</span></button>
      </div>
      <div id="manual-issue-drafts"></div>
      <div class="manual-issue-toolbar">
        <button type="button" class="primary-button" id="manual-issue-save"><span>确认保存</span></button>
        <button type="button" class="primary-button" id="manual-issue-reload"><span>重新读取</span></button>
        <span class="manual-issue-muted">已保存：<b id="manual-issue-count">0 条</b></span>
        <span class="manual-issue-muted">状态：<b id="manual-issue-status">—</b></span>
      </div>
      <p id="manual-issue-message" class="manual-issue-message" hidden></p>
      <p id="manual-issue-error" class="manual-issue-error" hidden></p>
    </div>
  </div>
  `;
  // 放在视图顶部，作为「AI 自动分析 / 手动新增问题」的切换区。
  host.insertBefore(panel, host.firstChild);
  panelQuery("manual-issue-tab-ai").addEventListener("click", () => setMode("ai"));
  panelQuery("manual-issue-tab-manual").addEventListener("click", () => setMode("manual"));
  panelQuery("manual-issue-add-row").addEventListener("click", () => addDraftRow());
  panelQuery("manual-issue-save").addEventListener("click", saveDrafts);
  panelQuery("manual-issue-reload").addEventListener("click", loadItems);
  panelQuery("manual-issue-cycle").addEventListener("change", (event) => {
    manualPanelState.selectedCycle =
      manualPanelState.cycles.find((cycle) => cycleKey(cycle) === event.target.value) ||
      null;
    setPanelFeedback();
    loadItems();
  });
  applyPanelVisibility();
}

function refreshManualIssuePanel() {
  ensurePanel();
  applyPanelVisibility();
}

refreshManualIssuePanel();
window.addEventListener("hashchange", refreshManualIssuePanel);
window.addEventListener("load", refreshManualIssuePanel);
document.addEventListener("change", refreshManualIssuePanel, true);

window.manualIssuePanel = {
  refresh: refreshManualIssuePanel,
  setMode,
  state: manualPanelState,
};

export { refreshManualIssuePanel, setMode };
