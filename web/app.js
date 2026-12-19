import { selectedDriverPreset, setDriverPrinter } from "./driver-ui.js";
import {
  applyAdvancedAdjustments,
  getAdvancedPayload,
  isAdvancedLoading,
  setAdvancedPrinter,
} from "./advanced-ui.js";
// WinPrint Web — 前端主控制器（原生 ES Module，零构建）

import {
  ApiError,
  IS_MOCK_MODE,
  cancelJob,
  createPreview,
  deleteFile,
  getCapabilities,
  getJobs,
  getPrinters,
  login,
  setUnauthorizedHandler,
  submitPrint,
  uploadFile,
} from "./api.js";
import {
  computePageGeometry,
  debounce,
  formatFileSize,
  formatPageSheetSummary,
  formatTime,
  getJobStatusInfo,
  getPrinterStatusInfo,
  isActiveJobStatus,
  isSupportedFile,
  loadPrinterSettings,
  parsePageRanges,
  reconcileSettings,
  savePrinterSettings,
} from "./utils.js";

const $ = (id) => document.getElementById(id);

const dom = {
  // Header
  mockBadge: $("mockBadge"),
  refreshPrintersBtn: $("refreshPrintersBtn"),
  jumpJobsBtn: $("jumpJobsBtn"),
  activeJobsCount: $("activeJobsCount"),
  moreJobsCount: $("moreJobsCount"),

  // Upload & Files
  dragOverlay: $("dragOverlay"),
  dropzone: $("dropzone"),
  pickFileBtn: $("pickFileBtn"),
  cameraBtn: $("cameraBtn"),
  fileInput: $("fileInput"),
  cameraInput: $("cameraInput"),
  fileCountHint: $("fileCountHint"),
  uploadQueue: $("uploadQueue"),
  fileList: $("fileList"),

  // Settings
  settingsCard: document.querySelector(".settings-card"),
  settingsToggleBtn: $("settingsToggleBtn"),
  settingsCompactSummary: $("settingsCompactSummary"),
  printerSelect: $("printerSelect"),
  printerMeta: $("printerMeta"),
  printerStatusBadge: $("printerStatusBadge"),
  printerExtraInfo: $("printerExtraInfo"),
  capsLoadingBanner: $("capsLoadingBanner"),
  settingsFieldset: $("settingsFieldset"),
  paperSelect: $("paperSelect"),
  colorGroup: $("colorGroup"),
  colorLockHint: $("colorLockHint"),
  duplexSelect: $("duplexSelect"),
  duplexLockHint: $("duplexLockHint"),
  copiesInput: $("copiesInput"),
  copiesDecBtn: $("copiesDecBtn"),
  copiesIncBtn: $("copiesIncBtn"),
  maxCopiesHint: $("maxCopiesHint"),
  collateCheckbox: $("collateCheckbox"),
  pageRangesInput: $("pageRangesInput"),
  pageRangesHint: $("pageRangesHint"),
  pageRangesError: $("pageRangesError"),
  marginInput: $("marginInput"),
  binSelect: $("binSelect"),
  mediaTypeSelect: $("mediaTypeSelect"),
  dpiSelect: $("dpiSelect"),

  // Print buttons & summaries
  desktopSummaryText: $("desktopSummaryText"),
  desktopPrintBtn: $("desktopPrintBtn"),
  mobileBarSummary: $("mobileBarSummary"),
  mobileBarPrinter: $("mobileBarPrinter"),
  mobilePrintBtn: $("mobilePrintBtn"),

  // Preview
  previewSheetInfo: $("previewSheetInfo"),
  previewCountBadge: $("previewCountBadge"),
  showPrintableCheckbox: $("showPrintableCheckbox"),
  previewViewModeGroup: $("previewViewModeGroup"),
  previewPager: $("previewPager"),
  prevPageBtn: $("prevPageBtn"),
  pagerIndicator: $("pagerIndicator"),
  nextPageBtn: $("nextPageBtn"),
  previewViewport: $("previewViewport"),
  previewEmpty: $("previewEmpty"),
  previewError: $("previewError"),
  previewErrorText: $("previewErrorText"),
  retryPreviewBtn: $("retryPreviewBtn"),
  previewPages: $("previewPages"),
  previewLoading: $("previewLoading"),
  previewLegend: $("previewLegend"),

  // Jobs
  jobsSection: $("jobsSection"),
  jobsPollingIndicator: $("jobsPollingIndicator"),
  refreshJobsBtn: $("refreshJobsBtn"),
  jobsEmpty: $("jobsEmpty"),
  jobsList: $("jobsList"),

  // Lightbox
  lightboxModal: $("lightboxModal"),
  lightboxTitle: $("lightboxTitle"),
  lightboxZoomOutBtn: $("lightboxZoomOutBtn"),
  lightboxZoomResetBtn: $("lightboxZoomResetBtn"),
  lightboxZoomInBtn: $("lightboxZoomInBtn"),
  lightboxCloseBtn: $("lightboxCloseBtn"),
  lightboxStage: $("lightboxStage"),
  lightboxPrevBtn: $("lightboxPrevBtn"),
  lightboxNextBtn: $("lightboxNextBtn"),
  lightboxSheetWrap: $("lightboxSheetWrap"),

  // Login
  loginModal: $("loginModal"),
  loginForm: $("loginForm"),
  loginPasswordInput: $("loginPasswordInput"),
  loginError: $("loginError"),
  loginSubmitBtn: $("loginSubmitBtn"),

  // Toast
  toastContainer: $("toastContainer"),
};

const state = {
  authenticated: true,
  printers: [],
  selectedPrinter: "",
  capabilities: null,
  settings: null,
  files: [], // [{ file_id, name, kind, pages, page_sizes_mm }]
  filePageRanges: new Map(), // file_id -> string
  activeFileId: null,
  pageRangeState: { valid: true, pages: [], count: 0, normalized: "", error: "" },

  preview: null, // { preview_id, sheet, pages }
  previewLoading: false,
  previewError: "",
  previewViewMode: "all", // 'all' | 'single'
  previewSingleIndex: 0,
  showPrintable: true,

  lightboxOpen: false,
  lightboxIndex: 0,
  lightboxZoom: 1,

  jobs: [],
  jobsPollTimer: null,
  cancelingJobs: new Set(),
  printing: false,
  uploading: false,
  uploadQueue: [],
};

let capsRequestSeq = 0;
let previewRequestSeq = 0;
let previewAbortController = null;
let dragDepth = 0;

// ==================== Toast ====================

const activeToasts = new Map();

function updateToastLayout() {
  document.body.style.setProperty("--toast-stack-height", `${dom.toastContainer.offsetHeight}px`);
}

window.addEventListener("resize", updateToastLayout);

function showToast(message, type = "info", durationMs = 3600) {
  let toast = activeToasts.get(message);
  if (toast) {
    window.clearTimeout(toast.timer);
    activeToasts.delete(message);
  } else {
    if (activeToasts.size >= 3) {
      const oldestMessage = activeToasts.keys().next().value;
      const oldest = activeToasts.get(oldestMessage);
      window.clearTimeout(oldest.timer);
      oldest.el.remove();
      activeToasts.delete(oldestMessage);
    }
    const el = document.createElement("div");
    const text = document.createElement("span");
    text.textContent = message;
    el.appendChild(text);
    toast = { el, timer: null };
  }
  toast.el.className = `toast toast-${type}`;
  dom.toastContainer.appendChild(toast.el);
  activeToasts.set(message, toast);
  updateToastLayout();
  toast.timer = window.setTimeout(() => {
    toast.el.remove();
    activeToasts.delete(message);
    updateToastLayout();
  }, durationMs);
}

function getErrorMessage(err) {
  if (err instanceof ApiError) return err.detail || err.message;
  if (err && typeof err.message === "string" && err.message) return err.message;
  return "发生未知错误，请稍后重试";
}

// ==================== Helpers ====================

function getActiveFile() {
  return state.files.find((f) => f.file_id === state.activeFileId) || null;
}

function getSelectedPrinterObj() {
  return state.printers.find((p) => p.name === state.selectedPrinter) || null;
}

function getEffectivePageCount() {
  const file = getActiveFile();
  if (!file) return 0;
  if (state.pageRangeState.valid) {
    return state.pageRangeState.count;
  }
  return file.pages || 0;
}

function buildPayloadSettings() {
  if (!state.settings) return null;
  return {
    paper_id: state.settings.paper_id,
    preset_id: selectedDriverPreset(state.selectedPrinter),
    advanced: getAdvancedPayload(state.selectedPrinter),
    orientation: state.settings.orientation,
    bin_id: state.settings.bin_id,
    media_type_id: state.settings.media_type_id,
    duplex: state.settings.duplex,
    color: state.settings.color,
    copies: state.settings.copies,
    collate: state.settings.collate,
    page_ranges: state.pageRangeState.valid ? state.pageRangeState.normalized : "",
    fit: state.settings.fit,
    margin_mm: state.settings.margin_mm,
    align: state.settings.align,
    dpi: state.settings.dpi,
  };
}

// ==================== Auth (401 Modal) ====================

function openLoginModal() {
  state.authenticated = false;
  stopJobsPolling();
  dom.loginError.classList.add("hidden");
  dom.loginError.textContent = "";
  dom.loginModal.classList.remove("hidden");
  window.setTimeout(() => dom.loginPasswordInput.focus(), 50);
}

function closeLoginModal() {
  state.authenticated = true;
  dom.loginModal.classList.add("hidden");
  dom.loginPasswordInput.value = "";
  dom.loginError.classList.add("hidden");
}

async function handleLoginSubmit(evt) {
  evt.preventDefault();
  const password = dom.loginPasswordInput.value;
  if (!password) {
    dom.loginError.textContent = "请输入访问口令";
    dom.loginError.classList.remove("hidden");
    return;
  }

  dom.loginSubmitBtn.disabled = true;
  dom.loginSubmitBtn.textContent = "验证中...";
  dom.loginError.classList.add("hidden");

  try {
    await login(password);
    closeLoginModal();
    showToast("登录成功", "success");
    await initializeData();
  } catch (err) {
    dom.loginError.textContent = getErrorMessage(err);
    dom.loginError.classList.remove("hidden");
    dom.loginPasswordInput.select();
  } finally {
    dom.loginSubmitBtn.disabled = false;
    dom.loginSubmitBtn.textContent = "登录";
  }
}

// ==================== Printers & Capabilities ====================

async function loadPrintersList({ silent = false } = {}) {
  try {
    const printers = await getPrinters();
    state.printers = Array.isArray(printers) ? printers : [];
    renderPrinterSelect();

    if (state.printers.length === 0) {
      state.selectedPrinter = "";
      state.capabilities = null;
      state.settings = null;
      dom.settingsFieldset.disabled = true;
      updateSummariesAndButtons();
      return;
    }

    const stillExists = state.printers.some((p) => p.name === state.selectedPrinter);
    if (!stillExists) {
      const def = state.printers.find((p) => p.default) || state.printers[0];
      state.selectedPrinter = def.name;
    }
    dom.printerSelect.value = state.selectedPrinter;
    renderPrinterMeta();
    await loadCapabilitiesForPrinter(state.selectedPrinter);
  } catch (err) {
    if (err instanceof ApiError && err.status === 401) return;
    if (!silent) showToast(`获取打印机失败：${getErrorMessage(err)}`, "error");
    dom.printerSelect.innerHTML = `<option value="">加载失败，请点击刷新</option>`;
    dom.settingsFieldset.disabled = true;
  }
}

function renderPrinterSelect() {
  dom.printerSelect.innerHTML = "";
  if (state.printers.length === 0) {
    const opt = document.createElement("option");
    opt.value = "";
    opt.textContent = "未检测到可用打印机";
    dom.printerSelect.appendChild(opt);
    return;
  }

  for (const printer of state.printers) {
    const opt = document.createElement("option");
    opt.value = printer.name;
    const statusLabel = getPrinterStatusInfo(printer.status).label;
    const defTag = printer.default ? "（默认）" : "";
    const model = [printer.model, printer.driver]
      .find((value) => typeof value === "string" && value.trim())?.trim();
    const modelTag = model && model.toLowerCase() !== printer.name.trim().toLowerCase()
      ? ` · ${model}` : "";
    opt.textContent = `${printer.name}${modelTag}${defTag} · ${statusLabel}`;
    dom.printerSelect.appendChild(opt);
  }
}

function renderPrinterMeta() {
  setDriverPrinter(state.selectedPrinter, onSettingMutated);
  if (!state.selectedPrinter) {
    setAdvancedPrinter("", onSettingMutated);
  }
  const printer = getSelectedPrinterObj();
  if (!printer) {
    dom.printerMeta.classList.add("hidden");
    return;
  }

  const info = getPrinterStatusInfo(printer.status);
  dom.printerStatusBadge.className = `status-badge ${info.cls}`;
  dom.printerStatusBadge.textContent = info.label;

  const extras = [];
  if (printer.location) extras.push(printer.location);
  if (printer.comment) extras.push(printer.comment);
  if (printer.jobs > 0) extras.push(`队列 ${printer.jobs} 项`);
  dom.printerExtraInfo.textContent = extras.join(" · ");
  dom.printerMeta.classList.remove("hidden");
}

async function loadCapabilitiesForPrinter(printerName) {
  const seq = ++capsRequestSeq;
  dom.capsLoadingBanner.classList.remove("hidden");
  dom.settingsFieldset.disabled = true;
  updateSummariesAndButtons();

  const advPromise = setAdvancedPrinter(printerName, onSettingMutated);

  try {
    const [caps] = await Promise.all([getCapabilities(printerName), advPromise]);
    if (seq !== capsRequestSeq) return;

    state.capabilities = caps;
    const saved = loadPrinterSettings(printerName);
    const activeFile = getActiveFile();
    const currentRange = activeFile ? state.filePageRanges.get(activeFile.file_id) || "" : "";
    state.settings = reconcileSettings(saved, caps, currentRange);

    renderCapabilitiesControls();
    syncControlsFromSettings();
    validatePageRanges();
    dom.settingsFieldset.disabled = false;
    updateSummariesAndButtons();

    if (getActiveFile() && state.pageRangeState.valid) {
      requestPreviewNow();
    }
  } catch (err) {
    if (seq !== capsRequestSeq) return;
    if (err instanceof ApiError && err.status === 401) return;
    state.capabilities = null;
    state.settings = null;
    showToast(`获取打印机能力失败：${getErrorMessage(err)}`, "error");
    updateSummariesAndButtons();
  } finally {
    if (seq === capsRequestSeq) {
      dom.capsLoadingBanner.classList.add("hidden");
    }
  }
}

function renderCapabilitiesControls() {
  const caps = state.capabilities;
  if (!caps) return;

  // 纸张
  dom.paperSelect.innerHTML = "";
  const papers = Array.isArray(caps.papers) ? caps.papers : [];
  if (papers.length === 0) {
    const opt = document.createElement("option");
    opt.value = String(caps.defaults?.paper_id ?? 9);
    opt.textContent = "默认纸张";
    dom.paperSelect.appendChild(opt);
  } else {
    for (const paper of papers) {
      const opt = document.createElement("option");
      opt.value = String(paper.id);
      const w = Number(paper.width_mm);
      const h = Number(paper.height_mm);
      const sizeStr =
        Number.isFinite(w) && Number.isFinite(h) ? ` (${Math.round(w)}×${Math.round(h)} mm)` : "";
      opt.textContent = `${paper.name}${sizeStr}`;
      dom.paperSelect.appendChild(opt);
    }
  }

  // 纸盒
  dom.binSelect.innerHTML = "";
  const defaultBinOpt = document.createElement("option");
  defaultBinOpt.value = "";
  defaultBinOpt.textContent = "驱动默认";
  dom.binSelect.appendChild(defaultBinOpt);
  for (const bin of caps.bins || []) {
    const opt = document.createElement("option");
    opt.value = String(bin.id);
    opt.textContent = bin.name;
    dom.binSelect.appendChild(opt);
  }

  // 介质类型
  dom.mediaTypeSelect.innerHTML = "";
  const defaultMediaOpt = document.createElement("option");
  defaultMediaOpt.value = "";
  defaultMediaOpt.textContent = "驱动默认";
  dom.mediaTypeSelect.appendChild(defaultMediaOpt);
  for (const media of caps.media_types || []) {
    const opt = document.createElement("option");
    opt.value = String(media.id);
    opt.textContent = media.name;
    dom.mediaTypeSelect.appendChild(opt);
  }

  // 分辨率
  dom.dpiSelect.innerHTML = "";
  const defaultDpiOpt = document.createElement("option");
  defaultDpiOpt.value = "";
  defaultDpiOpt.textContent = "驱动默认";
  dom.dpiSelect.appendChild(defaultDpiOpt);
  const seenDpi = new Set();
  for (const res of caps.resolutions || []) {
    const x = Number(res?.[0]);
    const y = Number(res?.[1]);
    if (!Number.isFinite(x) || x <= 0 || seenDpi.has(x)) continue;
    seenDpi.add(x);
    const opt = document.createElement("option");
    opt.value = String(x);
    opt.textContent = Number.isFinite(y) && y > 0 && y !== x ? `${x}×${y} DPI` : `${x} DPI`;
    dom.dpiSelect.appendChild(opt);
  }

  // 双面支持
  const supportsDuplex = Boolean(caps.duplex);
  dom.duplexSelect.disabled = !supportsDuplex;
  dom.duplexLockHint.classList.toggle("hidden", supportsDuplex);

  // 色彩支持
  const supportsColor = Boolean(caps.color);
  dom.colorLockHint.classList.toggle("hidden", supportsColor);
  const colorBtn = dom.colorGroup.querySelector('[data-value="color"]');
  if (colorBtn) {
    colorBtn.disabled = !supportsColor;
  }

  // 最大份数
  const maxCopies = Math.max(1, Number.parseInt(caps.max_copies, 10) || 10);
  dom.copiesInput.max = String(maxCopies);
  dom.maxCopiesHint.textContent = `上限 ${maxCopies} 份`;
}

function setSegmentedValue(settingName, value) {
  const group = document.querySelector(`.segmented[data-setting="${settingName}"]`);
  if (!group) return;
  for (const btn of group.querySelectorAll(".seg-btn")) {
    const active = btn.dataset.value === value;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-pressed", String(active));
  }
}

function syncControlsFromSettings() {
  const s = state.settings;
  if (!s) return;

  dom.paperSelect.value = String(s.paper_id ?? "");
  setSegmentedValue("orientation", s.orientation);
  setSegmentedValue("color", s.color);
  dom.duplexSelect.value = s.duplex;
  dom.copiesInput.value = String(s.copies);
  dom.collateCheckbox.checked = Boolean(s.collate);
  dom.pageRangesInput.value = s.page_ranges || "";
  setSegmentedValue("fit", s.fit);
  setSegmentedValue("align", s.align);
  dom.marginInput.value = String(s.margin_mm ?? 0);
  dom.binSelect.value = s.bin_id != null ? String(s.bin_id) : "";
  dom.mediaTypeSelect.value = s.media_type_id != null ? String(s.media_type_id) : "";
  dom.dpiSelect.value = s.dpi != null ? String(s.dpi) : "";

  updateCopiesStepperButtons();
}

function updateCopiesStepperButtons() {
  const max = Math.max(1, Number.parseInt(state.capabilities?.max_copies, 10) || 10);
  const cur = state.settings?.copies || 1;
  dom.copiesDecBtn.disabled = cur <= 1;
  dom.copiesIncBtn.disabled = cur >= max;
}

function onSettingMutated({ triggerPreview = true, persist = true } = {}) {
  if (!state.settings) return;
  if (persist && state.selectedPrinter) {
    savePrinterSettings(state.selectedPrinter, state.settings);
  }
  updateSummariesAndButtons();
  if (triggerPreview && getActiveFile() && state.pageRangeState.valid) {
    schedulePreview();
  }
}

function validatePageRanges() {
  const file = getActiveFile();
  const totalPages = file ? file.pages : 0;
  const raw = dom.pageRangesInput.value;
  const parsed = parsePageRanges(raw, totalPages);
  state.pageRangeState = parsed;

  if (state.settings) {
    state.settings.page_ranges = raw;
  }
  if (file) {
    state.filePageRanges.set(file.file_id, raw);
  }

  if (!parsed.valid) {
    dom.pageRangesInput.classList.add("invalid");
    dom.pageRangesError.textContent = parsed.error;
    dom.pageRangesError.classList.remove("hidden");
  } else {
    dom.pageRangesInput.classList.remove("invalid");
    dom.pageRangesError.classList.add("hidden");
    dom.pageRangesError.textContent = "";
  }

  if (!file) {
    dom.pageRangesHint.textContent = "留空打印全部";
  } else if (!parsed.valid) {
    dom.pageRangesHint.textContent = `共 ${totalPages} 页`;
  } else if (parsed.normalized) {
    dom.pageRangesHint.textContent = `已选 ${parsed.count} / ${totalPages} 页`;
  } else {
    dom.pageRangesHint.textContent = `共 ${totalPages} 页（全部）`;
  }

  return parsed.valid;
}

// ==================== Summaries & Compact Status ====================

function updateSummariesAndButtons() {
  const file = getActiveFile();
  const printer = getSelectedPrinterObj();
  const s = state.settings;
  const caps = state.capabilities;

  // Compact settings bar summary (mobile collapsed state)
  if (printer && s && caps) {
    const paper = (caps.papers || []).find((p) => p.id === s.paper_id);
    const paperName = paper ? paper.name : "默认纸张";
    const colorName = s.color === "color" ? "彩色" : "黑白";
    const duplexName = s.duplex === "none" ? "单面" : "双面";
    dom.settingsCompactSummary.textContent = `${printer.name} · ${paperName} · ${colorName} · ${duplexName} · ${s.copies} 份`;
  } else if (printer) {
    dom.settingsCompactSummary.textContent = printer.name;
  } else {
    dom.settingsCompactSummary.textContent = "选择打印机与参数";
  }

  // Page & sheet summary
  let summaryText = "请先上传文件";
  if (file && s) {
    if (!state.pageRangeState.valid) {
      summaryText = "页码范围有误";
    } else {
      const pageCount = state.preview ? state.preview.pages.length : getEffectivePageCount();
      summaryText = formatPageSheetSummary(pageCount, s.copies, s.duplex);
    }
  } else if (file) {
    summaryText = `已选：${file.name}（共 ${file.pages} 页）`;
  }

  dom.desktopSummaryText.textContent = summaryText;
  dom.mobileBarSummary.textContent = summaryText;
  dom.mobileBarPrinter.textContent = printer
    ? `${printer.name} · ${getPrinterStatusInfo(printer.status).label}`
    : "未选择打印机";

  if (file && s && state.pageRangeState.valid) {
    const pageCount = state.preview ? state.preview.pages.length : getEffectivePageCount();
    dom.previewCountBadge.textContent = formatPageSheetSummary(pageCount, s.copies, s.duplex);
    dom.previewCountBadge.classList.remove("hidden");
  } else {
    dom.previewCountBadge.classList.add("hidden");
  }

  const canPrint = Boolean(
    file &&
      printer &&
      caps &&
      s &&
      !isAdvancedLoading(state.selectedPrinter) &&
      state.pageRangeState.valid &&
      getEffectivePageCount() > 0 &&
      !state.printing
  );

  dom.desktopPrintBtn.disabled = !canPrint;
  dom.mobilePrintBtn.disabled = !canPrint;

  const printLabel = state.printing ? "正在提交..." : "开始打印";
  const desktopBtnSpan = dom.desktopPrintBtn.querySelector("span");
  if (desktopBtnSpan) desktopBtnSpan.textContent = printLabel;
  dom.mobilePrintBtn.textContent = printLabel;
}

// ==================== File Upload & List ====================

function renderFileList() {
  const count = state.files.length;
  dom.fileCountHint.textContent = count > 0 ? `已上传 ${count} 个文件` : "未选择文件";

  if (count === 0) {
    dom.fileList.classList.add("hidden");
    dom.fileList.innerHTML = "";
    return;
  }

  dom.fileList.classList.remove("hidden");
  dom.fileList.innerHTML = "";

  for (const file of state.files) {
    const li = document.createElement("li");
    li.className = `file-item${file.file_id === state.activeFileId ? " active" : ""}`;
    li.dataset.fileId = file.file_id;

    const badge = document.createElement("span");
    badge.className = "file-kind-badge";
    badge.textContent = file.kind === "pdf" ? "PDF" : "图片";

    const info = document.createElement("div");
    info.className = "file-item-info";

    const nameEl = document.createElement("div");
    nameEl.className = "file-item-name";
    nameEl.textContent = file.name;
    nameEl.title = file.name;

    const metaEl = document.createElement("div");
    metaEl.className = "file-item-meta";
    const firstSize = file.page_sizes_mm?.[0];
    const dimText =
      Array.isArray(firstSize) && firstSize.length === 2
        ? ` · ${Math.round(firstSize[0])}×${Math.round(firstSize[1])} mm`
        : "";
    metaEl.textContent = `${file.pages} 页${dimText}`;

    info.appendChild(nameEl);
    info.appendChild(metaEl);

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "file-delete-btn";
    delBtn.title = "删除文件";
    delBtn.setAttribute("aria-label", `删除 ${file.name}`);
    delBtn.textContent = "×";
    delBtn.addEventListener("click", (evt) => {
      evt.stopPropagation();
      handleDeleteFile(file.file_id);
    });

    li.addEventListener("click", () => selectActiveFile(file.file_id));

    li.appendChild(badge);
    li.appendChild(info);
    li.appendChild(delBtn);
    dom.fileList.appendChild(li);
  }
}

function selectActiveFile(fileId) {
  if (state.activeFileId === fileId) return;
  state.activeFileId = fileId;
  state.previewSingleIndex = 0;

  const savedRange = state.filePageRanges.get(fileId) || "";
  dom.pageRangesInput.value = savedRange;
  validatePageRanges();
  renderFileList();
  updateSummariesAndButtons();

  if (fileId && state.selectedPrinter && state.settings && state.pageRangeState.valid) {
    requestPreviewNow();
  } else if (!fileId) {
    clearPreview();
  }
}

async function handleDeleteFile(fileId) {
  const target = state.files.find((f) => f.file_id === fileId);
  if (!target) return;

  try {
    await deleteFile(fileId);
    state.files = state.files.filter((f) => f.file_id !== fileId);
    state.filePageRanges.delete(fileId);

    if (state.activeFileId === fileId) {
      const next = state.files[0] || null;
      state.activeFileId = null;
      if (next) {
        selectActiveFile(next.file_id);
      } else {
        dom.pageRangesInput.value = "";
        validatePageRanges();
        clearPreview();
      }
    }

    renderFileList();
    updateSummariesAndButtons();
    showToast(`已删除 ${target.name}`, "info", 2200);
  } catch (err) {
    if (err instanceof ApiError && err.status === 401) return;
    showToast(`删除失败：${getErrorMessage(err)}`, "error");
  }
}

function renderUploadQueue() {
  if (state.uploadQueue.length === 0) {
    dom.uploadQueue.classList.add("hidden");
    dom.uploadQueue.innerHTML = "";
    return;
  }

  dom.uploadQueue.classList.remove("hidden");
  dom.uploadQueue.innerHTML = "";

  for (const item of state.uploadQueue) {
    const row = document.createElement("div");
    row.className = "upload-item";

    const head = document.createElement("div");
    head.className = "upload-item-head";

    const name = document.createElement("span");
    name.className = "upload-item-name";
    name.textContent = `${item.name}${item.size ? ` (${formatFileSize(item.size)})` : ""}`;

    const status = document.createElement("span");
    status.className = `upload-item-status${item.status === "error" ? " error" : ""}`;
    if (item.status === "pending") status.textContent = "等待上传";
    else if (item.status === "uploading") status.textContent = `${item.progress}%`;
    else if (item.status === "done") status.textContent = "已完成";
    else status.textContent = item.error || "失败";

    head.appendChild(name);
    head.appendChild(status);

    const track = document.createElement("div");
    track.className = "progress-track";
    const fill = document.createElement("div");
    fill.className = `progress-fill${item.status === "error" ? " error" : ""}`;
    fill.style.width = `${item.status === "error" ? 100 : item.progress}%`;
    track.appendChild(fill);

    row.appendChild(head);
    row.appendChild(track);
    dom.uploadQueue.appendChild(row);
  }
}

async function enqueueFilesForUpload(fileListObj) {
  const incoming = Array.from(fileListObj || []);
  if (incoming.length === 0) return;

  const validFiles = [];
  for (const file of incoming) {
    if (!isSupportedFile(file)) {
      showToast(`不支持的文件格式：${file.name}`, "error");
      continue;
    }
    validFiles.push(file);
  }
  if (validFiles.length === 0) return;

  const newEntries = validFiles.map((file, idx) => ({
    id: `${Date.now()}_${idx}_${Math.random().toString(16).slice(2)}`,
    file,
    name: file.name || `照片_${idx + 1}.jpg`,
    size: file.size || 0,
    progress: 0,
    status: "pending",
    error: "",
  }));

  state.uploadQueue.push(...newEntries);
  renderUploadQueue();

  if (state.uploading) return;
  state.uploading = true;

  let lastUploadedId = null;

  try {
    while (true) {
      const next = state.uploadQueue.find((u) => u.status === "pending");
      if (!next) break;

      next.status = "uploading";
      next.progress = 5;
      renderUploadQueue();

      try {
        const uploaded = await uploadFile(next.file, (pct) => {
          next.progress = pct;
          renderUploadQueue();
        });
        next.status = "done";
        next.progress = 100;
        renderUploadQueue();

        state.files.push(uploaded);
        lastUploadedId = uploaded.file_id;
        renderFileList();
        updateSummariesAndButtons();
      } catch (err) {
        next.status = "error";
        next.error = getErrorMessage(err);
        renderUploadQueue();

        if (err instanceof ApiError && err.status === 401) {
          // 遇到 401 暂停剩余上传，让用户登录后重传
          state.uploadQueue = state.uploadQueue.filter((u) => u.status !== "pending");
          renderUploadQueue();
          break;
        }
        showToast(`${next.name} 上传失败：${next.error}`, "error");
      }
    }
  } finally {
    state.uploading = false;
    if (lastUploadedId) {
      selectActiveFile(lastUploadedId);
    }
    window.setTimeout(() => {
      state.uploadQueue = state.uploadQueue.filter(
        (u) => u.status === "pending" || u.status === "uploading"
      );
      renderUploadQueue();
    }, 1800);
  }
}

// ==================== Preview ====================

function clearPreview() {
  if (previewAbortController) {
    previewAbortController.abort();
    previewAbortController = null;
  }
  schedulePreview.cancel();
  state.preview = null;
  state.previewLoading = false;
  state.previewError = "";
  renderPreview();
}

const schedulePreview = debounce(() => {
  requestPreviewNow();
}, 400);

async function requestPreviewNow() {
  schedulePreview.cancel();

  const file = getActiveFile();
  const payloadSettings = buildPayloadSettings();
  if (!file || !state.selectedPrinter || !payloadSettings || !state.pageRangeState.valid) {
    return;
  }

  if (previewAbortController) {
    previewAbortController.abort();
  }
  const controller = new AbortController();
  previewAbortController = controller;
  const seq = ++previewRequestSeq;

  state.previewLoading = true;
  state.previewError = "";
  renderPreviewLoading();

  try {
    const result = await createPreview(
      {
        file_id: file.file_id,
        printer: state.selectedPrinter,
        settings: payloadSettings,
      },
      { signal: controller.signal }
    );

    if (seq !== previewRequestSeq) return;
    state.preview = result;
    state.previewLoading = false;
    state.previewError = "";
    applyAdvancedAdjustments(result.adjustments || []);

    const total = Array.isArray(result.pages) ? result.pages.length : 0;
    if (state.previewSingleIndex >= total) {
      state.previewSingleIndex = Math.max(0, total - 1);
    }

    renderPreview();
    updateSummariesAndButtons();
    if (state.lightboxOpen) {
      renderLightbox();
    }
  } catch (err) {
    if (err && err.name === "AbortError") return;
    if (seq !== previewRequestSeq) return;
    state.previewLoading = false;
    if (err instanceof ApiError && err.status === 401) {
      renderPreviewLoading();
      return;
    }
    state.previewError = getErrorMessage(err);
    renderPreview();
    showToast(`预览失败：${state.previewError}`, "error");
  }
}

function renderPreviewLoading() {
  dom.previewLoading.classList.toggle("hidden", !state.previewLoading);
}

function createSheetElement(sheet, page, { onClick } = {}) {
  const geo = computePageGeometry(sheet, page.landscape);

  const sheetEl = document.createElement("div");
  sheetEl.className = "preview-sheet";
  sheetEl.style.aspectRatio = `${geo.widthMm} / ${geo.heightMm}`;

  const img = document.createElement("img");
  img.src = page.url;
  img.alt = `第 ${page.index} 页打印预览`;
  img.loading = "lazy";
  img.decoding = "async";

  const printableBox = document.createElement("div");
  printableBox.className = "printable-box";
  printableBox.style.left = `${geo.printablePct.left}%`;
  printableBox.style.top = `${geo.printablePct.top}%`;
  printableBox.style.width = `${geo.printablePct.width}%`;
  printableBox.style.height = `${geo.printablePct.height}%`;

  sheetEl.appendChild(img);
  sheetEl.appendChild(printableBox);

  if (typeof onClick === "function") {
    sheetEl.addEventListener("click", onClick);
  }
  return sheetEl;
}

function renderPreview() {
  renderPreviewLoading();
  dom.previewViewport.classList.toggle("hide-printable", !state.showPrintable);

  const file = getActiveFile();
  if (!file) {
    dom.previewEmpty.classList.remove("hidden");
    dom.previewError.classList.add("hidden");
    dom.previewPages.classList.add("hidden");
    dom.previewPages.innerHTML = "";
    dom.previewSheetInfo.classList.add("hidden");
    dom.previewViewModeGroup.classList.add("hidden");
    dom.previewPager.classList.add("hidden");
    dom.previewLegend.classList.add("hidden");
    return;
  }

  if (state.previewError) {
    dom.previewEmpty.classList.add("hidden");
    dom.previewPages.classList.add("hidden");
    dom.previewError.classList.remove("hidden");
    dom.previewErrorText.textContent = state.previewError;
    dom.previewPager.classList.add("hidden");
    dom.previewLegend.classList.add("hidden");
    return;
  }

  if (!state.preview || !Array.isArray(state.preview.pages) || state.preview.pages.length === 0) {
    dom.previewEmpty.classList.add("hidden");
    dom.previewError.classList.add("hidden");
    dom.previewPages.classList.add("hidden");
    dom.previewPager.classList.add("hidden");
    dom.previewLegend.classList.add("hidden");
    return;
  }

  const { sheet, pages } = state.preview;
  dom.previewEmpty.classList.add("hidden");
  dom.previewError.classList.add("hidden");
  dom.previewPages.classList.remove("hidden");
  dom.previewLegend.classList.remove("hidden");

  if (sheet?.width_mm && sheet?.height_mm) {
    dom.previewSheetInfo.textContent = `${Math.round(sheet.width_mm)}×${Math.round(sheet.height_mm)} mm`;
    dom.previewSheetInfo.classList.remove("hidden");
  } else {
    dom.previewSheetInfo.classList.add("hidden");
  }

  const isMulti = pages.length > 1;
  dom.previewViewModeGroup.classList.toggle("hidden", !isMulti);
  const showSingle = isMulti && state.previewViewMode === "single";
  dom.previewPager.classList.toggle("hidden", !showSingle);

  dom.previewPages.innerHTML = "";
  dom.previewPages.classList.toggle("multi-grid", isMulti && !showSingle);

  if (showSingle) {
    const idx = Math.max(0, Math.min(pages.length - 1, state.previewSingleIndex));
    state.previewSingleIndex = idx;
    dom.pagerIndicator.textContent = `第 ${idx + 1} / ${pages.length} 页`;
    dom.prevPageBtn.disabled = idx <= 0;
    dom.nextPageBtn.disabled = idx >= pages.length - 1;

    dom.previewPages.appendChild(createPreviewPageCard(sheet, pages[idx], idx));
  } else {
    pages.forEach((page, idx) => {
      dom.previewPages.appendChild(createPreviewPageCard(sheet, page, idx));
    });
  }
}

function createPreviewPageCard(sheet, page, idx) {
  const card = document.createElement("div");
  card.className = "preview-page-card";

  const sheetEl = createSheetElement(sheet, page, {
    onClick: () => openLightbox(idx),
  });

  const caption = document.createElement("div");
  caption.className = "preview-page-caption";
  caption.textContent = `第 ${page.index} 页 · ${page.landscape ? "横向" : "纵向"}`;

  card.appendChild(sheetEl);
  card.appendChild(caption);
  return card;
}

// ==================== Lightbox ====================

function openLightbox(index) {
  if (!state.preview || !state.preview.pages?.length) return;
  state.lightboxOpen = true;
  state.lightboxIndex = Math.max(0, Math.min(state.preview.pages.length - 1, index));
  state.lightboxZoom = 1;
  dom.lightboxModal.classList.remove("hidden");
  document.body.style.overflow = "hidden";
  renderLightbox();
}

function closeLightbox() {
  state.lightboxOpen = false;
  dom.lightboxModal.classList.add("hidden");
  document.body.style.overflow = "";
}

function renderLightbox() {
  if (!state.lightboxOpen || !state.preview || !state.preview.pages?.length) {
    closeLightbox();
    return;
  }

  const pages = state.preview.pages;
  const idx = Math.max(0, Math.min(pages.length - 1, state.lightboxIndex));
  state.lightboxIndex = idx;
  const page = pages[idx];
  const geo = computePageGeometry(state.preview.sheet, page.landscape);

  dom.lightboxTitle.textContent = `第 ${page.index} 页（${idx + 1} / ${pages.length}）· ${
    page.landscape ? "横向" : "纵向"
  }`;
  dom.lightboxZoomResetBtn.textContent = `${Math.round(state.lightboxZoom * 100)}%`;

  const multi = pages.length > 1;
  dom.lightboxPrevBtn.classList.toggle("hidden", !multi);
  dom.lightboxNextBtn.classList.toggle("hidden", !multi);
  dom.lightboxPrevBtn.disabled = idx <= 0;
  dom.lightboxNextBtn.disabled = idx >= pages.length - 1;

  dom.lightboxSheetWrap.innerHTML = "";
  const sheetEl = document.createElement("div");
  sheetEl.className = "lightbox-sheet";
  sheetEl.style.aspectRatio = `${geo.widthMm} / ${geo.heightMm}`;

  // 根据视口尺寸计算基准宽度，再乘以缩放倍率
  const maxBaseW = Math.min(window.innerWidth - 96, 760);
  const maxBaseH = window.innerHeight - 130;
  const fitW = Math.min(maxBaseW, maxBaseH * geo.aspectRatio);
  const targetW = Math.max(180, Math.round(fitW * state.lightboxZoom));
  sheetEl.style.width = `${targetW}px`;

  const img = document.createElement("img");
  img.src = page.url;
  img.alt = `第 ${page.index} 页放大预览`;
  sheetEl.appendChild(img);

  if (state.showPrintable) {
    const printableBox = document.createElement("div");
    printableBox.className = "printable-box";
    printableBox.style.left = `${geo.printablePct.left}%`;
    printableBox.style.top = `${geo.printablePct.top}%`;
    printableBox.style.width = `${geo.printablePct.width}%`;
    printableBox.style.height = `${geo.printablePct.height}%`;
    sheetEl.appendChild(printableBox);
  }

  dom.lightboxSheetWrap.appendChild(sheetEl);
}

// ==================== Print & Jobs ====================

async function handlePrintSubmit() {
  const file = getActiveFile();
  const payloadSettings = buildPayloadSettings();
  if (!file || !state.selectedPrinter || !payloadSettings || !state.pageRangeState.valid) {
    return;
  }

  state.printing = true;
  updateSummariesAndButtons();

  try {
    const res = await submitPrint({
      file_id: file.file_id,
      printer: state.selectedPrinter,
      settings: payloadSettings,
    });
    applyAdvancedAdjustments(res?.adjustments || []);
    const jobTag = res?.job_id ? `（${res.job_id}）` : "";
    const adjCount = Array.isArray(res?.adjustments) ? res.adjustments.length : 0;
    const adjNote = adjCount > 0 ? `（驱动已自动调整 ${adjCount} 项高级设置）` : "";
    showToast(`已提交打印作业${jobTag}${adjNote}`, "success");
    await refreshJobs({ silent: true });
    if (window.matchMedia("(max-width: 767px)").matches) {
      window.location.hash = "jobs";
    } else {
      dom.jobsSection.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  } catch (err) {
    if (err instanceof ApiError && err.status === 401) return;
    showToast(`打印提交失败：${getErrorMessage(err)}`, "error", 5000);
  } finally {
    state.printing = false;
    updateSummariesAndButtons();
  }
}

function stopJobsPolling() {
  if (state.jobsPollTimer !== null) {
    clearTimeout(state.jobsPollTimer);
    state.jobsPollTimer = null;
  }
  dom.jobsPollingIndicator.classList.add("hidden");
}

function scheduleNextJobsPoll() {
  stopJobsPolling();
  if (!state.authenticated || document.hidden) return;
  const hasActive = state.jobs.some((j) => isActiveJobStatus(j.status));
  if (!hasActive) return;

  dom.jobsPollingIndicator.classList.remove("hidden");
  state.jobsPollTimer = window.setTimeout(() => {
    refreshJobs({ silent: true });
  }, 2000);
}

async function refreshJobs({ silent = false } = {}) {
  try {
    const jobs = await getJobs();
    state.jobs = Array.isArray(jobs) ? jobs : [];
    renderJobs();
    scheduleNextJobsPoll();
  } catch (err) {
    if (err instanceof ApiError && err.status === 401) {
      stopJobsPolling();
      return;
    }
    if (!silent) {
      showToast(`获取作业列表失败：${getErrorMessage(err)}`, "error");
    }
  }
}

function renderJobs() {
  const activeCount = state.jobs.filter((j) => isActiveJobStatus(j.status)).length;
  dom.activeJobsCount.textContent = String(activeCount);
  dom.activeJobsCount.classList.toggle("hidden", activeCount === 0);
  dom.moreJobsCount.textContent = String(activeCount);
  dom.moreJobsCount.setAttribute("aria-label", `${activeCount} 个进行中任务`);
  dom.moreJobsCount.classList.toggle("hidden", activeCount === 0);

  if (state.jobs.length === 0) {
    dom.jobsEmpty.classList.remove("hidden");
    dom.jobsList.classList.add("hidden");
    dom.jobsList.innerHTML = "";
    return;
  }

  dom.jobsEmpty.classList.add("hidden");
  dom.jobsList.classList.remove("hidden");
  dom.jobsList.innerHTML = "";

  for (const job of state.jobs) {
    const li = document.createElement("li");
    li.className = "job-item";

    const main = document.createElement("div");
    main.className = "job-main";

    const top = document.createElement("div");
    top.className = "job-top";

    const statusInfo = getJobStatusInfo(job.status);
    const statusBadge = document.createElement("span");
    statusBadge.className = `status-badge ${statusInfo.cls}`;
    statusBadge.textContent = statusInfo.label;

    const nameEl = document.createElement("span");
    nameEl.className = "job-filename";
    nameEl.textContent = job.file_name || job.job_id;
    nameEl.title = job.file_name || job.job_id;

    top.appendChild(statusBadge);
    top.appendChild(nameEl);

    const meta = document.createElement("div");
    meta.className = "job-meta";
    const parts = [];
    if (job.printer) parts.push(job.printer);
    if (job.pages != null) parts.push(`${job.pages} 页`);
    if (job.submitted_at) parts.push(formatTime(job.submitted_at));
    meta.textContent = parts.join(" · ");

    main.appendChild(top);
    main.appendChild(meta);

    if (job.error) {
      const errEl = document.createElement("div");
      errEl.className = "job-error";
      errEl.textContent = job.error;
      main.appendChild(errEl);
    }

    li.appendChild(main);

    if (isActiveJobStatus(job.status)) {
      const actions = document.createElement("div");
      actions.className = "job-actions";
      const cancelBtn = document.createElement("button");
      cancelBtn.type = "button";
      cancelBtn.className = "btn btn-danger-ghost btn-xs";
      const canceling = state.cancelingJobs.has(job.job_id);
      cancelBtn.disabled = canceling;
      cancelBtn.textContent = canceling ? "取消中..." : "取消";
      if (canceling) cancelBtn.setAttribute("aria-busy", "true");
      cancelBtn.addEventListener("click", () => handleCancelJob(job.job_id, cancelBtn));
      actions.appendChild(cancelBtn);
      li.appendChild(actions);
    }

    dom.jobsList.appendChild(li);
  }
}

async function handleCancelJob(jobId, buttonEl) {
  if (state.cancelingJobs.has(jobId)) return;
  state.cancelingJobs.add(jobId);
  if (buttonEl) {
    buttonEl.disabled = true;
    buttonEl.textContent = "取消中...";
    buttonEl.setAttribute("aria-busy", "true");
  }
  try {
    await cancelJob(jobId);
    showToast("已请求取消打印作业", "info", 2200);
    await refreshJobs({ silent: true });
  } catch (err) {
    if (err instanceof ApiError && err.status === 401) return;
    showToast(`取消作业失败：${getErrorMessage(err)}`, "error");
  } finally {
    state.cancelingJobs.delete(jobId);
    renderJobs();
  }
}

// ==================== Event Binding ====================

function setSettingsCollapsed(collapsed) {
  dom.settingsCard.classList.toggle("collapsed", collapsed);
  dom.settingsToggleBtn.setAttribute("aria-expanded", String(!collapsed));
}

function bindEvents() {
  // Header actions
  dom.refreshPrintersBtn.addEventListener("click", async () => {
    await Promise.all([loadPrintersList(), refreshJobs({ silent: true })]);
    showToast("已刷新打印机与作业状态", "info", 1800);
  });

  dom.jumpJobsBtn.addEventListener("click", () => {
    if (window.location.hash === "#jobs") {
      dom.jobsSection.scrollIntoView({ behavior: "smooth", block: "start" });
    } else {
      window.location.hash = "jobs";
    }
  });

  // Upload triggers
  dom.pickFileBtn.addEventListener("click", (evt) => {
    evt.stopPropagation();
    dom.fileInput.click();
  });

  dom.cameraBtn.addEventListener("click", (evt) => {
    evt.stopPropagation();
    dom.cameraInput.click();
  });

  dom.dropzone.addEventListener("click", () => dom.fileInput.click());
  dom.dropzone.addEventListener("keydown", (evt) => {
    if (evt.key === "Enter" || evt.key === " ") {
      evt.preventDefault();
      dom.fileInput.click();
    }
  });

  dom.fileInput.addEventListener("change", () => {
    if (dom.fileInput.files?.length) {
      enqueueFilesForUpload(dom.fileInput.files);
      dom.fileInput.value = "";
    }
  });

  dom.cameraInput.addEventListener("change", () => {
    if (dom.cameraInput.files?.length) {
      enqueueFilesForUpload(dom.cameraInput.files);
      dom.cameraInput.value = "";
    }
  });

  // Drag & Drop (Dropzone + Window)
  window.addEventListener("dragenter", (evt) => {
    if (!evt.dataTransfer?.types?.includes("Files")) return;
    evt.preventDefault();
    dragDepth += 1;
    dom.dragOverlay.classList.remove("hidden");
  });

  window.addEventListener("dragover", (evt) => {
    if (!evt.dataTransfer?.types?.includes("Files")) return;
    evt.preventDefault();
    evt.dataTransfer.dropEffect = "copy";
  });

  window.addEventListener("dragleave", (evt) => {
    if (!evt.dataTransfer?.types?.includes("Files")) return;
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) {
      dom.dragOverlay.classList.add("hidden");
    }
  });

  window.addEventListener("drop", (evt) => {
    if (!evt.dataTransfer?.files?.length) return;
    evt.preventDefault();
    dragDepth = 0;
    dom.dragOverlay.classList.add("hidden");
    dom.dropzone.classList.remove("drag-over");
    enqueueFilesForUpload(evt.dataTransfer.files);
  });

  // Clipboard paste (images/files)
  window.addEventListener("paste", (evt) => {
    const files = evt.clipboardData?.files;
    if (files && files.length > 0 && dom.loginModal.classList.contains("hidden")) {
      enqueueFilesForUpload(files);
    }
  });

  // Mobile settings collapse toggle
  dom.settingsToggleBtn.addEventListener("click", () => {
    if (window.matchMedia("(min-width: 920px)").matches) return;
    const isCollapsed = dom.settingsCard.classList.contains("collapsed");
    setSettingsCollapsed(!isCollapsed);
  });

  // Printer select
  dom.printerSelect.addEventListener("change", () => {
    const name = dom.printerSelect.value;
    if (!name || name === state.selectedPrinter) return;
    state.selectedPrinter = name;
    renderPrinterMeta();
    loadCapabilitiesForPrinter(name);
  });

  // Settings: selects
  dom.paperSelect.addEventListener("change", () => {
    if (!state.settings) return;
    state.settings.paper_id = Number.parseInt(dom.paperSelect.value, 10);
    onSettingMutated();
  });

  dom.duplexSelect.addEventListener("change", () => {
    if (!state.settings) return;
    state.settings.duplex = dom.duplexSelect.value;
    onSettingMutated({ triggerPreview: Boolean(getAdvancedPayload(state.selectedPrinter)) });
  });

  dom.binSelect.addEventListener("change", () => {
    if (!state.settings) return;
    state.settings.bin_id = dom.binSelect.value === "" ? null : Number.parseInt(dom.binSelect.value, 10);
    onSettingMutated({ triggerPreview: Boolean(getAdvancedPayload(state.selectedPrinter)) });
  });

  dom.mediaTypeSelect.addEventListener("change", () => {
    if (!state.settings) return;
    state.settings.media_type_id =
      dom.mediaTypeSelect.value === "" ? null : Number.parseInt(dom.mediaTypeSelect.value, 10);
    onSettingMutated({ triggerPreview: Boolean(getAdvancedPayload(state.selectedPrinter)) });
  });

  dom.dpiSelect.addEventListener("change", () => {
    if (!state.settings) return;
    state.settings.dpi = dom.dpiSelect.value === "" ? null : Number.parseInt(dom.dpiSelect.value, 10);
    onSettingMutated();
  });

  // Settings: segmented groups (orientation, color, fit, align)
  for (const group of document.querySelectorAll(".segmented[data-setting]")) {
    group.addEventListener("click", (evt) => {
      const btn = evt.target.closest(".seg-btn");
      if (!btn || btn.disabled || !state.settings) return;
      const key = group.dataset.setting;
      const val = btn.dataset.value;
      if (state.settings[key] === val) return;
      state.settings[key] = val;
      setSegmentedValue(key, val);
      onSettingMutated();
    });
  }

  // Settings: copies stepper + input
  const applyCopies = (nextVal) => {
    if (!state.settings) return;
    const max = Math.max(1, Number.parseInt(state.capabilities?.max_copies, 10) || 10);
    const parsed = Number.parseInt(nextVal, 10);
    const clamped = Number.isFinite(parsed) ? Math.max(1, Math.min(max, parsed)) : 1;
    state.settings.copies = clamped;
    dom.copiesInput.value = String(clamped);
    updateCopiesStepperButtons();
    onSettingMutated({ triggerPreview: false });
  };

  dom.copiesDecBtn.addEventListener("click", () => applyCopies((state.settings?.copies || 1) - 1));
  dom.copiesIncBtn.addEventListener("click", () => applyCopies((state.settings?.copies || 1) + 1));
  dom.copiesInput.addEventListener("change", () => applyCopies(dom.copiesInput.value));
  dom.copiesInput.addEventListener("input", () => {
    const v = Number.parseInt(dom.copiesInput.value, 10);
    if (Number.isFinite(v) && v >= 1 && state.settings) {
      const max = Math.max(1, Number.parseInt(state.capabilities?.max_copies, 10) || 10);
      state.settings.copies = Math.min(max, v);
      updateCopiesStepperButtons();
      onSettingMutated({ triggerPreview: false });
    }
  });

  // Settings: collate
  dom.collateCheckbox.addEventListener("change", () => {
    if (!state.settings) return;
    state.settings.collate = dom.collateCheckbox.checked;
    onSettingMutated({ triggerPreview: false });
  });

  // Settings: page ranges
  dom.pageRangesInput.addEventListener("input", () => {
    const valid = validatePageRanges();
    updateSummariesAndButtons();
    if (valid && getActiveFile() && state.settings) {
      schedulePreview();
    }
  });

  dom.pageRangesInput.addEventListener("blur", () => {
    if (state.pageRangeState.valid && state.pageRangeState.normalized !== dom.pageRangesInput.value) {
      dom.pageRangesInput.value = state.pageRangeState.normalized;
      validatePageRanges();
    }
  });

  // Settings: margin_mm
  dom.marginInput.addEventListener("input", () => {
    if (!state.settings) return;
    const raw = Number(dom.marginInput.value);
    if (!Number.isFinite(raw) || raw < 0) return;
    state.settings.margin_mm = Math.min(100, raw);
    onSettingMutated();
  });

  dom.marginInput.addEventListener("blur", () => {
    if (!state.settings) return;
    const raw = Number(dom.marginInput.value);
    const clamped = Number.isFinite(raw) ? Math.max(0, Math.min(100, raw)) : 0;
    state.settings.margin_mm = clamped;
    dom.marginInput.value = String(clamped);
    onSettingMutated();
  });

  // Preview toolbar
  dom.showPrintableCheckbox.addEventListener("change", () => {
    state.showPrintable = dom.showPrintableCheckbox.checked;
    dom.previewViewport.classList.toggle("hide-printable", !state.showPrintable);
    if (state.lightboxOpen) renderLightbox();
  });

  dom.previewViewModeGroup.addEventListener("click", (evt) => {
    const btn = evt.target.closest(".seg-btn");
    if (!btn) return;
    const mode = btn.dataset.viewMode;
    if (!mode || mode === state.previewViewMode) return;
    state.previewViewMode = mode;
    for (const b of dom.previewViewModeGroup.querySelectorAll(".seg-btn")) {
      const active = b.dataset.viewMode === mode;
      b.classList.toggle("active", active);
      b.setAttribute("aria-pressed", String(active));
    }
    renderPreview();
  });

  dom.prevPageBtn.addEventListener("click", () => {
    if (state.previewSingleIndex > 0) {
      state.previewSingleIndex -= 1;
      renderPreview();
    }
  });

  dom.nextPageBtn.addEventListener("click", () => {
    const total = state.preview?.pages?.length || 0;
    if (state.previewSingleIndex < total - 1) {
      state.previewSingleIndex += 1;
      renderPreview();
    }
  });

  dom.retryPreviewBtn.addEventListener("click", () => requestPreviewNow());

  // Print buttons
  dom.desktopPrintBtn.addEventListener("click", handlePrintSubmit);
  dom.mobilePrintBtn.addEventListener("click", handlePrintSubmit);

  // Jobs refresh
  dom.refreshJobsBtn.addEventListener("click", () => refreshJobs());

  // Lightbox controls
  dom.lightboxCloseBtn.addEventListener("click", closeLightbox);
  dom.lightboxStage.addEventListener("click", (evt) => {
    if (evt.target === dom.lightboxStage) closeLightbox();
  });
  dom.lightboxZoomInBtn.addEventListener("click", () => {
    state.lightboxZoom = Math.min(2.5, Number((state.lightboxZoom + 0.25).toFixed(2)));
    renderLightbox();
  });
  dom.lightboxZoomOutBtn.addEventListener("click", () => {
    state.lightboxZoom = Math.max(0.5, Number((state.lightboxZoom - 0.25).toFixed(2)));
    renderLightbox();
  });
  dom.lightboxZoomResetBtn.addEventListener("click", () => {
    state.lightboxZoom = 1;
    renderLightbox();
  });
  dom.lightboxPrevBtn.addEventListener("click", () => {
    if (state.lightboxIndex > 0) {
      state.lightboxIndex -= 1;
      renderLightbox();
    }
  });
  dom.lightboxNextBtn.addEventListener("click", () => {
    const total = state.preview?.pages?.length || 0;
    if (state.lightboxIndex < total - 1) {
      state.lightboxIndex += 1;
      renderLightbox();
    }
  });

  window.addEventListener("keydown", (evt) => {
    if (!state.lightboxOpen) return;
    if (evt.key === "Escape") closeLightbox();
    else if (evt.key === "ArrowLeft" && state.lightboxIndex > 0) {
      state.lightboxIndex -= 1;
      renderLightbox();
    } else if (
      evt.key === "ArrowRight" &&
      state.preview?.pages &&
      state.lightboxIndex < state.preview.pages.length - 1
    ) {
      state.lightboxIndex += 1;
      renderLightbox();
    } else if (evt.key === "+" || evt.key === "=") {
      state.lightboxZoom = Math.min(2.5, Number((state.lightboxZoom + 0.25).toFixed(2)));
      renderLightbox();
    } else if (evt.key === "-") {
      state.lightboxZoom = Math.max(0.5, Number((state.lightboxZoom - 0.25).toFixed(2)));
      renderLightbox();
    }
  });

  window.addEventListener("resize", () => {
    if (state.lightboxOpen) renderLightbox();
  });

  // Login modal
  dom.loginForm.addEventListener("submit", handleLoginSubmit);

  // Page visibility: pause polling when tab hidden, resume immediately when visible
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      stopJobsPolling();
    } else if (state.authenticated && state.jobs.some((j) => isActiveJobStatus(j.status))) {
      refreshJobs({ silent: true });
    }
  });
}

// ==================== Bootstrap ====================

async function initializeData() {
  await Promise.all([loadPrintersList(), refreshJobs({ silent: true })]);
  if (getActiveFile() && state.selectedPrinter && state.settings && state.pageRangeState.valid) {
    requestPreviewNow();
  }
}

function init() {
  if (IS_MOCK_MODE) {
    dom.mockBadge.classList.remove("hidden");
  }

  // 手机竖屏初始默认折叠打印设置，让上传与预览区直接可见；桌面端 CSS 始终展开
  if (!window.matchMedia("(min-width: 920px)").matches) {
    setSettingsCollapsed(true);
  }

  setUnauthorizedHandler(openLoginModal);
  bindEvents();
  updateSummariesAndButtons();
  initializeData();
}

init();
