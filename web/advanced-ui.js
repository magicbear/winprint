// 动态驱动高级设置面板（PrintTicket / IPP 高级项 + 冲突修正高亮）

import { ApiError, getAdvancedCapabilities } from "./api.js";

const ADV_STORAGE_KEY = "winprint_web_advanced_settings_v1";

const UNIT_LABELS = {
  microns: "微米",
  mm: "mm",
  copies: "份",
  level: "级",
  characters: "",
};

const advState = {
  printer: "",
  caps: null, // { source, features, parameters }
  ready: false, // true only after current printer's advanced capabilities settled
  overridesByPrinter: new Map(), // printerName -> { [name]: value }
  adjustments: new Map(), // feature/param name -> adjustment obj
  onChange: null,
  reqSeq: 0,
};

function readAllStored() {
  try {
    const raw = window.localStorage.getItem(ADV_STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch {
    return {};
  }
}

function saveStored(printerName, overrides) {
  if (!printerName) return;
  try {
    const all = readAllStored();
    if (!overrides || Object.keys(overrides).length === 0) {
      delete all[printerName];
    } else {
      all[printerName] = overrides;
    }
    window.localStorage.setItem(ADV_STORAGE_KEY, JSON.stringify(all));
  } catch {
    // 忽略隐私模式或存储上限错误
  }
}

function getElements() {
  return {
    details: document.getElementById("driverAdvancedDetails"),
    countBadge: document.getElementById("driverAdvancedCountBadge"),
    warnBadge: document.getElementById("driverAdvancedWarnBadge"),
    status: document.getElementById("driverAdvancedStatus"),
    adjustBanner: document.getElementById("driverAdvancedAdjustBanner"),
    body: document.getElementById("driverAdvancedBody"),
    resetBtn: document.getElementById("driverAdvancedResetBtn"),
  };
}

function reconcileOverrides(raw, caps) {
  const result = {};
  if (!raw || typeof raw !== "object" || !caps) return result;

  const featureMap = new Map((caps.features || []).map((f) => [f.name, f]));
  const paramMap = new Map((caps.parameters || []).map((p) => [p.name, p]));

  for (const [key, val] of Object.entries(raw)) {
    if (val == null || val === "") continue;
    const f = featureMap.get(key);
    if (f) {
      let strVal = String(val);
      if (typeof val === "boolean" && f.kind === "boolean") {
        strVal = val ? f.on_value : f.off_value;
      }
      // Preserve explicit overrides even when equal to queue default (may override a preset).
      if (strVal && f.options.some((o) => o.name === strVal)) {
        result[key] = strVal;
      }
      continue;
    }
    const p = paramMap.get(key);
    if (p) {
      if (p.kind === "integer" || p.kind === "decimal") {
        const num = Number(val);
        if (!Number.isFinite(num)) continue;
        if (p.min != null && num < p.min) continue;
        if (p.max != null && num > p.max) continue;
        result[key] = p.kind === "integer" ? Math.round(num) : num;
      } else {
        result[key] = String(val);
      }
    }
  }
  return result;
}

function getCurrentOverrides() {
  if (!advState.printer || !advState.ready || !advState.caps) return {};
  return advState.overridesByPrinter.get(advState.printer) || {};
}

function setOverride(name, value) {
  if (!advState.printer || !advState.ready || !advState.caps) return;
  const current = { ...getCurrentOverrides() };
  if (value === "" || value == null) {
    delete current[name];
  } else {
    current[name] = value;
  }
  advState.overridesByPrinter.set(advState.printer, current);
  saveStored(advState.printer, current);
  // 用户手动修改该项后，先清除该项的旧冲突高亮，等待下次预览返回新状态
  advState.adjustments.delete(name);
  updateBadgesAndHighlights();
  if (typeof advState.onChange === "function") {
    advState.onChange({ triggerPreview: true, persist: false });
  }
}

function updateBadgesAndHighlights() {
  const els = getElements();
  if (!els.details) return;

  const overrides = getCurrentOverrides();
  const modCount = Object.keys(overrides).length;
  const adjList = Array.from(advState.adjustments.values());

  if (els.countBadge) {
    els.countBadge.textContent = `已改 ${modCount} 项`;
    els.countBadge.classList.toggle("hidden", modCount === 0);
  }
  if (els.warnBadge) {
    els.warnBadge.textContent = `已调整 ${adjList.length} 项`;
    els.warnBadge.classList.toggle("hidden", adjList.length === 0);
  }
  if (els.resetBtn) {
    els.resetBtn.classList.toggle("hidden", modCount === 0);
  }

  // 顶部冲突提示条
  if (els.adjustBanner) {
    if (adjList.length === 0) {
      els.adjustBanner.classList.add("hidden");
      els.adjustBanner.innerHTML = "";
    } else {
      els.adjustBanner.classList.remove("hidden");
      els.adjustBanner.innerHTML = "";
      const title = document.createElement("div");
      title.className = "adv-adjust-banner-title";
      title.textContent = "驱动因约束自动调整了以下高级设置：";
      els.adjustBanner.appendChild(title);

      const ul = document.createElement("ul");
      ul.className = "adv-adjust-list";
      for (const adj of adjList) {
        const li = document.createElement("li");
        const reason = adj.reason ? `（${adj.reason}）` : "";
        li.textContent = `${adj.display_name}：${adj.requested_display} → ${adj.actual_display}${reason}`;
        ul.appendChild(li);
      }
      els.adjustBanner.appendChild(ul);
    }
  }

  // 更新每个控件项的高亮状态
  if (els.body) {
    for (const itemEl of els.body.querySelectorAll(".adv-item")) {
      const key = itemEl.dataset.advName;
      const adj = advState.adjustments.get(key);
      itemEl.classList.toggle("is-adjusted", Boolean(adj));
      itemEl.classList.toggle("is-modified", Object.prototype.hasOwnProperty.call(overrides, key));

      let noteEl = itemEl.querySelector(".adv-adjust-note");
      if (adj) {
        if (!noteEl) {
          noteEl = document.createElement("div");
          noteEl.className = "adv-adjust-note";
          itemEl.appendChild(noteEl);
        }
        const reason = adj.reason ? ` · ${adj.reason}` : "";
        noteEl.textContent = `驱动已调整：${adj.requested_display} → ${adj.actual_display}${reason}`;
      } else if (noteEl) {
        noteEl.remove();
      }
    }
  }
}

function buildFeatureControl(feature, overrides) {
  const wrapper = document.createElement("div");
  wrapper.className = `form-group adv-item${feature.parent ? " adv-child-item" : ""}`;
  wrapper.dataset.advName = feature.name;

  const hasOverride = Object.prototype.hasOwnProperty.call(overrides, feature.name);
  const currentVal = hasOverride ? overrides[feature.name] : "";
  const defaultOpt = (feature.options || []).find((o) => o.name === feature.default);
  const defaultLabel = defaultOpt ? defaultOpt.display_name : "";

  if (feature.kind === "boolean" && feature.on_value && feature.off_value) {
    const labelRow = document.createElement("div");
    labelRow.className = "label-row";
    const label = document.createElement("span");
    label.className = "form-label";
    label.textContent = feature.display_name;
    labelRow.appendChild(label);
    if (defaultLabel) {
      const hint = document.createElement("span");
      hint.className = "field-hint";
      hint.textContent = `队列默认：${defaultLabel}`;
      labelRow.appendChild(hint);
    }
    wrapper.appendChild(labelRow);

    const offOpt = (feature.options || []).find((o) => o.name === feature.off_value);
    const onOpt = (feature.options || []).find((o) => o.name === feature.on_value);
    const choices = [
      { value: "", label: "跟随预设" },
      { value: feature.off_value, label: offOpt?.display_name || "关" },
      { value: feature.on_value, label: onOpt?.display_name || "开" },
    ];

    const group = document.createElement("div");
    group.className = "segmented";
    group.setAttribute("role", "radiogroup");
    group.setAttribute("aria-label", feature.display_name);

    for (const choice of choices) {
      const btn = document.createElement("button");
      btn.type = "button";
      const active = currentVal === choice.value;
      btn.className = `seg-btn${active ? " active" : ""}`;
      btn.dataset.value = choice.value;
      btn.setAttribute("aria-pressed", active ? "true" : "false");
      btn.textContent = choice.label;
      btn.addEventListener("click", () => {
        for (const sibling of group.querySelectorAll(".seg-btn")) {
          const isMe = sibling === btn;
          sibling.classList.toggle("active", isMe);
          sibling.setAttribute("aria-pressed", isMe ? "true" : "false");
        }
        setOverride(feature.name, choice.value);
      });
      group.appendChild(btn);
    }
    wrapper.appendChild(group);
  } else {
    const labelRow = document.createElement("div");
    labelRow.className = "label-row";
    const label = document.createElement("label");
    const inputId = `adv_${feature.name.replace(/[^a-zA-Z0-9_-]/g, "_")}`;
    label.className = "form-label";
    label.htmlFor = inputId;
    label.textContent = feature.display_name;
    labelRow.appendChild(label);
    wrapper.appendChild(labelRow);

    const select = document.createElement("select");
    select.id = inputId;
    select.className = "form-control";

    const inheritOpt = document.createElement("option");
    inheritOpt.value = "";
    inheritOpt.textContent = defaultLabel
      ? `跟随驱动 / 预设（默认：${defaultLabel}）`
      : "跟随驱动 / 预设";
    select.appendChild(inheritOpt);

    for (const opt of feature.options) {
      const optEl = document.createElement("option");
      optEl.value = opt.name;
      optEl.textContent = opt.constrained ? `${opt.display_name}（当前受限）` : opt.display_name;
      select.appendChild(optEl);
    }
    select.value = currentVal;
    select.addEventListener("change", () => {
      setOverride(feature.name, select.value);
    });
    wrapper.appendChild(select);
  }

  if (feature.description) {
    const desc = document.createElement("div");
    desc.className = "field-hint adv-desc";
    desc.textContent = feature.description;
    wrapper.appendChild(desc);
  }

  return wrapper;
}

function buildParameterControl(param, overrides) {
  const wrapper = document.createElement("div");
  wrapper.className = "form-group adv-item";
  wrapper.dataset.advName = param.name;

  const inputId = `adv_${param.name.replace(/[^a-zA-Z0-9_-]/g, "_")}`;
  const labelRow = document.createElement("div");
  labelRow.className = "label-row";

  const label = document.createElement("label");
  label.className = "form-label";
  label.htmlFor = inputId;
  label.textContent = param.display_name;
  labelRow.appendChild(label);

  const rangeParts = [];
  if (param.min != null && param.max != null) {
    rangeParts.push(`${param.min}–${param.max}`);
  }
  const unitText = param.unit ? (UNIT_LABELS[param.unit] ?? param.unit) : "";
  if (unitText) {
    rangeParts.push(unitText);
  }
  if (rangeParts.length > 0) {
    const hint = document.createElement("span");
    hint.className = "field-hint";
    hint.textContent = rangeParts.join(" ");
    labelRow.appendChild(hint);
  }
  wrapper.appendChild(labelRow);

  const hasOverride = Object.prototype.hasOwnProperty.call(overrides, param.name);
  const currentVal = hasOverride ? overrides[param.name] : "";
  const placeholderText =
    param.default != null && param.default !== ""
      ? `跟随驱动 / 预设（默认：${param.default}）`
      : "跟随驱动 / 预设";

  const input = document.createElement("input");
  input.id = inputId;
  input.className = "form-control";
  input.placeholder = placeholderText;
  if (param.kind === "integer" || param.kind === "decimal") {
    input.type = "number";
    input.inputMode = param.kind === "integer" ? "numeric" : "decimal";
    if (param.min != null) input.min = String(param.min);
    if (param.max != null) input.max = String(param.max);
    if (param.step != null) input.step = String(param.step);
    input.value = currentVal === "" || currentVal == null ? "" : String(currentVal);
    input.addEventListener("change", () => {
      if (input.value === "") {
        setOverride(param.name, "");
        return;
      }
      let num = Number(input.value);
      if (!Number.isFinite(num)) return;
      if (param.min != null) num = Math.max(param.min, num);
      if (param.max != null) num = Math.min(param.max, num);
      if (param.kind === "integer") num = Math.round(num);
      input.value = String(num);
      setOverride(param.name, num);
    });
  } else {
    input.type = "text";
    input.value = String(currentVal ?? "");
    input.addEventListener("change", () => {
      setOverride(param.name, input.value);
    });
  }
  wrapper.appendChild(input);

  if (param.description) {
    const desc = document.createElement("div");
    desc.className = "field-hint adv-desc";
    desc.textContent = param.description;
    wrapper.appendChild(desc);
  }

  return wrapper;
}

function renderPanel() {
  const els = getElements();
  if (!els.details || !els.body) return;

  const caps = advState.caps;
  els.body.innerHTML = "";

  if (!caps) {
    els.status.textContent = "未读取到高级驱动设置";
    els.status.classList.remove("hidden");
    updateBadgesAndHighlights();
    return;
  }

  const features = Array.isArray(caps.features) ? caps.features : [];
  const parameters = Array.isArray(caps.parameters) ? caps.parameters : [];

  if (features.length === 0 && parameters.length === 0) {
    els.status.textContent = "此打印机驱动未提供额外的 PrintTicket / IPP 高级设置";
    els.status.classList.remove("hidden");
    updateBadgesAndHighlights();
    return;
  }

  els.status.classList.add("hidden");
  const overrides = getCurrentOverrides();

  // 按 group 分组渲染，保持原有顺序
  const groups = new Map();
  const pushToGroup = (groupName, el) => {
    const key = groupName || "驱动扩展设置";
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(el);
  };

  for (const feature of features) {
    pushToGroup(feature.group, buildFeatureControl(feature, overrides));
  }
  for (const param of parameters) {
    pushToGroup(param.group, buildParameterControl(param, overrides));
  }

  const showGroupHeaders = groups.size > 1;
  for (const [groupName, items] of groups.entries()) {
    if (showGroupHeaders) {
      const heading = document.createElement("div");
      heading.className = "adv-group-title";
      heading.textContent = groupName;
      els.body.appendChild(heading);
    }
    for (const el of items) {
      els.body.appendChild(el);
    }
  }

  updateBadgesAndHighlights();
}

export async function setAdvancedPrinter(printerName, onChange) {
  advState.printer = printerName || "";
  advState.onChange = onChange || null;
  advState.adjustments.clear();
  advState.caps = null;
  advState.ready = false;
  if (printerName) {
    // Drop unverified in-memory overrides until capabilities for this printer load.
    advState.overridesByPrinter.delete(printerName);
  }
  const seq = ++advState.reqSeq;

  const els = getElements();
  if (!els.details) {
    advState.ready = true;
    return { ok: false, hasOverrides: false };
  }

  if (els.resetBtn && !els.resetBtn.dataset.bound) {
    els.resetBtn.dataset.bound = "1";
    els.resetBtn.addEventListener("click", () => {
      if (!advState.printer) return;
      advState.overridesByPrinter.set(advState.printer, {});
      saveStored(advState.printer, {});
      advState.adjustments.clear();
      renderPanel();
      if (typeof advState.onChange === "function") {
        advState.onChange({ triggerPreview: true, persist: false });
      }
    });
  }

  if (!printerName) {
    advState.caps = null;
    advState.ready = true;
    renderPanel();
    return { ok: true, hasOverrides: false };
  }

  els.status.textContent = "正在读取高级驱动设置...";
  els.status.classList.remove("hidden");
  els.body.innerHTML = "";
  updateBadgesAndHighlights();

  try {
    const caps = await getAdvancedCapabilities(printerName);
    if (seq !== advState.reqSeq) return { ok: false, stale: true, hasOverrides: false };
    advState.caps = caps;

    const stored = readAllStored()[printerName];
    const reconciled = reconcileOverrides(stored, caps);
    advState.overridesByPrinter.set(printerName, reconciled);
    advState.ready = true;
    renderPanel();
    return { ok: true, hasOverrides: Object.keys(reconciled).length > 0 };
  } catch (err) {
    if (seq !== advState.reqSeq) return { ok: false, stale: true, hasOverrides: false };
    advState.caps = null;
    advState.overridesByPrinter.delete(printerName);
    if (err instanceof ApiError && err.status === 401) {
      return { ok: false, unauthorized: true, hasOverrides: false };
    }
    advState.ready = true;
    els.status.textContent = "高级驱动设置暂不可用";
    els.status.classList.remove("hidden");
    updateBadgesAndHighlights();
    return { ok: false, hasOverrides: false };
  }
}

export function isAdvancedLoading(printerName) {
  return Boolean(printerName) && printerName === advState.printer && !advState.ready;
}

export function getAdvancedPayload(printerName) {
  if (!printerName || printerName !== advState.printer) return null;
  if (!advState.ready || !advState.caps) return null;
  const overrides = advState.overridesByPrinter.get(printerName);
  if (!overrides || Object.keys(overrides).length === 0) return null;
  return { ...overrides };
}

export function applyAdvancedAdjustments(adjustments) {
  advState.adjustments.clear();
  if (Array.isArray(adjustments)) {
    for (const adj of adjustments) {
      if (adj && adj.name) {
        advState.adjustments.set(adj.name, adj);
      }
    }
  }
  updateBadgesAndHighlights();
}
