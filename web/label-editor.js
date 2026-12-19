// WinPrint 简易标签编辑器主逻辑（零构建 ES Module，遵循 DESIGN.md §8）

import {
  ApiError,
  IS_MOCK_MODE,
  createTemplate,
  deleteTemplate,
  fetchDriverPresets,
  fetchJobs,
  fetchLabelSizes,
  fetchPrinterCapabilities,
  fetchPrinters,
  getTemplate,
  listTemplates,
  login,
  printLabel,
  registerUnauthorizedHandler,
  renderLabelPreview,
  updateTemplate,
  uploadImageFile,
} from "./label-api.js";

const DRAFT_STORAGE_KEY = "winprint_label_editor_draft_v1";
const PRINTER_STORAGE_KEY = "winprint_label_editor_printer_v1";
const TEMPLATE_FILTERS_STORAGE_KEY = "winprint_label_template_filters_v1";
const TPL_STEP_PRINTER_STORAGE_KEY = "winprint_label_tpl_printer_v1";
const RIBBON_TAPE_WIDTHS = new Set([6, 12, 18, 24]);
const THUMB_SCALE_TIERS = [4, 6, 8, 10, 12, 16];
const THUMB_MAX_DIM_PX = 960;
const DEFAULT_MAX_COPIES = 10;
const LW_PRINTER_RE = /\blw[-\s]?\d/i;
const PRINTER_MODEL_RE = /\b(?:DL[- ]?\d+[A-Z]*|TM[- ]?[CL]\d+[A-Z]*|LW[- ]?\d+[A-Z]*|L\d{4,}[A-Z]*|SC[- ]?P\d+[A-Z]*)\b/i;
const RENDER_DEBOUNCE_MS = 300;
const INLINE_IMAGE_MAX_BYTES = 128 * 1024;

const TYPE_LABELS = {
  text: "文字",
  barcode: "条码",
  qrcode: "二维码",
  image: "图片",
  rect: "矩形",
  line: "直线",
};

const PRINTER_STATUS_MAP = {
  ready: { label: "就绪", cls: "status-ready" },
  busy: { label: "忙碌", cls: "status-busy" },
  paused: { label: "已暂停", cls: "status-paused" },
  offline: { label: "离线", cls: "status-offline" },
  error: { label: "故障", cls: "status-error" },
  unknown: { label: "未知", cls: "status-unknown" },
};

function createStarterLabel() {
  return {
    version: 1,
    name: "货架商品标签",
    width_mm: 50,
    height_mm: 30,
    dpi: 300,
    background: "#ffffff",
    elements: [
      {
        id: "e1",
        type: "rect",
        x_mm: 1,
        y_mm: 1,
        w_mm: 48,
        h_mm: 28,
        stroke_mm: 0.35,
        stroke: "#111827",
        fill: null,
        radius_mm: 1.5,
        rotate: 0,
      },
      {
        id: "e2",
        type: "text",
        x_mm: 3,
        y_mm: 2.5,
        w_mm: 31,
        h_mm: 7,
        text: "{{name}}",
        font_size_pt: 12,
        bold: true,
        italic: false,
        align: "left",
        valign: "middle",
        color: "#0f172a",
        font: "sans",
        wrap: true,
        shrink_to_fit: true,
        rotate: 0,
      },
      {
        id: "e3",
        type: "text",
        x_mm: 34,
        y_mm: 2.5,
        w_mm: 13.5,
        h_mm: 7,
        text: "¥{{price}}",
        font_size_pt: 12,
        bold: true,
        italic: false,
        align: "right",
        valign: "middle",
        color: "#dc2626",
        font: "sans",
        wrap: false,
        shrink_to_fit: true,
        rotate: 0,
      },
      {
        id: "e4",
        type: "line",
        x_mm: 2.5,
        y_mm: 10.5,
        x2_mm: 47.5,
        y2_mm: 10.5,
        stroke_mm: 0.3,
        stroke: "#64748b",
      },
      {
        id: "e5",
        type: "barcode",
        x_mm: 3,
        y_mm: 12,
        w_mm: 31,
        h_mm: 15,
        symbology: "code128",
        data: "{{sku}}",
        show_text: true,
        rotate: 0,
      },
      {
        id: "e6",
        type: "qrcode",
        x_mm: 35.5,
        y_mm: 13,
        w_mm: 12,
        h_mm: 12,
        data: "https://shop.local/item/{{sku}}",
        ecc: "M",
        rotate: 0,
      },
    ],
  };
}

function createBlankLabel(widthMm = 50, heightMm = 30, dpi = 300) {
  return {
    version: 1,
    name: "新建标签",
    width_mm: widthMm,
    height_mm: heightMm,
    dpi,
    background: "#ffffff",
    elements: [
      {
        id: nextElementId(),
        type: "text",
        x_mm: 3,
        y_mm: 3,
        w_mm: Math.max(10, roundMm(widthMm - 6)),
        h_mm: Math.max(6, Math.min(10, roundMm(heightMm * 0.35))),
        text: "{{title}}",
        font_size_pt: 12,
        bold: true,
        italic: false,
        align: "left",
        valign: "middle",
        color: "#000000",
        font: "sans",
        wrap: true,
        shrink_to_fit: true,
        rotate: 0,
      },
    ],
  };
}

let idCounter = 10;
function nextElementId() {
  idCounter += 1;
  return `e${Date.now().toString(36).slice(-4)}${idCounter}`;
}

function roundMm(val) {
  return Math.round(Number(val) * 100) / 100;
}

function clamp(val, min, max) {
  return Math.min(max, Math.max(min, val));
}

function snapValue(val, step) {
  if (!step || step <= 0) return roundMm(val);
  return roundMm(Math.round(val / step) * step);
}

// ==================== 全局状态 ====================

const state = {
  label: createStarterLabel(),
  templateId: null,
  templateBuiltin: false,
  activeRecommendedPrinters: [],
  activeRecommendedPrinterNames: null,
  recommendBannerDismissed: false,
  templateCategory: "all",
  templateShowAllPrinters: false,
  templateSize: "all",
  templateQuery: "",
  templatesLoaded: false,
  printersLoaded: false,
  dirty: false,
  selectedId: null,
  gridStep: 0.5, // 0 | 0.5 | 1 mm
  zoomMode: "fit", // "fit" | "manual"
  zoomPxPerMm: 8,
  activeInspectorTab: "props", // "props" | "vars" | "print"
  activeMobileTab: "props", // "props" | "elements" | "vars" | "print"
  labelView: "editor", // "editor" | "templates" (from location.hash)
  tplStep: "pick-printer", // "pick-printer" | "browse" (mobile #templates two-step)
  dataMode: "single", // "single" | "batch"
  variables: { name: "蓝牙标签机耗材", price: "39.00", sku: "LBL-5030-01" },
  batchText: "",
  batchHeaders: [],
  batchRecords: [],
  batchIndex: 0,
  printers: [],
  selectedPrinter: "",
  labelSizes: [],
  customSizeRange: null,
  driverPresets: { supported: false, presets: [] },
  selectedPresetId: "",
  copies: 1,
  maxCopies: DEFAULT_MAX_COPIES,
  color: "color",
  templates: [],
  renderWarnings: [],
  renderError: "",
  renderObjectUrl: null,
  renderAbort: null,
  renderTimer: null,
  renderSeq: 0,
  printing: false,
  lastPrintRetry: null,
  imageEmbedSmall: true,
  pendingImageElementId: null,
  dragState: null,
};

// ==================== DOM 引用 ====================

const $ = (id) => document.getElementById(id);

const dom = {
  workspace: $("labelWorkspace"),
  mockBadge: $("labelMockBadge"),
  navDocLink: $("navDocLink"),
  navLabelLink: $("navLabelLink"),
  newTemplateBtn: $("newTemplateBtn"),
  saveTemplateBtn: $("saveTemplateBtn"),
  saveTemplateBtnLabel: $("saveTemplateBtnLabel"),
  saveAsTemplateBtn: $("saveAsTemplateBtn"),
  refreshTemplatesBtn: $("refreshTemplatesBtn"),
  headerPrintBtn: $("headerPrintBtn"),
  elementPalette: $("elementPalette"),
  layerCountBadge: $("layerCountBadge"),
  layerList: $("layerList"),
  layerEmpty: $("layerEmpty"),
  draftNotice: $("draftNotice"),
  draftNoticeText: $("draftNoticeText"),
  templateLibraryCard: $("templateLibraryCard"),
  tplPrinterStep: $("tplPrinterStep"),
  tplLabelPrintersGrid: $("tplLabelPrintersGrid"),
  tplNoLabelPrintersHint: $("tplNoLabelPrintersHint"),
  tplOtherPrintersWrap: $("tplOtherPrintersWrap"),
  tplOtherPrintersSummary: $("tplOtherPrintersSummary"),
  tplOtherPrintersGrid: $("tplOtherPrintersGrid"),
  tplBrowseAllBtn: $("tplBrowseAllBtn"),
  tplBrowseStep: $("tplBrowseStep"),
  tplSelectedPrinterBar: $("tplSelectedPrinterBar"),
  tplBackToPrintersBtn: $("tplBackToPrintersBtn"),
  tplSelectedPrinterName: $("tplSelectedPrinterName"),
  tplSelectedPrinterStatus: $("tplSelectedPrinterStatus"),
  templateCountBadge: $("templateCountBadge"),
  templateSearchInput: $("templateSearchInput"),
  templateSearchClear: $("templateSearchClear"),
  templateSizeFilter: $("templateSizeFilter"),
  templateShowAllPrinters: $("templateShowAllPrinters"),
  templateCategoryBar: $("templateCategoryBar"),
  templateFilterStatus: $("templateFilterStatus"),
  templateFilterCountText: $("templateFilterCountText"),
  templateClearFiltersInlineBtn: $("templateClearFiltersInlineBtn"),
  templateList: $("templateList"),
  templateEmpty: $("templateEmpty"),
  templateEmptyText: $("templateEmptyText"),
  templateClearFiltersBtn: $("templateClearFiltersBtn"),
  templateEmptyShowAllBtn: $("templateEmptyShowAllBtn"),
  labelNameInput: $("labelNameInput"),
  builtinReadonlyBadge: $("builtinReadonlyBadge"),
  canvasSizeBadge: $("canvasSizeBadge"),
  gridSnapGroup: $("gridSnapGroup"),
  zoomOutBtn: $("zoomOutBtn"),
  zoomFitBtn: $("zoomFitBtn"),
  zoomInBtn: $("zoomInBtn"),
  layerUpBtn: $("layerUpBtn"),
  layerDownBtn: $("layerDownBtn"),
  duplicateElBtn: $("duplicateElBtn"),
  deleteElBtn: $("deleteElBtn"),
  renderWarningsBanner: $("renderWarningsBanner"),
  printerRecommendBanner: $("printerRecommendBanner"),
  printerRecommendText: $("printerRecommendText"),
  printerRecommendDismiss: $("printerRecommendDismiss"),
  canvasStage: $("canvasStage"),
  labelPaperShell: $("labelPaperShell"),
  labelRenderImg: $("labelRenderImg"),
  canvasGridOverlay: $("canvasGridOverlay"),
  canvasOverlay: $("canvasOverlay"),
  renderSpinner: $("renderSpinner"),
  selectionCoords: $("selectionCoords"),
  batchPreviewNav: $("batchPreviewNav"),
  batchPrevBtn: $("batchPrevBtn"),
  batchNavIndicator: $("batchNavIndicator"),
  batchNextBtn: $("batchNextBtn"),
  mobileEditorTabs: $("mobileEditorTabs"),
  inspectorTabs: $("inspectorTabs"),
  varCountPill: $("varCountPill"),
  tabProps: $("tabProps"),
  tabVars: $("tabVars"),
  tabPrint: $("tabPrint"),
  propsEmpty: $("propsEmpty"),
  propsForm: $("propsForm"),
  dataModeGroup: $("dataModeGroup"),
  singleVarsSection: $("singleVarsSection"),
  singleVarsEmpty: $("singleVarsEmpty"),
  singleVarsForm: $("singleVarsForm"),
  batchVarsSection: $("batchVarsSection"),
  batchCsvInput: $("batchCsvInput"),
  fillSampleCsvBtn: $("fillSampleCsvBtn"),
  clearCsvBtn: $("clearCsvBtn"),
  batchSummary: $("batchSummary"),
  batchPreviewTableWrap: $("batchPreviewTableWrap"),
  labelPrinterSelect: $("labelPrinterSelect"),
  refreshLabelPrintersBtn: $("refreshLabelPrintersBtn"),
  labelPrinterMeta: $("labelPrinterMeta"),
  labelPrinterStatus: $("labelPrinterStatus"),
  labelPrinterKindBadge: $("labelPrinterKindBadge"),
  labelPrinterExtra: $("labelPrinterExtra"),
  labelSizePresetSelect: $("labelSizePresetSelect"),
  labelCustomRangeHint: $("labelCustomRangeHint"),
  labelWidthInput: $("labelWidthInput"),
  labelHeightInput: $("labelHeightInput"),
  labelDpiSelect: $("labelDpiSelect"),
  labelBgInput: $("labelBgInput"),
  labelBgText: $("labelBgText"),
  labelColorGroup: $("labelColorGroup"),
  labelCopiesDec: $("labelCopiesDec"),
  labelCopiesInput: $("labelCopiesInput"),
  labelCopiesInc: $("labelCopiesInc"),
  labelPresetGroup: $("labelPresetGroup"),
  labelPresetSelect: $("labelPresetSelect"),
  desktopPrintMismatch: $("desktopPrintMismatch"),
  labelPrintSummary: $("labelPrintSummary"),
  printLabelBtn: $("printLabelBtn"),
  printResultCard: $("printResultCard"),
  labelMobilePrintBar: $("labelMobilePrintBar"),
  mobileLabelSummary: $("mobileLabelSummary"),
  mobileLabelPrinter: $("mobileLabelPrinter"),
  mobilePrintMismatch: $("mobilePrintMismatch"),
  mobilePrintLabelBtn: $("mobilePrintLabelBtn"),
  labelImageFileInput: $("labelImageFileInput"),
  loginModal: $("loginModal"),
  loginForm: $("loginForm"),
  loginPasswordInput: $("loginPasswordInput"),
  loginError: $("loginError"),
  loginSubmitBtn: $("loginSubmitBtn"),
  toastContainer: $("toastContainer"),
};

// ==================== Toast 与错误处理 ====================

function showToast(message, type = "info", duration = 3400) {
  if (!dom.toastContainer) return;
  const el = document.createElement("div");
  el.className = `toast toast-${type}`;
  el.textContent = message;
  dom.toastContainer.appendChild(el);
  window.setTimeout(() => {
    el.remove();
  }, duration);
}

function getErrMsg(err) {
  if (err instanceof ApiError) return err.detail || err.message;
  if (err instanceof Error) return err.message;
  return String(err || "操作失败");
}

// ==================== 本地草稿持久化 ====================

function saveDraft() {
  state.lastPrintRetry = null;
  try {
    const payload = {
      label: state.label,
      templateId: state.templateId,
      templateBuiltin: state.templateBuiltin,
      activeRecommendedPrinters: state.activeRecommendedPrinters,
      activeRecommendedPrinterNames: state.activeRecommendedPrinterNames,
      variables: state.variables,
      dataMode: state.dataMode,
      batchText: state.batchText,
      savedAt: Date.now(),
    };
    window.localStorage.setItem(DRAFT_STORAGE_KEY, JSON.stringify(payload));
    if (dom.draftNotice) {
      dom.draftNotice.classList.remove("hidden");
      const now = new Date();
      const hh = String(now.getHours()).padStart(2, "0");
      const mm = String(now.getMinutes()).padStart(2, "0");
      const ss = String(now.getSeconds()).padStart(2, "0");
      dom.draftNoticeText.textContent = `草稿已自动保存 · ${hh}:${mm}:${ss}`;
    }
  } catch {
    // ignore quota error
  }
}

function restoreDraftIfAny() {
  try {
    const raw = window.localStorage.getItem(DRAFT_STORAGE_KEY);
    if (!raw) return false;
    const parsed = JSON.parse(raw);
    if (parsed && parsed.label && Array.isArray(parsed.label.elements)) {
      state.label = normalizeLabel(parsed.label);
      state.templateId = parsed.templateId || null;
      state.templateBuiltin = Boolean(parsed.templateBuiltin);
      state.activeRecommendedPrinters = Array.isArray(parsed.activeRecommendedPrinters)
        ? parsed.activeRecommendedPrinters
        : [];
      state.activeRecommendedPrinterNames = Array.isArray(parsed.activeRecommendedPrinterNames)
        ? parsed.activeRecommendedPrinterNames
        : null;
      if (parsed.variables && typeof parsed.variables === "object") {
        state.variables = { ...parsed.variables };
      }
      if (parsed.dataMode === "batch" || parsed.dataMode === "single") {
        state.dataMode = parsed.dataMode;
      }
      if (typeof parsed.batchText === "string") {
        state.batchText = parsed.batchText;
      }
      return true;
    }
  } catch {
    // ignore corrupt draft
  }
  return false;
}

function normalizeHexColor(val, fallback = "#000000") {
  if (typeof val !== "string") return fallback;
  const trimmed = val.trim();
  if (/^#[0-9a-fA-F]{6}$/.test(trimmed)) return trimmed.toLowerCase();
  if (/^#[0-9a-fA-F]{3}$/.test(trimmed)) {
    const [, r, g, b] = trimmed;
    return `#${r}${r}${g}${g}${b}${b}`.toLowerCase();
  }
  return fallback;
}

function normalizeRotate(val) {
  const n = Math.round(Number(val) || 0);
  return n === 90 || n === 180 || n === 270 ? n : 0;
}

function sanitizeElementForPayload(el) {
  const base = {
    id: String(el.id || nextElementId()),
    type: el.type,
    x_mm: Number.isFinite(Number(el.x_mm)) ? roundMm(Number(el.x_mm)) : 0,
    y_mm: Number.isFinite(Number(el.y_mm)) ? roundMm(Number(el.y_mm)) : 0,
  };
  if (el.type === "line") {
    return {
      ...base,
      x2_mm: Number.isFinite(Number(el.x2_mm)) ? roundMm(Number(el.x2_mm)) : base.x_mm + 10,
      y2_mm: Number.isFinite(Number(el.y2_mm)) ? roundMm(Number(el.y2_mm)) : base.y_mm,
      stroke_mm: clamp(Number(el.stroke_mm) || 0.3, 0.05, 50),
      stroke: normalizeHexColor(el.stroke, "#000000"),
    };
  }
  const box = {
    ...base,
    w_mm: clamp(Number(el.w_mm) || 10, 0.5, 3276.7),
    h_mm: clamp(Number(el.h_mm) || 10, 0.5, 3276.7),
    rotate: normalizeRotate(el.rotate),
  };
  if (el.type === "text") {
    return {
      ...box,
      text: String(el.text ?? ""),
      font_size_pt: clamp(Number(el.font_size_pt) || 12, 1, 500),
      bold: Boolean(el.bold),
      italic: Boolean(el.italic),
      align: ["left", "center", "right"].includes(el.align) ? el.align : "left",
      valign: ["top", "middle", "bottom"].includes(el.valign) ? el.valign : "top",
      color: normalizeHexColor(el.color, "#000000"),
      font: ["sans", "serif", "mono"].includes(el.font) ? el.font : "sans",
      wrap: el.wrap !== false,
      shrink_to_fit: el.shrink_to_fit !== false,
    };
  }
  if (el.type === "barcode") {
    const syms = ["code128", "ean13", "ean8", "upca", "code39", "itf"];
    return {
      ...box,
      symbology: syms.includes(el.symbology) ? el.symbology : "code128",
      data: String(el.data ?? ""),
      show_text: el.show_text !== false,
    };
  }
  if (el.type === "qrcode") {
    return {
      ...box,
      data: String(el.data ?? ""),
      ecc: ["L", "M", "Q", "H"].includes(el.ecc) ? el.ecc : "M",
    };
  }
  if (el.type === "image") {
    return {
      ...box,
      src: String(el.src ?? ""),
      fit: ["contain", "cover", "stretch"].includes(el.fit) ? el.fit : "contain",
    };
  }
  if (el.type === "rect") {
    return {
      ...box,
      stroke_mm: clamp(Number.isFinite(Number(el.stroke_mm)) ? Number(el.stroke_mm) : 0.3, 0, 50),
      stroke: normalizeHexColor(el.stroke, "#000000"),
      fill: el.fill ? normalizeHexColor(el.fill, "#f1f5f9") : null,
      radius_mm: clamp(Number(el.radius_mm) || 0, 0, 100),
    };
  }
  return box;
}

function buildStrictLabelPayload(label = state.label, { skipEmptyImages = false } = {}) {
  const rawEls = Array.isArray(label?.elements) ? label.elements : [];
  const elements = [];
  for (const el of rawEls) {
    if (!el || typeof el !== "object") continue;
    if (skipEmptyImages && el.type === "image" && !el.src) continue;
    elements.push(sanitizeElementForPayload(el));
  }
  const cleanName = String(label?.name || "").trim().slice(0, 256) || "未命名标签";
  return {
    version: 1,
    name: cleanName,
    width_mm: roundMm(clamp(Number(label?.width_mm) || 50, 1, 3276.7)),
    height_mm: roundMm(clamp(Number(label?.height_mm) || 30, 1, 3276.7)),
    dpi: clamp(Math.round(Number(label?.dpi) || 300), 1, 2400),
    background: normalizeHexColor(label?.background, "#ffffff"),
    elements,
  };
}

function normalizeLabel(raw) {
  const width = clamp(Number(raw?.width_mm) || 50, 1, 3276.7);
  const height = clamp(Number(raw?.height_mm) || 30, 1, 3276.7);
  const dpi = clamp(Math.round(Number(raw?.dpi) || 300), 1, 2400);
  const elements = Array.isArray(raw?.elements) ? raw.elements.map((el) => ({ ...el })) : [];
  return {
    version: 1,
    name: String(raw?.name || "未命名标签").slice(0, 80),
    width_mm: roundMm(width),
    height_mm: roundMm(height),
    dpi,
    background: normalizeHexColor(raw?.background, "#ffffff"),
    elements,
  };
}

// ==================== 变量识别与 CSV/TSV 解析 ====================

function extractVariables(label) {
  const seen = new Set();
  const list = [];
  const scan = (str) => {
    if (typeof str !== "string") return;
    const re = /\{\{\s*([^{}]+?)\s*\}\}/g;
    let m;
    while ((m = re.exec(str)) !== null) {
      if (!seen.has(m[1])) {
        seen.add(m[1]);
        list.push(m[1]);
      }
    }
  };
  for (const el of label.elements || []) {
    if (el.type === "text") scan(el.text);
    else if (el.type === "barcode") scan(el.data);
    else if (el.type === "qrcode") scan(el.data);
  }
  return list;
}

function parseDelimitedText(text) {
  const trimmed = String(text || "").replace(/\r\n/g, "\n").replace(/\r/g, "\n").trim();
  if (!trimmed) return { headers: [], records: [] };

  const firstLine = trimmed.split("\n", 1)[0];
  const delimiter = firstLine.includes("\t") ? "\t" : ",";

  const rows = [];
  let row = [];
  let cell = "";
  let inQuotes = false;

  for (let i = 0; i < trimmed.length; i += 1) {
    const ch = trimmed[i];
    if (inQuotes) {
      if (ch === '"') {
        if (trimmed[i + 1] === '"') {
          cell += '"';
          i += 1;
        } else {
          inQuotes = false;
        }
      } else {
        cell += ch;
      }
    } else if (ch === '"') {
      inQuotes = true;
    } else if (ch === delimiter) {
      row.push(cell);
      cell = "";
    } else if (ch === "\n") {
      row.push(cell);
      rows.push(row);
      row = [];
      cell = "";
    } else {
      cell += ch;
    }
  }
  row.push(cell);
  rows.push(row);

  const nonEmptyRows = rows.filter((r) => r.some((c) => c.trim() !== ""));
  if (nonEmptyRows.length < 1) return { headers: [], records: [] };

  const headers = nonEmptyRows[0].map((h) => h.trim()).filter(Boolean);
  if (headers.length === 0) return { headers: [], records: [] };

  const records = [];
  for (let i = 1; i < nonEmptyRows.length; i += 1) {
    const values = nonEmptyRows[i];
    const rec = {};
    for (let c = 0; c < headers.length; c += 1) {
      rec[headers[c]] = (values[c] ?? "").trim();
    }
    records.push(rec);
  }
  return { headers, records };
}

function getActivePreviewVariables() {
  if (state.dataMode === "batch" && state.batchRecords.length > 0) {
    const idx = clamp(state.batchIndex, 0, state.batchRecords.length - 1);
    return state.batchRecords[idx] || {};
  }
  const vars = {};
  for (const name of extractVariables(state.label)) {
    if (state.variables[name] != null && state.variables[name] !== "") {
      vars[name] = state.variables[name];
    }
  }
  return vars;
}

// ==================== 元素操作 ====================

function getSelectedElement() {
  if (!state.selectedId) return null;
  return state.label.elements.find((e) => e.id === state.selectedId) || null;
}

function getSelectedIndex() {
  if (!state.selectedId) return -1;
  return state.label.elements.findIndex((e) => e.id === state.selectedId);
}

function createElementOfType(type) {
  const lw = state.label.width_mm;
  const lh = state.label.height_mm;
  const id = nextElementId();
  const cx = roundMm(lw / 2);
  const cy = roundMm(lh / 2);

  if (type === "text") {
    const w = roundMm(Math.min(lw * 0.65, 32));
    const h = roundMm(Math.min(lh * 0.28, 8));
    return {
      id,
      type: "text",
      x_mm: roundMm(Math.max(1, cx - w / 2)),
      y_mm: roundMm(Math.max(1, cy - h / 2)),
      w_mm: w,
      h_mm: h,
      text: "新文字",
      font_size_pt: 11,
      bold: false,
      italic: false,
      align: "left",
      valign: "middle",
      color: "#000000",
      font: "sans",
      wrap: true,
      shrink_to_fit: true,
      rotate: 0,
    };
  }
  if (type === "barcode") {
    const w = roundMm(Math.min(lw * 0.72, 36));
    const h = roundMm(Math.min(lh * 0.42, 14));
    return {
      id,
      type: "barcode",
      x_mm: roundMm(Math.max(1, cx - w / 2)),
      y_mm: roundMm(Math.max(1, cy - h / 2)),
      w_mm: w,
      h_mm: h,
      symbology: "code128",
      data: "{{sku}}",
      show_text: true,
      rotate: 0,
    };
  }
  if (type === "qrcode") {
    const side = roundMm(Math.min(lw * 0.35, lh * 0.55, 16));
    return {
      id,
      type: "qrcode",
      x_mm: roundMm(Math.max(1, cx - side / 2)),
      y_mm: roundMm(Math.max(1, cy - side / 2)),
      w_mm: side,
      h_mm: side,
      data: "https://example.com/{{sku}}",
      ecc: "M",
      rotate: 0,
    };
  }
  if (type === "image") {
    const side = roundMm(Math.min(lw * 0.35, lh * 0.5, 14));
    return {
      id,
      type: "image",
      x_mm: roundMm(Math.max(1, cx - side / 2)),
      y_mm: roundMm(Math.max(1, cy - side / 2)),
      w_mm: side,
      h_mm: side,
      src: "",
      fit: "contain",
      rotate: 0,
    };
  }
  if (type === "rect") {
    const w = roundMm(Math.min(lw * 0.5, 22));
    const h = roundMm(Math.min(lh * 0.45, 12));
    return {
      id,
      type: "rect",
      x_mm: roundMm(Math.max(1, cx - w / 2)),
      y_mm: roundMm(Math.max(1, cy - h / 2)),
      w_mm: w,
      h_mm: h,
      stroke_mm: 0.35,
      stroke: "#000000",
      fill: null,
      radius_mm: 1,
      rotate: 0,
    };
  }
  // line
  const margin = Math.min(4, lw * 0.1);
  return {
    id,
    type: "line",
    x_mm: roundMm(margin),
    y_mm: cy,
    x2_mm: roundMm(lw - margin),
    y2_mm: cy,
    stroke_mm: 0.35,
    stroke: "#000000",
  };
}

function addElement(type) {
  const el = createElementOfType(type);
  state.label.elements.push(el);
  state.selectedId = el.id;
  state.dirty = true;
  if (window.innerWidth < 1080) {
    setMobileTab("props");
  } else {
    setInspectorTab("props");
  }
  syncAllUI({ rebuildProps: true, triggerRender: true });
}

function selectElement(id) {
  if (state.selectedId === id) return;
  state.selectedId = id;
  renderLayers();
  renderCanvasOverlay();
  renderPropertiesForm();
  updateSelectionButtonsAndCoords();
}

function deleteSelectedElement() {
  const idx = getSelectedIndex();
  if (idx < 0) return;
  state.label.elements.splice(idx, 1);
  state.selectedId = null;
  state.dirty = true;
  syncAllUI({ rebuildProps: true, triggerRender: true });
}

function duplicateSelectedElement() {
  const el = getSelectedElement();
  if (!el) return;
  const copy = structuredClone(el);
  copy.id = nextElementId();
  const offset = state.gridStep > 0 ? Math.max(2, state.gridStep * 2) : 2;
  if (copy.type === "line") {
    copy.x_mm = roundMm(clamp(copy.x_mm + offset, 0, state.label.width_mm));
    copy.y_mm = roundMm(clamp(copy.y_mm + offset, 0, state.label.height_mm));
    copy.x2_mm = roundMm(clamp(copy.x2_mm + offset, 0, state.label.width_mm));
    copy.y2_mm = roundMm(clamp(copy.y2_mm + offset, 0, state.label.height_mm));
  } else {
    copy.x_mm = roundMm(clamp(copy.x_mm + offset, 0, Math.max(0, state.label.width_mm - copy.w_mm)));
    copy.y_mm = roundMm(clamp(copy.y_mm + offset, 0, Math.max(0, state.label.height_mm - copy.h_mm)));
  }
  state.label.elements.push(copy);
  state.selectedId = copy.id;
  state.dirty = true;
  syncAllUI({ rebuildProps: true, triggerRender: true });
}

function moveSelectedLayer(delta) {
  const idx = getSelectedIndex();
  if (idx < 0) return;
  const target = idx + delta;
  if (target < 0 || target >= state.label.elements.length) return;
  const [item] = state.label.elements.splice(idx, 1);
  state.label.elements.splice(target, 0, item);
  state.dirty = true;
  syncAllUI({ rebuildProps: false, triggerRender: true });
}

function nudgeSelected(dx, dy) {
  const el = getSelectedElement();
  if (!el) return;
  if (el.type === "line") {
    el.x_mm = roundMm(clamp(el.x_mm + dx, 0, state.label.width_mm));
    el.y_mm = roundMm(clamp(el.y_mm + dy, 0, state.label.height_mm));
    el.x2_mm = roundMm(clamp(el.x2_mm + dx, 0, state.label.width_mm));
    el.y2_mm = roundMm(clamp(el.y2_mm + dy, 0, state.label.height_mm));
  } else {
    el.x_mm = roundMm(clamp(el.x_mm + dx, 0, Math.max(0, state.label.width_mm - el.w_mm)));
    el.y_mm = roundMm(clamp(el.y_mm + dy, 0, Math.max(0, state.label.height_mm - el.h_mm)));
  }
  state.dirty = true;
  renderCanvasOverlay();
  syncGeometryInputsInPropsForm(el);
  updateSelectionButtonsAndCoords();
  saveDraft();
  scheduleRender();
}

// ==================== 画布尺寸与服务端渲染 ====================

function computeEffectivePxPerMm() {
  if (state.zoomMode === "manual") {
    return clamp(state.zoomPxPerMm, 2, 24);
  }
  const rect = dom.canvasStage.getBoundingClientRect();
  const availW = Math.max(220, rect.width - 44);
  const availH = Math.max(150, (window.innerWidth < 1080 ? 260 : rect.height) - 44);
  const pxW = availW / Math.max(5, state.label.width_mm);
  const pxH = availH / Math.max(5, state.label.height_mm);
  return clamp(Math.min(pxW, pxH), 2.5, 16);
}

function updateCanvasShellSize() {
  const pxPerMm = computeEffectivePxPerMm();
  state.zoomPxPerMm = pxPerMm;
  const wPx = Math.round(state.label.width_mm * pxPerMm);
  const hPx = Math.round(state.label.height_mm * pxPerMm);
  dom.labelPaperShell.style.width = `${wPx}px`;
  dom.labelPaperShell.style.height = `${hPx}px`;
  dom.labelPaperShell.style.background = state.label.background || "#ffffff";

  // Grid overlay
  if (state.gridStep > 0) {
    const stepPx = Math.max(4, state.gridStep * pxPerMm);
    dom.canvasGridOverlay.style.backgroundImage =
      "linear-gradient(to right, rgba(37,99,235,0.12) 1px, transparent 1px), linear-gradient(to bottom, rgba(37,99,235,0.12) 1px, transparent 1px)";
    dom.canvasGridOverlay.style.backgroundSize = `${stepPx}px ${stepPx}px`;
    dom.canvasGridOverlay.classList.add("visible");
  } else {
    dom.canvasGridOverlay.classList.remove("visible");
  }

  dom.zoomFitBtn.textContent = state.zoomMode === "fit" ? "适应" : `${Math.round((pxPerMm / 8) * 100)}%`;
  dom.canvasSizeBadge.textContent = `${state.label.width_mm}×${state.label.height_mm} mm · ${state.label.dpi} DPI`;
}

function scheduleRender(immediate = false) {
  if (state.renderTimer) {
    window.clearTimeout(state.renderTimer);
    state.renderTimer = null;
  }
  if (immediate) {
    executeRender();
  } else {
    state.renderTimer = window.setTimeout(executeRender, RENDER_DEBOUNCE_MS);
  }
}

function generateIdempotencyKey() {
  if (globalThis.crypto?.randomUUID) {
    return globalThis.crypto.randomUUID();
  }
  const bytes = new Uint8Array(16);
  if (globalThis.crypto?.getRandomValues) {
    globalThis.crypto.getRandomValues(bytes);
  } else {
    for (let i = 0; i < 16; i += 1) bytes[i] = Math.floor(Math.random() * 256);
  }
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

function buildLabelSettings() {
  const settings = { color: state.color };
  if (state.selectedPresetId) {
    settings.preset_id = state.selectedPresetId;
  }
  return settings;
}

async function executeRender() {
  if (state.renderAbort) {
    state.renderAbort.abort();
  }
  const controller = new AbortController();
  state.renderAbort = controller;
  const seq = ++state.renderSeq;

  dom.renderSpinner.classList.remove("hidden");
  const scale = clamp(Math.round(Math.max(8, state.zoomPxPerMm * (window.devicePixelRatio || 1))), 6, 16);

  try {
    const { blob, warnings } = await renderLabelPreview(
      {
        label: buildStrictLabelPayload(state.label, { skipEmptyImages: true }),
        variables: getActivePreviewVariables(),
        scale,
        printer: state.selectedPrinter || null,
        settings: state.selectedPrinter ? buildLabelSettings() : null,
      },
      controller.signal
    );
    if (seq !== state.renderSeq) return;
    if (state.renderObjectUrl) {
      URL.revokeObjectURL(state.renderObjectUrl);
    }
    state.renderObjectUrl = URL.createObjectURL(blob);
    dom.labelRenderImg.src = state.renderObjectUrl;
    state.renderError = "";
    state.renderWarnings = warnings || [];
    renderWarningsBanner();
  } catch (err) {
    if (err?.name === "AbortError") return;
    if (seq !== state.renderSeq) return;
    if (err instanceof ApiError && err.status === 401) return;
    state.renderError = getErrMsg(err);
    state.renderWarnings = [];
    renderWarningsBanner();
  } finally {
    if (seq === state.renderSeq) {
      dom.renderSpinner.classList.add("hidden");
    }
  }
}

function renderWarningsBanner() {
  dom.renderWarningsBanner.innerHTML = "";
  if (state.renderError) {
    dom.renderWarningsBanner.className = "label-warn-banner is-error";
    const head = document.createElement("div");
    head.className = "label-warn-header";
    head.textContent = "预览渲染失败";
    const body = document.createElement("div");
    body.textContent = state.renderError;
    dom.renderWarningsBanner.append(head, body);
    return;
  }
  if (!state.renderWarnings || state.renderWarnings.length === 0) {
    dom.renderWarningsBanner.className = "label-warn-banner hidden";
    return;
  }
  dom.renderWarningsBanner.className = "label-warn-banner";
  const head = document.createElement("div");
  head.className = "label-warn-header";
  head.textContent = `预览提示（${state.renderWarnings.length} 条）`;
  const ul = document.createElement("ul");
  ul.className = "label-warn-list";
  for (const msg of state.renderWarnings) {
    const li = document.createElement("li");
    li.textContent = msg;
    ul.appendChild(li);
  }
  dom.renderWarningsBanner.append(head, ul);
}

// ==================== 画布交互叠加层（点选 / 拖动 / 缩放） ====================

function renderCanvasOverlay() {
  const overlay = dom.canvasOverlay;
  overlay.innerHTML = "";
  const lw = Math.max(1, state.label.width_mm);
  const lh = Math.max(1, state.label.height_mm);

  for (const el of state.label.elements) {
    const isSelected = el.id === state.selectedId;

    if (el.type === "line") {
      const wrap = document.createElement("div");
      wrap.className = "overlay-line-hit";

      const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      svg.setAttribute("class", "overlay-line-svg");
      svg.setAttribute("viewBox", `0 0 ${lw} ${lh}`);
      svg.setAttribute("preserveAspectRatio", "none");

      const hitLine = document.createElementNS("http://www.w3.org/2000/svg", "line");
      hitLine.setAttribute("x1", String(el.x_mm));
      hitLine.setAttribute("y1", String(el.y_mm));
      hitLine.setAttribute("x2", String(el.x2_mm));
      hitLine.setAttribute("y2", String(el.y2_mm));
      hitLine.setAttribute("stroke", isSelected ? "rgba(37,99,235,0.45)" : "transparent");
      hitLine.setAttribute("stroke-width", String(Math.max(2.2, (el.stroke_mm || 0.3) * 4)));
      hitLine.addEventListener("pointerdown", (ev) => startDrag(ev, el, "move"));
      svg.appendChild(hitLine);
      wrap.appendChild(svg);
      overlay.appendChild(wrap);

      if (isSelected) {
        for (const [handle, xKey, yKey] of [
          ["line-start", "x_mm", "y_mm"],
          ["line-end", "x2_mm", "y2_mm"],
        ]) {
          const dot = document.createElement("div");
          dot.className = "overlay-line-endpoint";
          dot.style.left = `${(el[xKey] / lw) * 100}%`;
          dot.style.top = `${(el[yKey] / lh) * 100}%`;
          dot.addEventListener("pointerdown", (ev) => startDrag(ev, el, handle));
          overlay.appendChild(dot);
        }
      }
      continue;
    }

    const box = document.createElement("div");
    const isEmptyImage = el.type === "image" && !el.src;
    box.className = `overlay-el${isSelected ? " selected" : ""}${isEmptyImage ? " empty-image-slot" : ""}`;
    box.dataset.elId = el.id;
    box.style.left = `${(el.x_mm / lw) * 100}%`;
    box.style.top = `${(el.y_mm / lh) * 100}%`;
    box.style.width = `${(el.w_mm / lw) * 100}%`;
    box.style.height = `${(el.h_mm / lh) * 100}%`;
    if (isEmptyImage) {
      box.textContent = "图片";
    }
    box.addEventListener("pointerdown", (ev) => {
      if (ev.target.classList.contains("overlay-handle")) return;
      startDrag(ev, el, "move");
    });

    if (isSelected) {
      for (const h of ["nw", "ne", "sw", "se"]) {
        const handle = document.createElement("div");
        handle.className = "overlay-handle";
        handle.dataset.handle = h;
        handle.addEventListener("pointerdown", (ev) => startDrag(ev, el, h));
        box.appendChild(handle);
      }
    }
    overlay.appendChild(box);
  }
}

function startDrag(ev, el, mode) {
  if (ev.button !== 0) return;
  ev.stopPropagation();
  ev.preventDefault();

  const wasSelected = state.selectedId === el.id;
  state.selectedId = el.id;
  if (!wasSelected) {
    renderLayers();
    renderPropertiesForm();
  }
  dom.canvasOverlay.focus({ preventScroll: true });

  const shellRect = dom.labelPaperShell.getBoundingClientRect();
  state.dragState = {
    pointerId: ev.pointerId,
    elId: el.id,
    mode,
    startX: ev.clientX,
    startY: ev.clientY,
    shellWidth: Math.max(1, shellRect.width),
    shellHeight: Math.max(1, shellRect.height),
    orig: structuredClone(el),
    moved: false,
  };
  renderCanvasOverlay();
  updateSelectionButtonsAndCoords();
  window.addEventListener("pointermove", onPointerMove);
  window.addEventListener("pointerup", onPointerUp);
  window.addEventListener("pointercancel", onPointerUp);
}

function onPointerMove(ev) {
  const drag = state.dragState;
  if (!drag || ev.pointerId !== drag.pointerId) return;
  const el = state.label.elements.find((item) => item.id === drag.elId);
  if (!el) return;

  const dxMm = ((ev.clientX - drag.startX) / drag.shellWidth) * state.label.width_mm;
  const dyMm = ((ev.clientY - drag.startY) / drag.shellHeight) * state.label.height_mm;
  if (Math.abs(dxMm) > 0.05 || Math.abs(dyMm) > 0.05) {
    drag.moved = true;
  }

  const step = ev.altKey ? 0 : state.gridStep;
  const lw = state.label.width_mm;
  const lh = state.label.height_mm;
  const orig = drag.orig;

  if (el.type === "line") {
    if (drag.mode === "move") {
      const nx1 = snapValue(orig.x_mm + dxMm, step);
      const ny1 = snapValue(orig.y_mm + dyMm, step);
      const shiftX = nx1 - orig.x_mm;
      const shiftY = ny1 - orig.y_mm;
      el.x_mm = roundMm(clamp(orig.x_mm + shiftX, 0, lw));
      el.y_mm = roundMm(clamp(orig.y_mm + shiftY, 0, lh));
      el.x2_mm = roundMm(clamp(orig.x2_mm + shiftX, 0, lw));
      el.y2_mm = roundMm(clamp(orig.y2_mm + shiftY, 0, lh));
    } else if (drag.mode === "line-start") {
      el.x_mm = roundMm(clamp(snapValue(orig.x_mm + dxMm, step), 0, lw));
      el.y_mm = roundMm(clamp(snapValue(orig.y_mm + dyMm, step), 0, lh));
    } else if (drag.mode === "line-end") {
      el.x2_mm = roundMm(clamp(snapValue(orig.x2_mm + dxMm, step), 0, lw));
      el.y2_mm = roundMm(clamp(snapValue(orig.y2_mm + dyMm, step), 0, lh));
    }
  } else if (drag.mode === "move") {
    el.x_mm = roundMm(clamp(snapValue(orig.x_mm + dxMm, step), 0, Math.max(0, lw - el.w_mm)));
    el.y_mm = roundMm(clamp(snapValue(orig.y_mm + dyMm, step), 0, Math.max(0, lh - el.h_mm)));
  } else {
    const minSize = 2;
    let left = orig.x_mm;
    let top = orig.y_mm;
    let right = orig.x_mm + orig.w_mm;
    let bottom = orig.y_mm + orig.h_mm;

    if (drag.mode.includes("w")) {
      left = clamp(snapValue(orig.x_mm + dxMm, step), 0, right - minSize);
    }
    if (drag.mode.includes("e")) {
      right = clamp(snapValue(orig.x_mm + orig.w_mm + dxMm, step), left + minSize, lw);
    }
    if (drag.mode.includes("n")) {
      top = clamp(snapValue(orig.y_mm + dyMm, step), 0, bottom - minSize);
    }
    if (drag.mode.includes("s")) {
      bottom = clamp(snapValue(orig.y_mm + orig.h_mm + dyMm, step), top + minSize, lh);
    }
    el.x_mm = roundMm(left);
    el.y_mm = roundMm(top);
    el.w_mm = roundMm(right - left);
    el.h_mm = roundMm(bottom - top);
  }

  renderCanvasOverlay();
  syncGeometryInputsInPropsForm(el);
  updateSelectionButtonsAndCoords();
}

function onPointerUp(ev) {
  const drag = state.dragState;
  if (!drag || ev.pointerId !== drag.pointerId) return;
  window.removeEventListener("pointermove", onPointerMove);
  window.removeEventListener("pointerup", onPointerUp);
  window.removeEventListener("pointercancel", onPointerUp);
  state.dragState = null;

  if (drag.moved) {
    state.dirty = true;
    saveDraft();
    scheduleRender();
  }
}

function updateSelectionButtonsAndCoords() {
  const el = getSelectedElement();
  const idx = getSelectedIndex();
  const total = state.label.elements.length;

  dom.deleteElBtn.disabled = !el;
  dom.duplicateElBtn.disabled = !el;
  dom.layerUpBtn.disabled = !el || idx >= total - 1;
  dom.layerDownBtn.disabled = !el || idx <= 0;

  if (!el) {
    dom.selectionCoords.textContent = "提示：点选元素拖动/缩放，方向键微调（Shift 加大步长）";
  } else if (el.type === "line") {
    dom.selectionCoords.textContent = `直线：(${el.x_mm}, ${el.y_mm}) → (${el.x2_mm}, ${el.y2_mm}) mm`;
  } else {
    dom.selectionCoords.textContent = `${TYPE_LABELS[el.type] || el.type}：X ${el.x_mm} · Y ${el.y_mm} · ${el.w_mm}×${el.h_mm} mm${el.rotate ? ` · ${el.rotate}°` : ""}`;
  }
}

// ==================== 图层与模板列表渲染 ====================

function summarizeElement(el) {
  if (el.type === "text") return el.text || "空文字";
  if (el.type === "barcode") return `${(el.symbology || "code128").toUpperCase()} · ${el.data || ""}`;
  if (el.type === "qrcode") return el.data || "二维码";
  if (el.type === "image") return el.src ? (el.src.startsWith("data:") ? "内嵌图片" : el.src) : "未选择图片";
  if (el.type === "rect") return `${el.w_mm}×${el.h_mm} mm`;
  if (el.type === "line") return `(${el.x_mm},${el.y_mm})→(${el.x2_mm},${el.y2_mm})`;
  return el.id;
}

function renderLayers() {
  const els = state.label.elements;
  dom.layerCountBadge.textContent = String(els.length);
  dom.layerList.innerHTML = "";
  dom.layerEmpty.classList.toggle("hidden", els.length > 0);

  // 顶部图层显示在最前面（数组逆序）
  for (let i = els.length - 1; i >= 0; i -= 1) {
    const el = els[i];
    const li = document.createElement("li");
    li.className = `layer-item${el.id === state.selectedId ? " active" : ""}`;
    li.addEventListener("click", () => selectElement(el.id));

    const tag = document.createElement("span");
    tag.className = "layer-type-tag";
    tag.textContent = TYPE_LABELS[el.type] || el.type;

    const info = document.createElement("div");
    info.className = "layer-label";
    const name = document.createElement("div");
    name.className = "layer-name";
    name.textContent = summarizeElement(el);
    info.appendChild(name);

    li.append(tag, info);
    dom.layerList.appendChild(li);
  }
}

const BUILTIN_CATEGORIES_ORDER = ["食品", "厨房", "冰箱", "药品", "收纳", "衣物", "家电", "线材", "文件", "绿植宠物", "儿童", "通用"];
const MAX_THUMB_CONCURRENCY = 2;
const templateLabelCache = new Map(); // cacheKey -> Promise<{id, label, ...}>
const thumbUrlCache = new Map(); // cacheKey -> string (objectUrl)
const printerSizesCache = new Map(); // lowerPrinterName -> { sizes, customRange } | null
const thumbQueuedKeys = new Set();
const thumbQueue = [];
let thumbInFlight = 0;
let thumbObserver = null;

function saveTemplateFilters() {
  try {
    window.localStorage.setItem(
      TEMPLATE_FILTERS_STORAGE_KEY,
      JSON.stringify({
        showAllPrinters: Boolean(state.templateShowAllPrinters),
        category: state.templateCategory,
        size: state.templateSize,
        query: state.templateQuery,
      })
    );
  } catch {
    // ignore storage errors
  }
}

function restoreTemplateFilters() {
  try {
    const raw = window.localStorage.getItem(TEMPLATE_FILTERS_STORAGE_KEY);
    if (!raw) return;
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object") return;
    if (typeof parsed.showAllPrinters === "boolean") {
      state.templateShowAllPrinters = parsed.showAllPrinters;
    }
    if (dom.templateShowAllPrinters) {
      dom.templateShowAllPrinters.checked = state.templateShowAllPrinters;
    }
    if (typeof parsed.category === "string" && parsed.category) {
      state.templateCategory = parsed.category;
    }
    if (typeof parsed.size === "string" && parsed.size) {
      state.templateSize = parsed.size;
    }
    if (typeof parsed.query === "string") {
      state.templateQuery = parsed.query;
      if (dom.templateSearchInput) dom.templateSearchInput.value = parsed.query;
      if (dom.templateSearchClear) dom.templateSearchClear.classList.toggle("hidden", !parsed.query);
    }
  } catch {
    // ignore corrupt storage
  }
}

function hasActiveSubFilters() {
  return (
    state.templateCategory !== "all" ||
    state.templateSize !== "all" ||
    Boolean(state.templateQuery.trim())
  );
}

function clearTemplateSubFilters() {
  state.templateCategory = "all";
  state.templateSize = "all";
  state.templateQuery = "";
  if (dom.templateSearchInput) dom.templateSearchInput.value = "";
  if (dom.templateSearchClear) dom.templateSearchClear.classList.add("hidden");
  saveTemplateFilters();
  renderTemplateList();
}

function formatDimMm(val) {
  const rounded = roundMm(val);
  return Number.isInteger(rounded) ? String(rounded) : String(rounded);
}

function extractPrinterModel(text) {
  const s = String(text || "").trim();
  if (!s) return "";
  const m = PRINTER_MODEL_RE.exec(s);
  return m ? m[0].toUpperCase().replace(/\s+/g, "-") : s;
}

function getPrinterByName(printerName) {
  const target = String(printerName || "").trim().toLowerCase();
  if (!target) return null;
  return state.printers.find((p) => String(p?.name || "").trim().toLowerCase() === target) || null;
}

function getPrinterShortModel(printerObj) {
  if (!printerObj) return "";
  const raw = String(printerObj.model || "").trim();
  if (raw) return extractPrinterModel(raw);
  const drv = String(printerObj.driver || "").trim();
  if (drv) {
    const m = PRINTER_MODEL_RE.exec(drv);
    if (m) return m[0].toUpperCase().replace(/\s+/g, "-");
  }
  return "";
}

function formatPrinterWithModel(printerName, fallbackModel = "") {
  const cleanName = String(printerName || "").trim();
  const p = getPrinterByName(cleanName);
  const model = getPrinterShortModel(p) || (fallbackModel ? extractPrinterModel(fallbackModel) : "");
  if (!cleanName) return model || "";
  if (model && !cleanName.toLowerCase().includes(model.toLowerCase())) {
    return `${cleanName}（${model}）`;
  }
  return cleanName;
}

function isLwPrinter(printerOrName) {
  const p =
    typeof printerOrName === "string"
      ? getPrinterByName(printerOrName) || { name: printerOrName }
      : printerOrName;
  if (!p) return false;
  const probe = [p.name, p.driver, p.model].filter(Boolean).join(" ");
  return LW_PRINTER_RE.test(probe);
}

function matchesPrinterByModelKeywords(printerOrName, recommendedModels) {
  if (!Array.isArray(recommendedModels) || recommendedModels.length === 0) return false;
  const p =
    typeof printerOrName === "string"
      ? getPrinterByName(printerOrName) || { name: printerOrName }
      : printerOrName;
  if (!p) return false;
  const fields = [p.driver, p.model, p.name]
    .map((v) => String(v || "").trim().toLowerCase())
    .filter(Boolean);
  if (fields.length === 0) return false;

  for (const spec of recommendedModels) {
    const rawSpec = String(spec || "").trim().toLowerCase();
    if (!rawSpec) continue;
    const keyword = extractPrinterModel(spec).toLowerCase();
    for (const field of fields) {
      if (field === rawSpec || field.includes(rawSpec)) return true;
      if (keyword && field.includes(keyword)) return true;
    }
    const pModel = String(p.model || "").trim().toLowerCase();
    if (pModel && rawSpec.includes(pModel)) return true;
  }
  return false;
}

function isLwRibbonTemplate(tpl) {
  const w = Number(tpl?.width_mm);
  const h = Number(tpl?.height_mm);
  if (!Number.isFinite(w) || !Number.isFinite(h) || w <= 0 || h <= 0) return false;
  const rec = Array.isArray(tpl?.recommended_printers) ? tpl.recommended_printers : [];
  const hasLwRec = rec.some((p) => LW_PRINTER_RE.test(String(p || "")));
  const isUserOnLw =
    rec.length === 0 &&
    !state.templateShowAllPrinters &&
    isLwPrinter(state.selectedPrinter);
  if (!hasLwRec && !isUserOnLw) return false;
  const shortSide = Math.min(w, h);
  const rounded = Math.round(shortSide);
  return RIBBON_TAPE_WIDTHS.has(rounded) && Math.abs(shortSide - rounded) < 0.05;
}

function getTemplateSizeBucket(tpl) {
  const w = Number(tpl?.width_mm);
  const h = Number(tpl?.height_mm);
  if (!Number.isFinite(w) || !Number.isFinite(h) || w <= 0 || h <= 0) return null;
  const area = w * h;
  if (isLwRibbonTemplate(tpl)) {
    const tapeWidth = Math.round(Math.min(w, h));
    return {
      key: `ribbon:${tapeWidth}`,
      label: `色带 ${tapeWidth}mm`,
      area,
    };
  }
  const longSide = roundMm(Math.max(w, h));
  const shortSide = roundMm(Math.min(w, h));
  return {
    key: `rect:${formatDimMm(longSide)}x${formatDimMm(shortSide)}`,
    label: `${formatDimMm(longSide)}×${formatDimMm(shortSide)}`,
    area,
  };
}

function buildSizeFilterOptions(templates) {
  const map = new Map();
  for (const tpl of templates) {
    const bucket = getTemplateSizeBucket(tpl);
    if (!bucket) continue;
    const existing = map.get(bucket.key);
    if (!existing) {
      map.set(bucket.key, {
        key: bucket.key,
        label: bucket.label,
        minArea: bucket.area,
      });
    } else if (bucket.area < existing.minArea) {
      existing.minArea = bucket.area;
    }
  }
  return [...map.values()].sort(
    (a, b) => a.minArea - b.minArea || a.label.localeCompare(b.label, "zh-CN")
  );
}

function doesTemplateFitPrinterSizes(tpl, sizeInfo, printerName = "") {
  if (!sizeInfo) return false;
  const w = Number(tpl?.width_mm);
  const h = Number(tpl?.height_mm);
  if (!Number.isFinite(w) || !Number.isFinite(h) || w <= 0 || h <= 0) return false;

  const sizes = Array.isArray(sizeInfo.sizes) ? sizeInfo.sizes : [];
  const r = sizeInfo.customRange;

  // LW 色带机：按色带带宽（短边）匹配，横竖版均视为同一尺寸
  if (isLwPrinter(printerName)) {
    const shortSide = Math.min(w, h);
    const longSide = Math.max(w, h);
    const supportedWidths = new Set();
    for (const s of sizes) {
      const sw = Number(s?.width_mm);
      const sh = Number(s?.height_mm);
      if (Number.isFinite(sw) && Number.isFinite(sh) && sw > 0 && sh > 0) {
        supportedWidths.add(roundMm(Math.min(sw, sh)));
      }
    }
    if (supportedWidths.size === 0 && r) {
      const maxTapeW = Math.min(r.max_width_mm, r.max_height_mm);
      for (const tw of RIBBON_TAPE_WIDTHS) {
        if (tw <= maxTapeW + 0.01) supportedWidths.add(tw);
      }
    }
    const widthMatched = [...supportedWidths].some((tw) => Math.abs(shortSide - tw) <= 0.5);
    if (!widthMatched) return false;
    if (r) {
      const minLen = Math.min(r.min_width_mm, r.min_height_mm);
      const maxLen = Math.max(r.max_width_mm, r.max_height_mm);
      if (longSide >= minLen - 0.01 && longSide <= maxLen + 0.01) return true;
    }
    return sizes.some((s) => {
      const sw = Number(s?.width_mm);
      const sh = Number(s?.height_mm);
      if (!Number.isFinite(sw) || !Number.isFinite(sh)) return false;
      return (
        (Math.abs(sw - w) <= 0.5 && Math.abs(sh - h) <= 0.5) ||
        (Math.abs(sw - h) <= 0.5 && Math.abs(sh - w) <= 0.5)
      );
    });
  }

  for (const s of sizes) {
    const sw = Number(s?.width_mm);
    const sh = Number(s?.height_mm);
    if (!Number.isFinite(sw) || !Number.isFinite(sh)) continue;
    const matchDirect = Math.abs(sw - w) <= 0.5 && Math.abs(sh - h) <= 0.5;
    const matchRotated = Math.abs(sw - h) <= 0.5 && Math.abs(sh - w) <= 0.5;
    if (matchDirect || matchRotated) return true;
  }

  if (r) {
    const eps = 0.01;
    const fitDirect =
      w >= r.min_width_mm - eps &&
      w <= r.max_width_mm + eps &&
      h >= r.min_height_mm - eps &&
      h <= r.max_height_mm + eps;
    const fitRotated =
      h >= r.min_width_mm - eps &&
      h <= r.max_width_mm + eps &&
      w >= r.min_height_mm - eps &&
      w <= r.max_height_mm + eps;
    if (fitDirect || fitRotated) return true;
  }

  return false;
}

function templateCacheKey(tpl) {
  return `${tpl.id}@${tpl.builtin ? "builtin" : tpl.updated_at || "v1"}`;
}

function getTemplateCached(tpl) {
  const key = templateCacheKey(tpl);
  if (!templateLabelCache.has(key)) {
    const promise = getTemplate(tpl.id).catch((err) => {
      templateLabelCache.delete(key);
      throw err;
    });
    templateLabelCache.set(key, promise);
  }
  return templateLabelCache.get(key);
}

function isPrinterRecommended(printerName, recommendedList, recommendedQueueNames = null) {
  if (!printerName) return true;
  if (!Array.isArray(recommendedList) || recommendedList.length === 0) return true;
  const target = printerName.trim().toLowerCase();
  if (Array.isArray(recommendedQueueNames)) {
    return recommendedQueueNames.some((name) => String(name || "").trim().toLowerCase() === target);
  }
  return matchesPrinterByModelKeywords(printerName, recommendedList);
}

function buildRecommendedDisplayItems(recommendedModels, recommendedQueueNames = null) {
  const models = Array.isArray(recommendedModels) ? recommendedModels.filter(Boolean) : [];
  let queueNames = [];
  if (Array.isArray(recommendedQueueNames)) {
    queueNames = recommendedQueueNames.map((n) => String(n || "").trim()).filter(Boolean);
  } else if (models.length > 0 && state.printers.length > 0) {
    queueNames = state.printers
      .filter((p) => matchesPrinterByModelKeywords(p, models))
      .map((p) => p.name);
  }

  const selectedLower = String(state.selectedPrinter || "").trim().toLowerCase();
  if (queueNames.length > 0) {
    const seen = new Set();
    const items = [];
    for (const qName of queueNames) {
      const qLower = qName.toLowerCase();
      if (seen.has(qLower)) continue;
      seen.add(qLower);
      const p = getPrinterByName(qName);
      const matchedSpec =
        models.find((spec) => matchesPrinterByModelKeywords(p || { name: qName }, [spec])) || models[0] || "";
      const text = formatPrinterWithModel(qName, matchedSpec);
      items.push({
        text,
        queueName: qName,
        matched: Boolean(selectedLower) && selectedLower === qLower,
      });
    }
    return items;
  }

  return models.map((spec) => ({
    text: String(spec),
    queueName: "",
    matched: Boolean(selectedLower) && matchesPrinterByModelKeywords(state.selectedPrinter, [spec]),
  }));
}

function updatePrinterRecommendBanner() {
  const rec = state.activeRecommendedPrinters;
  const recNames = state.activeRecommendedPrinterNames;
  const shouldShow =
    !state.recommendBannerDismissed &&
    Boolean(state.selectedPrinter) &&
    Array.isArray(rec) &&
    rec.length > 0 &&
    !isPrinterRecommended(state.selectedPrinter, rec, recNames);

  if (!shouldShow) {
    dom.printerRecommendBanner.classList.add("hidden");
    dom.printerRecommendText.textContent = "";
    return;
  }
  const recLabels = buildRecommendedDisplayItems(rec, recNames).map((item) => item.text);
  const currentLabel = formatPrinterWithModel(state.selectedPrinter);
  dom.printerRecommendText.textContent = `提示：该模板推荐 ${recLabels.join("、")}，打印前需切换到推荐打印机（当前为“${currentLabel}”）。`;
  dom.printerRecommendBanner.classList.remove("hidden");
}

function syncBuiltinUIState() {
  const isBuiltin = Boolean(state.templateBuiltin);
  dom.builtinReadonlyBadge.classList.toggle("hidden", !isBuiltin);
  if (dom.saveTemplateBtnLabel) {
    dom.saveTemplateBtnLabel.textContent = isBuiltin ? "另存为" : "保存";
  }
  dom.saveTemplateBtn.title = isBuiltin
    ? "内置模板不可覆盖，点击另存为新模板 (Ctrl/Cmd+S)"
    : "保存模板 (Ctrl/Cmd+S)";
}

function computeThumbScaleTier(tpl, boxEl = null) {
  const wMm = Math.max(1, Number(tpl?.width_mm) || 50);
  const hMm = Math.max(1, Number(tpl?.height_mm) || 30);
  const rect = boxEl?.getBoundingClientRect?.();
  let availW;
  let availH;
  if (rect && rect.width > 20 && rect.height > 20) {
    availW = Math.max(80, rect.width - 8);
    availH = Math.max(36, rect.height - 8);
  } else {
    const isMob = typeof MOBILE_VIEW_MQ !== "undefined" && MOBILE_VIEW_MQ.matches;
    availW = isMob ? Math.max(120, (window.innerWidth - 52) / 2) : 240;
    const maxH = isMob ? 252 : 212;
    availH = clamp(availW * (hMm / wMm), 40, maxH);
  }
  const dpr = clamp(window.devicePixelRatio || 1, 1, 2.5);
  const targetScale = Math.min((availW * dpr) / wMm, (availH * dpr) / hMm);
  const maxSafeScale = THUMB_MAX_DIM_PX / Math.max(wMm, hMm);

  let chosen = THUMB_SCALE_TIERS[THUMB_SCALE_TIERS.length - 1];
  for (const tier of THUMB_SCALE_TIERS) {
    if (tier >= targetScale) {
      chosen = tier;
      break;
    }
  }
  const capped = Math.min(chosen, maxSafeScale);
  return Math.max(3, Math.round(capped * 2) / 2);
}

function thumbCacheKey(tpl, scaleTier) {
  return `${templateCacheKey(tpl)}@s${scaleTier}`;
}

function applyThumbToDom(cacheKey, url, isError = false) {
  const boxes = dom.templateList.querySelectorAll(`.tpl-thumb-box[data-thumb-key="${CSS.escape(cacheKey)}"]`);
  for (const box of boxes) {
    box.classList.remove("is-loading");
    const img = box.querySelector(".tpl-thumb-img");
    const placeholder = box.querySelector(".tpl-thumb-placeholder");
    if (url && img) {
      img.src = url;
      img.classList.add("loaded");
      if (placeholder) placeholder.classList.add("hidden");
    } else if (isError && placeholder) {
      placeholder.textContent = "预览暂不可用";
    }
  }
}

function pumpThumbQueue() {
  while (thumbInFlight < MAX_THUMB_CONCURRENCY && thumbQueue.length > 0) {
    const task = thumbQueue.shift();
    const { tpl, scaleTier, key } = task;
    if (thumbUrlCache.has(key)) {
      thumbQueuedKeys.delete(key);
      applyThumbToDom(key, thumbUrlCache.get(key));
      continue;
    }
    thumbInFlight += 1;
    (async () => {
      try {
        const sampleVars =
          tpl.sample_variables && typeof tpl.sample_variables === "object" ? tpl.sample_variables : {};
        let rendered;
        try {
          rendered = await renderLabelPreview({
            template_id: tpl.id,
            variables: sampleVars,
            scale: scaleTier,
          });
        } catch (err) {
          if (err instanceof ApiError && err.status === 400 && scaleTier < 10) {
            rendered = await renderLabelPreview({
              template_id: tpl.id,
              variables: sampleVars,
              scale: Math.min(12, Math.max(8, scaleTier + 2)),
            });
          } else {
            throw err;
          }
        }
        const url = URL.createObjectURL(rendered.blob);
        thumbUrlCache.set(key, url);
        applyThumbToDom(key, url);
      } catch {
        applyThumbToDom(key, null, true);
      } finally {
        thumbQueuedKeys.delete(key);
        thumbInFlight -= 1;
        pumpThumbQueue();
      }
    })();
  }
}

function requestTemplateThumbnail(tpl, boxEl = null) {
  const scaleTier = computeThumbScaleTier(tpl, boxEl);
  const key = thumbCacheKey(tpl, scaleTier);
  if (boxEl) {
    boxEl.dataset.thumbKey = key;
  }
  if (thumbUrlCache.has(key)) {
    applyThumbToDom(key, thumbUrlCache.get(key));
    return;
  }
  if (thumbQueuedKeys.has(key)) return;
  thumbQueuedKeys.add(key);
  thumbQueue.push({ tpl, scaleTier, key });
  pumpThumbQueue();
}

function ensureThumbObserver() {
  if (thumbObserver || typeof window.IntersectionObserver !== "function") return thumbObserver;
  thumbObserver = new window.IntersectionObserver(
    (entries) => {
      for (const entry of entries) {
        if (!entry.isIntersecting) continue;
        const box = entry.target;
        thumbObserver.unobserve(box);
        const tplId = box.dataset.tplId;
        const tpl = state.templates.find((item) => item.id === tplId);
        if (tpl) requestTemplateThumbnail(tpl, box);
      }
    },
    { rootMargin: "160px" }
  );
  return thumbObserver;
}

function sortCategories(categories) {
  return [...categories].sort((a, b) => {
    const ia = BUILTIN_CATEGORIES_ORDER.indexOf(a);
    const ib = BUILTIN_CATEGORIES_ORDER.indexOf(b);
    if (ia >= 0 && ib >= 0) return ia - ib;
    if (ia >= 0) return -1;
    if (ib >= 0) return 1;
    return a.localeCompare(b, "zh-CN");
  });
}

function matchesPrinterFilter(tpl) {
  if (state.templateShowAllPrinters || !state.selectedPrinter) return true;
  const target = state.selectedPrinter;
  if (Array.isArray(tpl.recommended_printers) && tpl.recommended_printers.length > 0) {
    return isPrinterRecommended(target, tpl.recommended_printers, tpl.recommended_printer_names);
  }
  const cached = printerSizesCache.get(target.trim().toLowerCase());
  return doesTemplateFitPrinterSizes(tpl, cached, target);
}

function matchesSizeFilter(tpl) {
  if (state.templateSize === "all") return true;
  const bucket = getTemplateSizeBucket(tpl);
  return Boolean(bucket && bucket.key === state.templateSize);
}

function matchesQueryFilter(tpl) {
  const q = state.templateQuery.trim().toLowerCase();
  if (!q) return true;
  const bucket = getTemplateSizeBucket(tpl);
  const recDisplay = buildRecommendedDisplayItems(tpl.recommended_printers, tpl.recommended_printer_names).map(
    (item) => item.text
  );
  const haystack = [
    tpl.name,
    tpl.id,
    tpl.category,
    tpl.description,
    bucket?.label,
    ...(Array.isArray(tpl.recommended_printers) ? tpl.recommended_printers : []),
    ...(Array.isArray(tpl.recommended_printer_names) ? tpl.recommended_printer_names : []),
    ...recDisplay,
  ]
    .filter(Boolean)
    .join(" ")
    .toLowerCase();
  return haystack.includes(q);
}

function matchesNonCategoryFilters(tpl) {
  return matchesPrinterFilter(tpl) && matchesSizeFilter(tpl) && matchesQueryFilter(tpl);
}

function renderTemplateFilterControls(printerScoped) {
  const canValidate = state.templatesLoaded && state.printersLoaded;
  let filtersAdjusted = false;

  if (dom.templateShowAllPrinters) {
    dom.templateShowAllPrinters.checked = Boolean(state.templateShowAllPrinters);
    dom.templateShowAllPrinters
      .closest(".tpl-show-all-toggle")
      ?.classList.toggle("is-checked", Boolean(state.templateShowAllPrinters));
  }

  if (dom.templateSizeFilter) {
    const sizeOpts = buildSizeFilterOptions(printerScoped);
    const sel = dom.templateSizeFilter;
    sel.innerHTML = "";
    sel.add(new Option("全部尺寸", "all"));
    for (const item of sizeOpts) {
      sel.add(new Option(item.label, item.key));
    }

    if (
      canValidate &&
      state.templateSize !== "all" &&
      !sizeOpts.some((item) => item.key === state.templateSize)
    ) {
      state.templateSize = "all";
      filtersAdjusted = true;
    }

    const hasVal = Array.from(sel.options).some((o) => o.value === state.templateSize);
    sel.value = hasVal ? state.templateSize : "all";
    sel.disabled = sizeOpts.length === 0;
    sel.classList.toggle("is-active", state.templateSize !== "all");
  }

  if (filtersAdjusted) {
    saveTemplateFilters();
  }
}

function renderTemplateCategoryBar(printerScoped) {
  const bar = dom.templateCategoryBar;
  bar.innerHTML = "";
  const canValidate = state.templatesLoaded && state.printersLoaded;
  const hasAnyUser = printerScoped.some((t) => !t.builtin);
  const scopedBuiltinCats = new Set();
  for (const tpl of printerScoped) {
    if (tpl.builtin) {
      scopedBuiltinCats.add((tpl.category || "其他").trim() || "其他");
    }
  }
  const orderedCats = sortCategories(scopedBuiltinCats);

  const baseMatched = printerScoped.filter((t) => matchesSizeFilter(t) && matchesQueryFilter(t));
  const userMatchedCount = baseMatched.filter((t) => !t.builtin).length;
  const catMatchedMap = new Map();
  for (const tpl of baseMatched) {
    if (tpl.builtin) {
      const cat = (tpl.category || "其他").trim() || "其他";
      catMatchedMap.set(cat, (catMatchedMap.get(cat) || 0) + 1);
    }
  }

  const tabs = [{ key: "all", label: `全部 (${baseMatched.length})`, count: baseMatched.length }];
  if (hasAnyUser) {
    tabs.push({ key: "__user__", label: `我的模板 (${userMatchedCount})`, count: userMatchedCount });
  }
  for (const cat of orderedCats) {
    const cnt = catMatchedMap.get(cat) || 0;
    tabs.push({ key: cat, label: `${cat} (${cnt})`, count: cnt });
  }

  if (canValidate && !tabs.some((t) => t.key === state.templateCategory)) {
    state.templateCategory = "all";
    saveTemplateFilters();
  }

  for (const tab of tabs) {
    const btn = document.createElement("button");
    btn.type = "button";
    const active = state.templateCategory === tab.key;
    btn.className = `tpl-cat-chip${active ? " active" : ""}${!active && tab.count === 0 ? " is-empty" : ""}`;
    btn.dataset.category = tab.key;
    btn.setAttribute("role", "tab");
    btn.setAttribute("aria-selected", active ? "true" : "false");
    btn.textContent = tab.label;
    btn.addEventListener("click", () => {
      state.templateCategory = tab.key;
      saveTemplateFilters();
      renderTemplateList();
    });
    bar.appendChild(btn);
  }
}

function matchesTemplateFilters(tpl) {
  if (state.templateCategory === "__user__" && tpl.builtin) return false;
  if (
    state.templateCategory !== "all" &&
    state.templateCategory !== "__user__" &&
    (!tpl.builtin || ((tpl.category || "其他").trim() || "其他") !== state.templateCategory)
  ) {
    return false;
  }
  return matchesNonCategoryFilters(tpl);
}

function createTemplateCard(tpl, observer) {
  const card = document.createElement("article");
  card.className = `tpl-card${tpl.id === state.templateId ? " active" : ""}`;
  card.dataset.tplId = tpl.id;
  if (tpl.builtin) card.dataset.builtin = "true";
  card.addEventListener("click", () => openTemplateById(tpl.id, { asNew: false }));

  // 1. 懒加载大缩略图（宽度撑满卡片，高度按标签宽高比自适应，清晰度按实际像素 × DPR 分档缓存）
  const wMm = Math.max(1, Number(tpl.width_mm) || 50);
  const hMm = Math.max(1, Number(tpl.height_mm) || 30);
  const estTier = computeThumbScaleTier(tpl, null);
  const cacheKey = thumbCacheKey(tpl, estTier);
  const cachedUrl = thumbUrlCache.get(cacheKey);
  const thumbBox = document.createElement("div");
  thumbBox.className = `tpl-thumb-box${cachedUrl ? "" : " is-loading"}`;
  thumbBox.style.setProperty("--tpl-aspect", `${wMm} / ${hMm}`);
  thumbBox.dataset.orient = wMm >= hMm ? "wide" : "tall";
  thumbBox.dataset.thumbKey = cacheKey;
  thumbBox.dataset.tplId = tpl.id;

  const img = document.createElement("img");
  img.className = `tpl-thumb-img${cachedUrl ? " loaded" : ""}`;
  img.alt = `${tpl.name || tpl.id} 缩略图`;
  img.decoding = "async";
  if (cachedUrl) img.src = cachedUrl;

  const placeholder = document.createElement("span");
  placeholder.className = `tpl-thumb-placeholder${cachedUrl ? " hidden" : ""}`;
  placeholder.textContent = "加载缩略图…";

  thumbBox.append(img, placeholder);
  card.appendChild(thumbBox);

  if (!cachedUrl) {
    if (observer) {
      observer.observe(thumbBox);
    } else {
      requestTemplateThumbnail(tpl, thumbBox);
    }
  }

  // 2. 名称、内置徽章、尺寸与分类
  const head = document.createElement("div");
  head.className = "tpl-card-head";
  const titleWrap = document.createElement("div");
  titleWrap.className = "tpl-card-title-wrap";

  const nameRow = document.createElement("div");
  nameRow.className = "tpl-card-name-row";
  const title = document.createElement("div");
  title.className = "tpl-card-name";
  title.textContent = tpl.name || tpl.id;
  nameRow.appendChild(title);
  if (tpl.builtin) {
    const builtinBadge = document.createElement("span");
    builtinBadge.className = "badge badge-primary";
    builtinBadge.textContent = "内置";
    nameRow.appendChild(builtinBadge);
  }

  const sub = document.createElement("div");
  sub.className = "tpl-card-sub";
  const subParts = [`${tpl.width_mm}×${tpl.height_mm} mm`];
  if (tpl.category) subParts.push(tpl.category);
  sub.textContent = subParts.join(" · ");
  titleWrap.append(nameRow, sub);
  head.appendChild(titleWrap);

  if (!tpl.builtin) {
    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "template-del-btn";
    delBtn.title = "删除模板";
    delBtn.setAttribute("aria-label", `删除模板 ${tpl.name || tpl.id}`);
    delBtn.textContent = "×";
    delBtn.addEventListener("click", async (ev) => {
      ev.stopPropagation();
      if (!window.confirm(`确定删除模板“${tpl.name || tpl.id}”吗？`)) return;
      try {
        await deleteTemplate(tpl.id);
        if (state.templateId === tpl.id) {
          state.templateId = null;
          state.templateBuiltin = false;
          syncBuiltinUIState();
        }
        showToast("模板已删除", "success");
        await loadTemplates();
      } catch (err) {
        showToast(`删除失败：${getErrMsg(err)}`, "error");
      }
    });
    head.appendChild(delBtn);
  }
  card.appendChild(head);

  // 3. 说明文字
  if (tpl.description) {
    const desc = document.createElement("p");
    desc.className = "tpl-card-desc";
    desc.textContent = tpl.description;
    card.appendChild(desc);
  }

  // 4. 推荐打印机（显示实际队列名 + 型号，如“推荐：客厅打印机（DL-750W）”）
  const recItems = buildRecommendedDisplayItems(tpl.recommended_printers, tpl.recommended_printer_names);
  if (recItems.length > 0) {
    const printersRow = document.createElement("div");
    printersRow.className = "tpl-card-printers";
    const lbl = document.createElement("span");
    lbl.textContent = "推荐：";
    printersRow.appendChild(lbl);
    for (const item of recItems) {
      const tag = document.createElement("span");
      tag.className = `tpl-printer-tag${item.matched ? " matched" : ""}`;
      tag.textContent = item.text;
      printersRow.appendChild(tag);
    }
    card.appendChild(printersRow);
  }

  // 5. 内置模板提供“以此新建”（精简卡片高度，去掉冗余提示行）
  if (tpl.builtin) {
    const footer = document.createElement("div");
    footer.className = "tpl-card-footer";
    const cloneBtn = document.createElement("button");
    cloneBtn.type = "button";
    cloneBtn.className = "btn btn-secondary btn-xs tpl-use-btn";
    cloneBtn.dataset.action = "clone-builtin";
    cloneBtn.textContent = "以此新建";
    cloneBtn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      openTemplateById(tpl.id, { asNew: true });
    });
    footer.appendChild(cloneBtn);
    card.appendChild(footer);
  }

  return card;
}

function renderTemplateList() {
  const printerScoped = state.templates.filter(matchesPrinterFilter);
  renderTemplateFilterControls(printerScoped);
  renderTemplateCategoryBar(printerScoped);
  if (thumbObserver) thumbObserver.disconnect();
  const observer = ensureThumbObserver();

  dom.templateList.innerHTML = "";
  const filtered = state.templates.filter(matchesTemplateFilters);
  const totalCount = state.templates.length;
  const scopedCount = printerScoped.length;
  const isScopedToPrinter = !state.templateShowAllPrinters && Boolean(state.selectedPrinter);
  const subFiltersActive = hasActiveSubFilters();

  if (dom.templateCountBadge) {
    dom.templateCountBadge.textContent =
      filtered.length === totalCount ? String(totalCount) : `${filtered.length}/${totalCount}`;
  }
  if (dom.templateFilterStatus) {
    const showStatus = totalCount > 0 || subFiltersActive;
    dom.templateFilterStatus.classList.toggle("hidden", !showStatus);
    if (dom.templateFilterCountText) {
      if (isScopedToPrinter) {
        dom.templateFilterCountText.textContent = subFiltersActive
          ? `当前打印机匹配 ${filtered.length} / ${scopedCount} 个`
          : `当前打印机可用 ${scopedCount} 个（共 ${totalCount} 个）`;
      } else {
        dom.templateFilterCountText.textContent = subFiltersActive
          ? `匹配 ${filtered.length} / ${totalCount} 个模板`
          : `共 ${totalCount} 个模板（全部打印机）`;
      }
    }
    if (dom.templateClearFiltersInlineBtn) {
      dom.templateClearFiltersInlineBtn.classList.toggle("hidden", !subFiltersActive);
    }
  }
  dom.templateEmpty.classList.toggle("hidden", filtered.length > 0);
  if (filtered.length === 0) {
    const showClearBtn = subFiltersActive && totalCount > 0;
    const showAllBtn = isScopedToPrinter && scopedCount === 0 && totalCount > 0;
    if (dom.templateEmptyText) {
      if (showClearBtn) {
        dom.templateEmptyText.textContent = "当前筛选条件下没有匹配的模板";
      } else if (showAllBtn) {
        dom.templateEmptyText.textContent = `当前打印机“${state.selectedPrinter}”暂无匹配模板`;
      } else {
        dom.templateEmptyText.textContent = "暂无可用模板";
      }
    }
    if (dom.templateClearFiltersBtn) {
      dom.templateClearFiltersBtn.classList.toggle("hidden", !showClearBtn);
    }
    if (dom.templateEmptyShowAllBtn) {
      dom.templateEmptyShowAllBtn.classList.toggle("hidden", !showAllBtn);
    }
    return;
  }

  // 在“全部”视图下按“我的模板”与分类分组展示；在指定分类下直接平铺展示
  if (state.templateCategory === "all") {
    const groups = [];
    const userItems = filtered.filter((t) => !t.builtin);
    if (userItems.length > 0) {
      groups.push({ title: "我的模板", items: userItems });
    }
    const byCat = new Map();
    for (const tpl of filtered) {
      if (!tpl.builtin) continue;
      const cat = (tpl.category || "其他").trim() || "其他";
      if (!byCat.has(cat)) byCat.set(cat, []);
      byCat.get(cat).push(tpl);
    }
    for (const cat of sortCategories(byCat.keys())) {
      groups.push({ title: cat, items: byCat.get(cat) });
    }
    for (const group of groups) {
      const sec = document.createElement("div");
      sec.className = "tpl-group";
      const header = document.createElement("div");
      header.className = "tpl-group-header";
      header.innerHTML = `<span></span><span></span>`;
      header.firstChild.textContent = group.title;
      header.lastChild.textContent = `${group.items.length}`;
      const grid = document.createElement("div");
      grid.className = "tpl-group-grid";
      for (const tpl of group.items) {
        grid.appendChild(createTemplateCard(tpl, observer));
      }
      sec.append(header, grid);
      dom.templateList.appendChild(sec);
    }
  } else {
    const grid = document.createElement("div");
    grid.className = "tpl-group-grid";
    for (const tpl of filtered) {
      grid.appendChild(createTemplateCard(tpl, observer));
    }
    dom.templateList.appendChild(grid);
  }
}

// ==================== 右侧动态属性表单 ====================

function makeFormGroup(labelText, controlEl, hintText = "") {
  const group = document.createElement("div");
  group.className = "form-group";
  const row = document.createElement("div");
  row.className = "label-row";
  const lbl = document.createElement("label");
  lbl.className = "form-label";
  lbl.textContent = labelText;
  if (controlEl.id) lbl.htmlFor = controlEl.id;
  row.appendChild(lbl);
  if (hintText) {
    const hint = document.createElement("span");
    hint.className = "field-hint";
    hint.textContent = hintText;
    row.appendChild(hint);
  }
  group.append(row, controlEl);
  return group;
}

function makeNumberInput(value, { min = 0, max = 300, step = 0.5, dataKey = "" }, onChange) {
  const input = document.createElement("input");
  input.type = "number";
  input.inputMode = "decimal";
  input.className = "form-control";
  input.min = String(min);
  input.max = String(max);
  input.step = String(step);
  input.value = String(value ?? 0);
  if (dataKey) input.dataset.propKey = dataKey;
  input.addEventListener("input", () => {
    const num = Number.parseFloat(input.value);
    if (!Number.isFinite(num)) return;
    onChange(clamp(roundMm(num), min, max));
  });
  return input;
}

function makeSegmented(options, currentVal, onChange) {
  const wrap = document.createElement("div");
  wrap.className = "segmented segmented-sm";
  for (const opt of options) {
    const btn = document.createElement("button");
    btn.type = "button";
    const active = String(currentVal) === String(opt.value);
    btn.className = `seg-btn${active ? " active" : ""}`;
    btn.textContent = opt.label;
    btn.setAttribute("aria-pressed", active ? "true" : "false");
    btn.addEventListener("click", () => {
      for (const s of wrap.querySelectorAll(".seg-btn")) {
        const isMe = s === btn;
        s.classList.toggle("active", isMe);
        s.setAttribute("aria-pressed", isMe ? "true" : "false");
      }
      onChange(opt.value);
    });
    wrap.appendChild(btn);
  }
  return wrap;
}

function makeSwitch(labelText, checked, onChange) {
  const lbl = document.createElement("label");
  lbl.className = "switch-row";
  const cb = document.createElement("input");
  cb.type = "checkbox";
  cb.checked = Boolean(checked);
  cb.addEventListener("change", () => onChange(cb.checked));
  const span = document.createElement("span");
  span.textContent = labelText;
  lbl.append(cb, span);
  return lbl;
}

function makeColorControl(value, onChange) {
  const row = document.createElement("div");
  row.className = "color-input-row";
  const swatch = document.createElement("input");
  swatch.type = "color";
  swatch.className = "color-swatch";
  swatch.value = /^#[0-9a-fA-F]{6}$/.test(value || "") ? value : "#000000";
  const text = document.createElement("input");
  text.type = "text";
  text.className = "form-control";
  text.value = value || "#000000";
  text.maxLength = 16;

  swatch.addEventListener("input", () => {
    text.value = swatch.value;
    onChange(swatch.value);
  });
  text.addEventListener("change", () => {
    const clean = normalizeHexColor(text.value, swatch.value || "#000000");
    text.value = clean;
    swatch.value = clean;
    onChange(clean);
  });
  row.append(swatch, text);
  return row;
}

function onElementMutated({ refreshVars = false, refreshLayers = false } = {}) {
  state.dirty = true;
  renderCanvasOverlay();
  updateSelectionButtonsAndCoords();
  if (refreshLayers) renderLayers();
  if (refreshVars) renderVariablesPanel();
  saveDraft();
  scheduleRender();
}

function syncGeometryInputsInPropsForm(el) {
  if (!el || dom.propsForm.classList.contains("hidden")) return;
  const keys = el.type === "line" ? ["x_mm", "y_mm", "x2_mm", "y2_mm"] : ["x_mm", "y_mm", "w_mm", "h_mm"];
  for (const key of keys) {
    const input = dom.propsForm.querySelector(`input[data-prop-key="${key}"]`);
    if (input && document.activeElement !== input) {
      input.value = String(el[key]);
    }
  }
}

function renderPropertiesForm() {
  const el = getSelectedElement();
  if (!el) {
    dom.propsEmpty.classList.remove("hidden");
    dom.propsForm.classList.add("hidden");
    dom.propsForm.innerHTML = "";
    return;
  }

  dom.propsEmpty.classList.add("hidden");
  dom.propsForm.classList.remove("hidden");
  dom.propsForm.innerHTML = "";

  // 1. 位置与尺寸
  const geoTitle = document.createElement("div");
  geoTitle.className = "props-section-title";
  geoTitle.textContent = `${TYPE_LABELS[el.type] || el.type} · 位置与尺寸 (mm)`;
  dom.propsForm.appendChild(geoTitle);

  const geoGrid = document.createElement("div");
  geoGrid.className = "form-row-4";
  if (el.type === "line") {
    geoGrid.append(
      makeFormGroup("起点 X1", makeNumberInput(el.x_mm, { min: 0, max: state.label.width_mm, dataKey: "x_mm" }, (v) => { el.x_mm = v; onElementMutated({ refreshLayers: true }); })),
      makeFormGroup("起点 Y1", makeNumberInput(el.y_mm, { min: 0, max: state.label.height_mm, dataKey: "y_mm" }, (v) => { el.y_mm = v; onElementMutated({ refreshLayers: true }); })),
      makeFormGroup("终点 X2", makeNumberInput(el.x2_mm, { min: 0, max: state.label.width_mm, dataKey: "x2_mm" }, (v) => { el.x2_mm = v; onElementMutated({ refreshLayers: true }); })),
      makeFormGroup("终点 Y2", makeNumberInput(el.y2_mm, { min: 0, max: state.label.height_mm, dataKey: "y2_mm" }, (v) => { el.y2_mm = v; onElementMutated({ refreshLayers: true }); }))
    );
  } else {
    geoGrid.append(
      makeFormGroup("X (mm)", makeNumberInput(el.x_mm, { min: 0, max: state.label.width_mm, dataKey: "x_mm" }, (v) => { el.x_mm = v; onElementMutated(); })),
      makeFormGroup("Y (mm)", makeNumberInput(el.y_mm, { min: 0, max: state.label.height_mm, dataKey: "y_mm" }, (v) => { el.y_mm = v; onElementMutated(); })),
      makeFormGroup("宽 (mm)", makeNumberInput(el.w_mm, { min: 2, max: state.label.width_mm, dataKey: "w_mm" }, (v) => { el.w_mm = v; onElementMutated({ refreshLayers: el.type === "rect" }); })),
      makeFormGroup("高 (mm)", makeNumberInput(el.h_mm, { min: 2, max: state.label.height_mm, dataKey: "h_mm" }, (v) => { el.h_mm = v; onElementMutated({ refreshLayers: el.type === "rect" }); }))
    );
  }
  dom.propsForm.appendChild(geoGrid);

  if (el.type !== "line") {
    dom.propsForm.appendChild(
      makeFormGroup(
        "旋转角度",
        makeSegmented(
          [
            { value: 0, label: "0°" },
            { value: 90, label: "90°" },
            { value: 180, label: "180°" },
            { value: 270, label: "270°" },
          ],
          el.rotate || 0,
          (v) => {
            el.rotate = Number(v);
            onElementMutated();
          }
        )
      )
    );
  }

  // 2. 类型专属属性
  const styleTitle = document.createElement("div");
  styleTitle.className = "props-section-title";
  styleTitle.textContent = "元素属性";
  dom.propsForm.appendChild(styleTitle);

  if (el.type === "text") {
    const ta = document.createElement("textarea");
    ta.className = "form-control";
    ta.rows = 2;
    ta.value = el.text || "";
    ta.placeholder = "输入文字，支持 {{变量名}}";
    ta.addEventListener("input", () => {
      el.text = ta.value;
      onElementMutated({ refreshVars: true, refreshLayers: true });
    });
    dom.propsForm.appendChild(makeFormGroup("文字内容", ta, "支持 {{变量}}"));

    const rowFont = document.createElement("div");
    rowFont.className = "form-row-2";
    const fontSel = document.createElement("select");
    fontSel.className = "form-control";
    for (const [val, text] of [
      ["sans", "无衬线 (Sans)"],
      ["serif", "衬线 (Serif)"],
      ["mono", "等宽 (Mono)"],
    ]) {
      const opt = new Option(text, val);
      fontSel.add(opt);
    }
    fontSel.value = el.font || "sans";
    fontSel.addEventListener("change", () => {
      el.font = fontSel.value;
      onElementMutated();
    });

    rowFont.append(
      makeFormGroup("字号 (pt)", makeNumberInput(el.font_size_pt || 12, { min: 4, max: 144, step: 0.5 }, (v) => { el.font_size_pt = v; onElementMutated(); })),
      makeFormGroup("字体族", fontSel)
    );
    dom.propsForm.appendChild(rowFont);

    const toggles1 = document.createElement("div");
    toggles1.className = "toggle-grid";
    toggles1.append(
      makeSwitch("粗体", el.bold, (v) => { el.bold = v; onElementMutated(); }),
      makeSwitch("斜体", el.italic, (v) => { el.italic = v; onElementMutated(); })
    );
    dom.propsForm.appendChild(toggles1);

    dom.propsForm.appendChild(
      makeFormGroup(
        "水平对齐",
        makeSegmented(
          [
            { value: "left", label: "左对齐" },
            { value: "center", label: "居中" },
            { value: "right", label: "右对齐" },
          ],
          el.align || "left",
          (v) => { el.align = v; onElementMutated(); }
        )
      )
    );

    dom.propsForm.appendChild(
      makeFormGroup(
        "垂直对齐",
        makeSegmented(
          [
            { value: "top", label: "靠顶" },
            { value: "middle", label: "居中" },
            { value: "bottom", label: "靠底" },
          ],
          el.valign || "top",
          (v) => { el.valign = v; onElementMutated(); }
        )
      )
    );

    dom.propsForm.appendChild(
      makeFormGroup("文字颜色", makeColorControl(el.color || "#000000", (v) => { el.color = v; onElementMutated(); }))
    );

    const toggles2 = document.createElement("div");
    toggles2.className = "toggle-grid";
    toggles2.append(
      makeSwitch("自动换行", el.wrap !== false, (v) => { el.wrap = v; onElementMutated(); }),
      makeSwitch("自动缩小", el.shrink_to_fit !== false, (v) => { el.shrink_to_fit = v; onElementMutated(); })
    );
    dom.propsForm.appendChild(toggles2);
  } else if (el.type === "barcode") {
    const symSel = document.createElement("select");
    symSel.className = "form-control";
    for (const [val, label] of [
      ["code128", "Code 128（通用）"],
      ["ean13", "EAN-13（13位商品）"],
      ["ean8", "EAN-8（8位商品）"],
      ["upca", "UPC-A（12位北美）"],
      ["code39", "Code 39（工业）"],
      ["itf", "ITF（交插25码）"],
    ]) {
      symSel.add(new Option(label, val));
    }
    symSel.value = el.symbology || "code128";
    symSel.addEventListener("change", () => {
      el.symbology = symSel.value;
      onElementMutated({ refreshLayers: true });
    });
    dom.propsForm.appendChild(makeFormGroup("条码制式", symSel));

    const dataInput = document.createElement("input");
    dataInput.type = "text";
    dataInput.className = "form-control";
    dataInput.value = el.data || "";
    dataInput.placeholder = "例如 {{sku}} 或 6901234567892";
    dataInput.addEventListener("input", () => {
      el.data = dataInput.value;
      onElementMutated({ refreshVars: true, refreshLayers: true });
    });
    dom.propsForm.appendChild(makeFormGroup("条码数据", dataInput, "支持 {{变量}}"));

    dom.propsForm.appendChild(
      makeSwitch("下方显示明文", el.show_text !== false, (v) => {
        el.show_text = v;
        onElementMutated();
      })
    );
  } else if (el.type === "qrcode") {
    const dataInput = document.createElement("textarea");
    dataInput.className = "form-control";
    dataInput.rows = 2;
    dataInput.value = el.data || "";
    dataInput.placeholder = "例如 https://example.com/{{sku}}";
    dataInput.addEventListener("input", () => {
      el.data = dataInput.value;
      onElementMutated({ refreshVars: true, refreshLayers: true });
    });
    dom.propsForm.appendChild(makeFormGroup("二维码内容", dataInput, "支持 {{变量}}"));

    dom.propsForm.appendChild(
      makeFormGroup(
        "纠错等级",
        makeSegmented(
          [
            { value: "L", label: "L (7%)" },
            { value: "M", label: "M (15%)" },
            { value: "Q", label: "Q (25%)" },
            { value: "H", label: "H (30%)" },
          ],
          el.ecc || "M",
          (v) => { el.ecc = v; onElementMutated(); }
        )
      )
    );
  } else if (el.type === "image") {
    const box = document.createElement("div");
    box.className = "image-upload-box";

    const btnRow = document.createElement("div");
    btnRow.className = "inline-actions";
    const pickBtn = document.createElement("button");
    pickBtn.type = "button";
    pickBtn.className = "btn btn-primary btn-sm";
    pickBtn.textContent = el.src ? "更换图片" : "上传图片";
    pickBtn.addEventListener("click", () => {
      state.pendingImageElementId = el.id;
      dom.labelImageFileInput.value = "";
      dom.labelImageFileInput.click();
    });

    const clearBtn = document.createElement("button");
    clearBtn.type = "button";
    clearBtn.className = "btn btn-ghost btn-sm";
    clearBtn.textContent = "清除";
    clearBtn.disabled = !el.src;
    clearBtn.addEventListener("click", () => {
      el.src = "";
      renderPropertiesForm();
      onElementMutated({ refreshLayers: true });
    });
    btnRow.append(pickBtn, clearBtn);

    const embedToggle = makeSwitch("小图 (≤128KB) 内嵌为 Data URI", state.imageEmbedSmall, (v) => {
      state.imageEmbedSmall = v;
    });

    const srcInfo = document.createElement("div");
    srcInfo.className = "image-src-preview";
    srcInfo.textContent = el.src
      ? el.src.startsWith("data:")
        ? `当前：Data URI（约 ${Math.round(el.src.length / 1024)} KB）`
        : `当前：file_id = ${el.src}`
      : "尚未选择图片（支持 PNG/JPG/WEBP）";

    box.append(btnRow, embedToggle, srcInfo);
    dom.propsForm.appendChild(makeFormGroup("图片源", box));

    dom.propsForm.appendChild(
      makeFormGroup(
        "填充方式",
        makeSegmented(
          [
            { value: "contain", label: "完整适应" },
            { value: "cover", label: "铺满裁切" },
            { value: "stretch", label: "拉伸填满" },
          ],
          el.fit || "contain",
          (v) => { el.fit = v; onElementMutated(); }
        )
      )
    );
  } else if (el.type === "rect") {
    const row1 = document.createElement("div");
    row1.className = "form-row-2";
    row1.append(
      makeFormGroup("边框粗细 (mm)", makeNumberInput(el.stroke_mm ?? 0.3, { min: 0, max: 10, step: 0.1 }, (v) => { el.stroke_mm = v; onElementMutated(); })),
      makeFormGroup("圆角半径 (mm)", makeNumberInput(el.radius_mm ?? 0, { min: 0, max: 20, step: 0.5 }, (v) => { el.radius_mm = v; onElementMutated(); }))
    );
    dom.propsForm.appendChild(row1);

    dom.propsForm.appendChild(
      makeFormGroup("边框颜色", makeColorControl(el.stroke || "#000000", (v) => { el.stroke = v; onElementMutated(); }))
    );

    dom.propsForm.appendChild(
      makeSwitch("启用背景填充", Boolean(el.fill), (enabled) => {
        el.fill = enabled ? "#f1f5f9" : null;
        renderPropertiesForm();
        onElementMutated();
      })
    );

    if (el.fill) {
      dom.propsForm.appendChild(
        makeFormGroup("填充颜色", makeColorControl(el.fill, (v) => { el.fill = v; onElementMutated(); }))
      );
    }
  } else if (el.type === "line") {
    dom.propsForm.appendChild(
      makeFormGroup("线条粗细 (mm)", makeNumberInput(el.stroke_mm ?? 0.3, { min: 0.1, max: 10, step: 0.1 }, (v) => { el.stroke_mm = v; onElementMutated(); }))
    );
    dom.propsForm.appendChild(
      makeFormGroup("线条颜色", makeColorControl(el.stroke || "#000000", (v) => { el.stroke = v; onElementMutated(); }))
    );
  }
}

// ==================== 变量与批量面板 ====================

function renderVariablesPanel() {
  const vars = extractVariables(state.label);
  dom.varCountPill.textContent = String(vars.length);
  dom.varCountPill.classList.toggle("hidden", vars.length === 0);

  // 单张变量表单
  dom.singleVarsEmpty.classList.toggle("hidden", vars.length > 0);
  dom.singleVarsForm.innerHTML = "";
  for (const name of vars) {
    const input = document.createElement("input");
    input.type = "text";
    input.className = "form-control";
    input.value = state.variables[name] ?? "";
    input.placeholder = `输入 {{${name}}} 的值`;
    input.addEventListener("input", () => {
      state.variables[name] = input.value;
      saveDraft();
      scheduleRender();
    });
    dom.singleVarsForm.appendChild(makeFormGroup(`{{${name}}}`, input));
  }

  // 批量模式数据同步
  if (dom.batchCsvInput.value !== state.batchText) {
    dom.batchCsvInput.value = state.batchText;
  }
  const { headers, records } = parseDelimitedText(state.batchText);
  state.batchHeaders = headers;
  state.batchRecords = records;
  if (state.batchIndex >= records.length) {
    state.batchIndex = Math.max(0, records.length - 1);
  }

  if (records.length === 0) {
    dom.batchSummary.textContent = headers.length
      ? `检测到表头（${headers.join("、")}），请继续粘贴数据行`
      : "尚未解析到批量记录";
    dom.batchPreviewTableWrap.classList.add("hidden");
    dom.batchPreviewTableWrap.innerHTML = "";
  } else {
    const missingCols = vars.filter((v) => !headers.includes(v));
    dom.batchSummary.textContent =
      `共解析 ${records.length} 条记录（${headers.length} 列）` +
      (missingCols.length ? ` · 缺少变量列：${missingCols.join("、")}` : " · 全部变量已匹配");
    renderBatchTable(headers, records);
  }

  const showBatchNav = state.dataMode === "batch" && records.length > 0;
  dom.batchPreviewNav.classList.toggle("hidden", !showBatchNav);
  if (showBatchNav) {
    dom.batchNavIndicator.textContent = `第 ${state.batchIndex + 1} / ${records.length} 条`;
    dom.batchPrevBtn.disabled = state.batchIndex <= 0;
    dom.batchNextBtn.disabled = state.batchIndex >= records.length - 1;
  }

  updatePrintSummaries();
}

function renderBatchTable(headers, records) {
  dom.batchPreviewTableWrap.classList.remove("hidden");
  const table = document.createElement("table");
  table.className = "batch-table";

  const thead = document.createElement("thead");
  const hr = document.createElement("tr");
  const numTh = document.createElement("th");
  numTh.textContent = "#";
  hr.appendChild(numTh);
  for (const h of headers) {
    const th = document.createElement("th");
    th.textContent = h;
    hr.appendChild(th);
  }
  thead.appendChild(hr);
  table.appendChild(thead);

  const tbody = document.createElement("tbody");
  const maxDisplay = Math.min(records.length, 50);
  for (let i = 0; i < maxDisplay; i += 1) {
    const tr = document.createElement("tr");
    if (i === state.batchIndex) tr.className = "active-row";
    tr.addEventListener("click", () => {
      state.batchIndex = i;
      renderVariablesPanel();
      scheduleRender(true);
    });
    const idxTd = document.createElement("td");
    idxTd.textContent = String(i + 1);
    tr.appendChild(idxTd);
    for (const h of headers) {
      const td = document.createElement("td");
      td.textContent = records[i][h] ?? "";
      tr.appendChild(td);
    }
    tbody.appendChild(tr);
  }
  table.appendChild(tbody);
  dom.batchPreviewTableWrap.innerHTML = "";
  dom.batchPreviewTableWrap.appendChild(table);
}

// ==================== 打印机、尺寸与驱动预设 ====================

function syncPrinterSelectOptions(selectEl, printers, selectedValue) {
  if (!selectEl) return;
  selectEl.innerHTML = "";
  if (printers.length === 0) {
    selectEl.add(new Option("未检测到可用打印机", ""));
    return;
  }
  for (const p of printers) {
    const kindTag = p.kind === "label" ? " [标签机]" : "";
    const st = (PRINTER_STATUS_MAP[p.status] || PRINTER_STATUS_MAP.unknown).label;
    const modelOrDriver = String(p.model || p.driver || "").trim();
    const displayName =
      modelOrDriver && modelOrDriver.toLowerCase() !== String(p.name || "").trim().toLowerCase()
        ? `${p.name} · ${modelOrDriver}`
        : p.name;
    selectEl.add(new Option(`${displayName}${kindTag} · ${st}`, p.name));
  }
  if (selectedValue) {
    selectEl.value = selectedValue;
  }
}

async function loadPrinters() {
  try {
    state.printers = await fetchPrinters();
    syncPrinterSelectOptions(dom.labelPrinterSelect, state.printers, "");

    if (state.printers.length === 0) {
      state.selectedPrinter = "";
      state.printersLoaded = true;
      updatePrinterMetaUI();
      updatePrintSummaries();
      renderTplPrinterPickerStep();
      updateTplSelectedPrinterBar();
      renderTemplateList();
      return;
    }

    let savedPrinter = "";
    let savedTplPrinter = "";
    try {
      savedPrinter = window.localStorage.getItem(PRINTER_STORAGE_KEY) || "";
      savedTplPrinter = window.localStorage.getItem(TPL_STEP_PRINTER_STORAGE_KEY) || "";
    } catch {
      // ignore
    }

    // 若手机模板页记住过上次选择的打印机，自动对齐并直接进入第二步；否则首次进入保持第一步“先选打印机”
    if (savedTplPrinter === "__all__") {
      state.templateShowAllPrinters = true;
      state.tplStep = "browse";
    } else if (savedTplPrinter && state.printers.some((p) => p.name === savedTplPrinter)) {
      savedPrinter = savedTplPrinter;
      state.templateShowAllPrinters = false;
      state.tplStep = "browse";
    } else {
      state.tplStep = "pick-printer";
    }
    document.body.dataset.tplStep = state.tplStep;

    const chosen =
      state.printers.find((p) => p.name === savedPrinter)?.name ||
      state.printers.find((p) => p.kind === "label")?.name ||
      state.printers[0].name;

    state.selectedPrinter = chosen;
    dom.labelPrinterSelect.value = chosen;
    updatePrinterMetaUI();
    await onPrinterChanged(chosen);
    state.printersLoaded = true;
    renderTplPrinterPickerStep();
    updateTplSelectedPrinterBar();
    renderTemplateList();
  } catch (err) {
    state.printersLoaded = true;
    renderTplPrinterPickerStep();
    updateTplSelectedPrinterBar();
    renderTemplateList();
    if (err instanceof ApiError && err.status === 401) return;
    showToast(`读取打印机失败：${getErrMsg(err)}`, "error");
  }
}

function updatePrinterMetaUI() {
  const p = state.printers.find((item) => item.name === state.selectedPrinter);
  if (!p) {
    dom.labelPrinterMeta.classList.add("hidden");
    updateTplSelectedPrinterBar();
    return;
  }
  const st = PRINTER_STATUS_MAP[p.status] || PRINTER_STATUS_MAP.unknown;
  dom.labelPrinterStatus.className = `status-badge ${st.cls}`;
  dom.labelPrinterStatus.textContent = st.label;
  dom.labelPrinterKindBadge.textContent = p.kind === "label" ? "标签机" : "文档机";
  dom.labelPrinterKindBadge.className = `badge ${p.kind === "label" ? "badge-primary" : "badge-neutral"}`;
  const modelHint = getPrinterShortModel(p) || p.driver || "";
  const extra = [modelHint, p.location, p.comment].filter(Boolean).join(" · ");
  dom.labelPrinterExtra.textContent = extra;
  dom.labelPrinterMeta.classList.remove("hidden");
  updateTplSelectedPrinterBar();
}

async function onPrinterChanged(printerName) {
  state.selectedPrinter = printerName;
  state.lastPrintRetry = null;
  if (dom.labelPrinterSelect && dom.labelPrinterSelect.value !== printerName) {
    dom.labelPrinterSelect.value = printerName;
  }
  try {
    if (printerName) window.localStorage.setItem(PRINTER_STORAGE_KEY, printerName);
  } catch {
    // ignore
  }
  updatePrinterMetaUI();
  updatePrinterRecommendBanner();
  updatePrintSummaries();
  renderTplPrinterPickerStep();
  renderTemplateList();
  if (!printerName) {
    state.maxCopies = DEFAULT_MAX_COPIES;
    setCopies(state.copies);
    return;
  }

  const [sizeRes, presetRes, capRes] = await Promise.allSettled([
    fetchLabelSizes(printerName),
    fetchDriverPresets(printerName),
    fetchPrinterCapabilities(printerName),
  ]);

  if (capRes.status === "fulfilled") {
    const rawMax = Number(capRes.value?.max_copies);
    state.maxCopies =
      Number.isFinite(rawMax) && rawMax >= 1 ? Math.round(rawMax) : DEFAULT_MAX_COPIES; // 服务端已按 WINPRINT_MAX_COPIES 收紧
  } else {
    state.maxCopies = DEFAULT_MAX_COPIES;
  }
  setCopies(state.copies);

  if (sizeRes.status === "fulfilled") {
    state.labelSizes = sizeRes.value.sizes || [];
    state.customSizeRange = sizeRes.value.customRange || null;
    printerSizesCache.set(printerName.trim().toLowerCase(), {
      sizes: state.labelSizes,
      customRange: state.customSizeRange,
    });
  } else {
    state.labelSizes = [];
    state.customSizeRange = null;
    printerSizesCache.set(printerName.trim().toLowerCase(), null);
  }
  renderLabelSizesSelect();
  updatePrintSummaries();
  renderTplPrinterPickerStep();
  renderTemplateList();

  if (presetRes.status === "fulfilled") {
    state.driverPresets = presetRes.value;
  } else {
    state.driverPresets = { supported: false, presets: [] };
  }
  renderDriverPresetsSelect();
  scheduleRender();
}

function getDimensionBounds() {
  const r = state.customSizeRange;
  if (r) {
    return {
      minW: r.min_width_mm,
      maxW: r.max_width_mm,
      minH: r.min_height_mm,
      maxH: r.max_height_mm,
    };
  }
  return { minW: 5, maxW: 300, minH: 5, maxH: 300 };
}

function renderLabelSizesSelect() {
  const bounds = getDimensionBounds();
  dom.labelWidthInput.min = String(bounds.minW);
  dom.labelWidthInput.max = String(bounds.maxW);
  dom.labelHeightInput.min = String(bounds.minH);
  dom.labelHeightInput.max = String(bounds.maxH);

  if (state.customSizeRange) {
    const r = state.customSizeRange;
    dom.labelCustomRangeHint.textContent = `自定义 ${r.min_width_mm}–${r.max_width_mm} × ${r.min_height_mm}–${r.max_height_mm} mm`;
    dom.labelCustomRangeHint.classList.remove("hidden");
  } else {
    dom.labelCustomRangeHint.textContent = "";
    dom.labelCustomRangeHint.classList.add("hidden");
  }

  dom.labelSizePresetSelect.innerHTML = "";
  const customLabel = state.customSizeRange?.name || "自定义尺寸";
  dom.labelSizePresetSelect.add(new Option(customLabel, "custom"));
  for (let i = 0; i < state.labelSizes.length; i += 1) {
    const s = state.labelSizes[i];
    const w = Number(s.width_mm);
    const h = Number(s.height_mm);
    const label = s.name ? `${s.name} (${w}×${h} mm)` : `${w}×${h} mm`;
    dom.labelSizePresetSelect.add(new Option(label, String(i)));
  }
  syncLabelSizeSelectToCurrent();
}

function syncLabelSizeSelectToCurrent() {
  const idx = state.labelSizes.findIndex(
    (s) =>
      Math.abs(Number(s.width_mm) - state.label.width_mm) <= 0.5 &&
      Math.abs(Number(s.height_mm) - state.label.height_mm) <= 0.5
  );
  dom.labelSizePresetSelect.value = idx >= 0 ? String(idx) : "custom";
}

function renderDriverPresetsSelect() {
  const { supported, presets } = state.driverPresets;
  const validPresets = (presets || []).filter((p) => p.valid !== false);
  dom.labelPresetGroup.hidden = !supported || validPresets.length === 0;
  dom.labelPresetSelect.innerHTML = "";
  dom.labelPresetSelect.add(new Option("使用队列默认", ""));
  for (const p of validPresets) {
    dom.labelPresetSelect.add(new Option(p.name + (p.is_default ? "（默认）" : ""), p.id));
  }
  if (!validPresets.some((p) => p.id === state.selectedPresetId)) {
    state.selectedPresetId = "";
  }
  dom.labelPresetSelect.value = state.selectedPresetId;
}

function syncLabelMetaInputs() {
  dom.labelNameInput.value = state.label.name;
  dom.labelWidthInput.value = String(state.label.width_mm);
  dom.labelHeightInput.value = String(state.label.height_mm);
  dom.labelDpiSelect.value = String(state.label.dpi || 300);
  const bg = state.label.background || "#ffffff";
  if (/^#[0-9a-fA-F]{6}$/.test(bg)) dom.labelBgInput.value = bg;
  dom.labelBgText.value = bg;
  syncLabelSizeSelectToCurrent();
}

function getCurrentLabelPrinterMismatch() {
  if (!state.selectedPrinter) return null;
  const cachedSizes = printerSizesCache.get(state.selectedPrinter.trim().toLowerCase());
  const sizeOutOfRange =
    Boolean(cachedSizes) && !doesTemplateFitPrinterSizes(state.label, cachedSizes, state.selectedPrinter);
  const notRecommended =
    Array.isArray(state.activeRecommendedPrinters) &&
    state.activeRecommendedPrinters.length > 0 &&
    !isPrinterRecommended(
      state.selectedPrinter,
      state.activeRecommendedPrinters,
      state.activeRecommendedPrinterNames
    );

  if (!sizeOutOfRange && !notRecommended) return null;

  const recItems = notRecommended
    ? buildRecommendedDisplayItems(state.activeRecommendedPrinters, state.activeRecommendedPrinterNames)
    : [];
  const firstQueue = recItems.find((item) => item.queueName)?.queueName || "";
  const recLabels = recItems.map((item) => item.text);
  const sizeStr = `${state.label.width_mm}×${state.label.height_mm} mm`;

  if (notRecommended && recLabels.length > 0) {
    return {
      mobileText: "⚠ 尺寸不在该打印机耗材内",
      desktopText: `⚠ 当前模板（${sizeStr}）与“${state.selectedPrinter}”耗材不匹配，推荐切换为 ${recLabels.join("、")}`,
      recommendedQueueName: firstQueue,
    };
  }
  return {
    mobileText: "⚠ 尺寸不在该打印机耗材内",
    desktopText: `⚠ 当前标签尺寸（${sizeStr}）不在“${state.selectedPrinter}”可用耗材范围内`,
    recommendedQueueName: "",
  };
}

function setCopies(val) {
  const maxCopies = Math.max(1, Math.round(Number(state.maxCopies) || DEFAULT_MAX_COPIES));
  state.copies = clamp(Math.round(Number(val) || 1), 1, maxCopies);
  state.lastPrintRetry = null;
  dom.labelCopiesInput.max = String(maxCopies);
  dom.labelCopiesInput.value = String(state.copies);
  dom.labelCopiesDec.disabled = state.copies <= 1;
  dom.labelCopiesInc.disabled = state.copies >= maxCopies;
  updatePrintSummaries();
}

function updatePrintSummaries() {
  const count = state.dataMode === "batch" ? state.batchRecords.length : 1;
  const totalSheets = count * state.copies;
  const batchNote =
    state.dataMode === "batch"
      ? count > 0
        ? `批量 ${count} 条 × ${state.copies} 份 = 共 ${totalSheets} 张`
        : "批量模式：请先粘贴 CSV/TSV 数据"
      : `将打印 ${totalSheets} 张标签（${state.copies} 份）`;

  dom.labelPrintSummary.textContent = batchNote;
  dom.mobileLabelSummary.textContent = `${state.label.width_mm}×${state.label.height_mm} mm · ${
    state.dataMode === "batch" ? `${totalSheets} 张（批量）` : `${totalSheets} 张`
  }`;
  dom.mobileLabelPrinter.textContent = state.selectedPrinter || "未选择打印机";

  const mismatch = getCurrentLabelPrinterMismatch();
  if (dom.labelMobilePrintBar) {
    dom.labelMobilePrintBar.classList.toggle("is-mismatch", Boolean(mismatch));
  }
  if (dom.mobilePrintMismatch) {
    dom.mobilePrintMismatch.textContent = mismatch ? mismatch.mobileText : "";
    dom.mobilePrintMismatch.classList.toggle("hidden", !mismatch);
  }
  if (dom.desktopPrintMismatch) {
    dom.desktopPrintMismatch.innerHTML = "";
    if (mismatch) {
      const msg = document.createElement("span");
      msg.textContent = mismatch.desktopText;
      dom.desktopPrintMismatch.appendChild(msg);
      if (mismatch.recommendedQueueName) {
        const swBtn = document.createElement("button");
        swBtn.type = "button";
        swBtn.className = "btn btn-secondary btn-xs print-mismatch-switch-btn";
        swBtn.textContent = `切换到 ${mismatch.recommendedQueueName}`;
        swBtn.addEventListener("click", () => {
          onPrinterChanged(mismatch.recommendedQueueName);
          showToast(`已切换到推荐打印机：${formatPrinterWithModel(mismatch.recommendedQueueName)}`, "success");
        });
        dom.desktopPrintMismatch.appendChild(swBtn);
      }
      dom.desktopPrintMismatch.classList.remove("hidden");
    } else {
      dom.desktopPrintMismatch.classList.add("hidden");
    }
  }

  const canPrint =
    Boolean(state.selectedPrinter) &&
    !state.printing &&
    (state.dataMode !== "batch" || state.batchRecords.length > 0);
  dom.printLabelBtn.disabled = !canPrint;
  dom.mobilePrintLabelBtn.disabled = !canPrint;
  dom.headerPrintBtn.disabled = !canPrint;
}

// ==================== 模板 CRUD ====================

async function loadTemplates() {
  try {
    state.templates = await listTemplates();
    state.templatesLoaded = true;
    if (state.templateId) {
      const matched = state.templates.find((t) => t.id === state.templateId);
      if (matched) {
        state.templateBuiltin = Boolean(matched.builtin);
        if (Array.isArray(matched.recommended_printers) && matched.recommended_printers.length > 0) {
          state.activeRecommendedPrinters = [...matched.recommended_printers];
        }
        state.activeRecommendedPrinterNames = Array.isArray(matched.recommended_printer_names)
          ? [...matched.recommended_printer_names]
          : null;
      }
    }
    syncBuiltinUIState();
    updatePrinterRecommendBanner();
    updatePrintSummaries();
    renderTplPrinterPickerStep();
    renderTemplateList();
  } catch (err) {
    if (err instanceof ApiError && err.status === 401) return;
    // 后端尚未实现或暂时不可用时保持草稿功能不受影响
    state.templates = [];
    state.templatesLoaded = true;
    renderTplPrinterPickerStep();
    renderTemplateList();
  }
}

async function openTemplateById(id, { asNew = false } = {}) {
  try {
    const summary = state.templates.find((item) => item.id === id) || { id };
    const res = await getTemplateCached(summary);
    if (!res || !res.label) throw new Error("模板内容为空");

    const isBuiltin = Boolean(res.builtin || summary.builtin);
    const recommendedPrinters =
      Array.isArray(res.recommended_printers) && res.recommended_printers.length > 0
        ? res.recommended_printers
        : Array.isArray(summary.recommended_printers)
          ? summary.recommended_printers
          : [];
    const recommendedPrinterNames = Array.isArray(res.recommended_printer_names)
      ? res.recommended_printer_names
      : Array.isArray(summary.recommended_printer_names)
        ? summary.recommended_printer_names
        : null;
    const sampleVars =
      (res.sample_variables && typeof res.sample_variables === "object" ? res.sample_variables : null) ||
      (summary.sample_variables && typeof summary.sample_variables === "object" ? summary.sample_variables : null);

    state.label = normalizeLabel(res.label);
    if (asNew) {
      state.templateId = null;
      state.templateBuiltin = false;
      state.label.name = `${state.label.name}（副本）`.slice(0, 80);
      state.dirty = true;
    } else {
      state.templateId = res.id || id;
      state.templateBuiltin = isBuiltin;
      state.dirty = false;
    }
    state.selectedId = null;

    // 载入内置模板（或以此新建）时自动填入 sample_variables
    if (sampleVars && Object.keys(sampleVars).length > 0) {
      state.variables = { ...state.variables, ...sampleVars };
      if (state.dataMode === "batch" && state.batchRecords.length === 0) {
        state.dataMode = "single";
        for (const btn of dom.dataModeGroup.querySelectorAll(".seg-btn")) {
          const active = btn.dataset.dataMode === "single";
          btn.classList.toggle("active", active);
          btn.setAttribute("aria-pressed", active ? "true" : "false");
        }
        dom.singleVarsSection.classList.remove("hidden");
        dom.batchVarsSection.classList.add("hidden");
      }
    }

    state.activeRecommendedPrinters = [...recommendedPrinters];
    state.activeRecommendedPrinterNames = recommendedPrinterNames ? [...recommendedPrinterNames] : null;
    state.recommendBannerDismissed = false;
    syncBuiltinUIState();
    updatePrinterRecommendBanner();
    syncAllUI({ rebuildProps: true, triggerRender: true, immediateRender: true });

    // 手机模板库视图 (#templates) 中选中或以此新建模板后，自动切回编辑器 (#editor)
    if (MOBILE_VIEW_MQ.matches && getLabelViewFromHash() === "templates") {
      window.location.hash = "#editor";
    }

    const needSwitchPrinter =
      recommendedPrinters.length > 0 &&
      Boolean(state.selectedPrinter) &&
      !isPrinterRecommended(state.selectedPrinter, recommendedPrinters, recommendedPrinterNames);
    if (needSwitchPrinter) {
      const recLabels = buildRecommendedDisplayItems(recommendedPrinters, recommendedPrinterNames).map(
        (item) => item.text
      );
      showToast(
        `已载入“${state.label.name}”，打印前需切换到推荐打印机：${recLabels.join("、")}`,
        "info",
        4800
      );
    } else if (asNew) {
      showToast(`已基于“${res.label.name || summary.name || id}”新建副本，可直接编辑并保存`, "success");
    } else if (isBuiltin) {
      showToast(`已载入内置模板“${state.label.name}”（已填入示例变量）`, "success");
    } else {
      showToast(`已打开模板“${state.label.name}”`, "success");
    }
  } catch (err) {
    showToast(`打开模板失败：${getErrMsg(err)}`, "error");
  }
}

async function handleSaveTemplate(forceSaveAs = false) {
  const name = (state.label.name || "").trim();
  const mustSaveAs = forceSaveAs || !state.templateId || state.templateBuiltin;
  if (mustSaveAs) {
    const promptMsg = state.templateBuiltin
      ? "内置模板不可覆盖，请另存为新模板："
      : forceSaveAs
        ? "另存为新模板，请输入名称："
        : "保存模板，请输入名称：";
    const defaultName = state.templateBuiltin && !name.endsWith("（副本）")
      ? `${name || "新建标签"}（副本）`
      : name || "新建标签";
    const input = window.prompt(promptMsg, defaultName);
    if (!input || !input.trim()) return;
    state.label.name = input.trim().slice(0, 80);
    dom.labelNameInput.value = state.label.name;
    try {
      const created = await createTemplate(buildStrictLabelPayload(state.label));
      state.templateId = created?.id || null;
      state.templateBuiltin = false;
      state.dirty = false;
      syncBuiltinUIState();
      saveDraft();
      await loadTemplates();
      showToast(`已另存为我的模板“${state.label.name}”`, "success");
    } catch (err) {
      showToast(`保存模板失败：${getErrMsg(err)}`, "error");
    }
    return;
  }

  try {
    await updateTemplate(state.templateId, buildStrictLabelPayload(state.label));
    state.dirty = false;
    saveDraft();
    await loadTemplates();
    showToast(`已更新模板“${state.label.name}”`, "success");
  } catch (err) {
    if (err instanceof ApiError && (err.status === 404 || err.status === 403)) {
      state.templateId = null;
      state.templateBuiltin = false;
      syncBuiltinUIState();
      await handleSaveTemplate(true);
      return;
    }
    showToast(`保存模板失败：${getErrMsg(err)}`, "error");
  }
}

// ==================== 打印提交 ====================

const BATCH_ITEM_STATE_MAP = {
  submitted: { label: "已提交", cls: "badge-success" },
  uncertain: { label: "失败 / 状态不确定", cls: "badge-danger" },
  submitting: { label: "提交中断", cls: "badge-danger" },
  pending: { label: "未提交", cls: "badge-neutral" },
};

function isIppPwgRejection(text) {
  return /PWG\s*Raster|不支持.*标签.*点阵|仅.*PDF.*不支持/i.test(String(text || ""));
}

function formatAdjustmentLine(adj) {
  const name = adj.display_name || adj.feature || "打印参数";
  const req = adj.requested_display ?? adj.requested ?? "";
  const act = adj.actual_display ?? adj.actual ?? "";
  const change = req !== "" || act !== "" ? `${req} → ${act}` : "";
  const reason = adj.reason ? `（${adj.reason}）` : "";
  return `${name}${change ? `：${change}` : ""}${reason}`;
}

function summarizeRecord(rec) {
  if (!rec || typeof rec !== "object") return "";
  const vals = Object.values(rec)
    .map((v) => String(v ?? "").trim())
    .filter(Boolean);
  return vals.slice(0, 2).join(" · ").slice(0, 36);
}

function appendResultSection(container, titleText, itemsList) {
  if (!itemsList || itemsList.length === 0) return;
  const sec = document.createElement("div");
  sec.className = "print-result-section";
  const heading = document.createElement("div");
  heading.className = "print-result-section-title";
  heading.textContent = titleText;
  const ul = document.createElement("ul");
  ul.className = "print-result-list";
  for (const text of itemsList) {
    const li = document.createElement("li");
    li.textContent = text;
    ul.appendChild(li);
  }
  sec.append(heading, ul);
  container.appendChild(sec);
}

function appendIppRejectionHint(container) {
  const hint = document.createElement("div");
  hint.className = "print-result-hint";
  hint.textContent =
    "该原生 IPP 队列仅支持 PDF、不支持 PWG Raster，无法按设备点阵精确输出标签与条码。请改选专用标签打印机或对应的 Windows 驱动队列，或切换到“文档”页打印。";
  container.appendChild(hint);
}

function focusPrintPanel() {
  setInspectorTab("print");
  if (window.innerWidth < 1080) {
    setMobileTab("print");
  }
}

function renderPrintSuccessCard(res, fallbackRecords) {
  const jobIds = Array.isArray(res?.job_ids) ? res.job_ids : [];
  const recordCount = res?.records ?? fallbackRecords;
  const sheets = res?.sheets ?? recordCount * state.copies;
  const warnings = Array.isArray(res?.warnings) ? res.warnings : [];
  const adjustments = Array.isArray(res?.adjustments) ? res.adjustments : [];
  const hasNotice = warnings.length > 0 || adjustments.length > 0;

  dom.printResultCard.className = `print-result-card${hasNotice ? " has-warn" : ""}`;
  dom.printResultCard.innerHTML = "";

  const title = document.createElement("div");
  title.className = "print-result-title";
  title.textContent = `已提交打印：${recordCount} 条记录，共 ${sheets} 张`;
  dom.printResultCard.appendChild(title);

  const metaParts = [];
  if (res?.batch_id) metaParts.push(`批次 ${res.batch_id}`);
  if (jobIds.length > 0) metaParts.push(`作业 ${jobIds.join(", ")}`);
  if (metaParts.length > 0) {
    const meta = document.createElement("div");
    meta.className = "print-result-meta";
    meta.textContent = metaParts.join(" · ");
    dom.printResultCard.appendChild(meta);
  }

  if (adjustments.length > 0) {
    appendResultSection(
      dom.printResultCard,
      `驱动参数已调整（${adjustments.length} 项）`,
      adjustments.map(formatAdjustmentLine)
    );
  }

  if (warnings.length > 0) {
    appendResultSection(dom.printResultCard, `打印警告（${warnings.length} 条）`, warnings);
  }

  dom.printResultCard.classList.remove("hidden");
  if (hasNotice) {
    focusPrintPanel();
  }
}

async function renderPrintErrorCard(err, payload, idempotencyKey) {
  const data = err instanceof ApiError && err.data && typeof err.data === "object" ? err.data : null;
  const detail = getErrMsg(err);
  const status = err instanceof ApiError ? err.status : 0;
  const hasBatchData = Boolean(
    data && (data.batch_id || Array.isArray(data.items) || data.attempted_job_id || Array.isArray(data.job_ids))
  );

  // 查询作业表以获取失败项的具体错误原因（如上游 IPP 不支持 PWG Raster / 缺纸等）
  const jobErrorMap = new Map();
  if (hasBatchData && (data.attempted_job_id || Array.isArray(data.items))) {
    const jobsList = await fetchJobs();
    for (const job of jobsList) {
      if (job?.job_id && job?.error) {
        jobErrorMap.set(job.job_id, job.error);
      }
    }
  }

  const attemptedErr = data?.attempted_job_id ? jobErrorMap.get(data.attempted_job_id) || "" : "";
  const isPwgBlocked = isIppPwgRejection(detail) || isIppPwgRejection(attemptedErr);
  const submittedIds = Array.isArray(data?.job_ids) ? data.job_ids : [];
  const items = Array.isArray(data?.items) ? data.items : [];
  const recordsList = Array.isArray(payload.records) ? payload.records : [payload.variables || {}];

  dom.printResultCard.className = "print-result-card is-error";
  dom.printResultCard.innerHTML = "";

  const title = document.createElement("div");
  title.className = "print-result-title";
  if (isPwgBlocked && submittedIds.length === 0) {
    title.textContent = "该打印队列不支持标签点阵打印";
  } else if (status === 409 && hasBatchData) {
    title.textContent = "批次已提交或中断，不能自动重试";
  } else if (hasBatchData && items.length > 0) {
    title.textContent =
      submittedIds.length > 0
        ? `批量打印部分失败（已成功 ${submittedIds.length} / 共 ${items.length} 条）`
        : `打印提交中断（共 ${items.length} 条均未完成）`;
  } else {
    title.textContent = "打印失败";
  }
  dom.printResultCard.appendChild(title);

  const reasonEl = document.createElement("div");
  reasonEl.textContent = isPwgBlocked && attemptedErr ? attemptedErr : detail;
  dom.printResultCard.appendChild(reasonEl);

  if (data?.batch_id) {
    const meta = document.createElement("div");
    meta.className = "print-result-meta";
    const metaParts = [`批次 ${data.batch_id}`];
    if (submittedIds.length > 0) {
      metaParts.push(`已提交作业 ${submittedIds.join(", ")}`);
    }
    meta.textContent = metaParts.join(" · ");
    dom.printResultCard.appendChild(meta);
  }

  if (isPwgBlocked) {
    appendIppRejectionHint(dom.printResultCard);
  }

  if (items.length > 0 && !(isPwgBlocked && items.length === 1 && submittedIds.length === 0)) {
    const sec = document.createElement("div");
    sec.className = "print-result-section";
    const heading = document.createElement("div");
    heading.className = "print-result-section-title";
    heading.textContent = `逐条提交状态（成功 ${submittedIds.length} 条，失败/未提交 ${items.length - submittedIds.length} 条）`;
    const list = document.createElement("ul");
    list.className = "batch-item-list";
    const failedIdx = typeof data?.failed_index === "number"
      ? data.failed_index
      : typeof data?.attempted_index === "number"
        ? data.attempted_index
        : -1;

    for (let i = 0; i < items.length; i += 1) {
      const item = items[i];
      const st = BATCH_ITEM_STATE_MAP[item.state] || { label: item.state || "未知", cls: "badge-neutral" };
      const row = document.createElement("li");
      row.className = "batch-item-row";

      const head = document.createElement("div");
      head.className = "batch-item-head";
      const label = document.createElement("span");
      const recSummary = summarizeRecord(recordsList[i]);
      label.textContent = `第 ${i + 1} 条${recSummary ? ` · ${recSummary}` : ""}`;
      const badge = document.createElement("span");
      badge.className = `badge ${st.cls}`;
      badge.textContent = st.label;
      head.append(label, badge);

      const jid = document.createElement("div");
      jid.className = "batch-item-id";
      jid.textContent = item.job_id || "";
      row.append(head, jid);

      const itemErr = jobErrorMap.get(item.job_id) || (i === failedIdx ? attemptedErr : "");
      if (itemErr && item.state !== "submitted") {
        const errLine = document.createElement("div");
        errLine.className = "batch-item-reason";
        errLine.textContent = `原因：${itemErr}`;
        row.appendChild(errLine);
      }
      list.appendChild(row);
    }
    sec.append(heading, list);
    dom.printResultCard.appendChild(sec);
  }

  // 网络超时 / 503 / 504 时允许复用同一 Idempotency-Key 安全重试
  const canSafeRetry = Boolean(idempotencyKey) && (status === 0 || status === 503 || status === 504);
  if (canSafeRetry) {
    state.lastPrintRetry = {
      key: idempotencyKey,
      fingerprint: JSON.stringify(payload),
      payload,
    };
    const actions = document.createElement("div");
    actions.className = "print-result-actions";
    const retryBtn = document.createElement("button");
    retryBtn.type = "button";
    retryBtn.id = "retryPrintBtn";
    retryBtn.className = "btn btn-secondary btn-xs";
    retryBtn.textContent = "重试提交（复用幂等键）";
    retryBtn.addEventListener("click", () => handlePrintLabel({ isRetry: true }));
    actions.appendChild(retryBtn);
    dom.printResultCard.appendChild(actions);
  } else {
    state.lastPrintRetry = null;
  }

  dom.printResultCard.classList.remove("hidden");
  focusPrintPanel();

  if (isPwgBlocked) {
    showToast("该原生 IPP 队列不支持 PWG Raster，无法打印标签，请改选标签机或 Windows 队列", "error", 5500);
  } else if (hasBatchData && submittedIds.length > 0) {
    showToast(`批量打印部分失败：已提交 ${submittedIds.length}/${items.length} 条，请核对下方详情`, "error", 5500);
  } else {
    showToast(`打印失败：${attemptedErr || detail}`, "error", 4800);
  }
}

async function handlePrintLabel({ isRetry = false } = {}) {
  if (!state.selectedPrinter) {
    showToast("请先选择一台标签打印机", "error");
    return;
  }
  if (state.dataMode === "batch" && state.batchRecords.length === 0) {
    showToast("批量模式下请先粘贴 CSV/TSV 记录", "error");
    return;
  }
  const missingImg = state.label.elements.find((el) => el.type === "image" && !el.src);
  if (missingImg) {
    selectElement(missingImg.id);
    showToast("有图片元素尚未上传图片，请先上传图片或删除该元素", "error", 4500);
    return;
  }

  state.printing = true;
  updatePrintSummaries();
  dom.printResultCard.classList.add("hidden");

  const payload = {
    printer: state.selectedPrinter,
    label: buildStrictLabelPayload(state.label),
    copies: state.copies,
    settings: buildLabelSettings(),
  };
  if (state.dataMode === "batch") {
    payload.records = state.batchRecords;
  } else {
    payload.variables = getActivePreviewVariables();
  }

  const fingerprint = JSON.stringify(payload);
  let idempotencyKey = null;
  if (state.dataMode === "batch") {
    if (isRetry && state.lastPrintRetry && state.lastPrintRetry.fingerprint === fingerprint) {
      idempotencyKey = state.lastPrintRetry.key;
    } else {
      idempotencyKey = generateIdempotencyKey();
    }
  } else if (isRetry && state.lastPrintRetry && state.lastPrintRetry.fingerprint === fingerprint) {
    idempotencyKey = state.lastPrintRetry.key;
  }

  try {
    const res = await printLabel(payload, { idempotencyKey });
    state.lastPrintRetry = null;
    const recordCount = res?.records ?? (state.dataMode === "batch" ? state.batchRecords.length : 1);
    const sheets = res?.sheets ?? recordCount * state.copies;
    const warnings = Array.isArray(res?.warnings) ? res.warnings : [];
    const adjustments = Array.isArray(res?.adjustments) ? res.adjustments : [];

    renderPrintSuccessCard(res, recordCount);

    const noticeCount = warnings.length + adjustments.length;
    showToast(
      noticeCount > 0
        ? `已提交 ${sheets} 张标签（含 ${adjustments.length ? `${adjustments.length} 项参数调整` : ""}${adjustments.length && warnings.length ? "、" : ""}${warnings.length ? `${warnings.length} 条警告` : ""}）`
        : `已提交 ${sheets} 张标签到 ${state.selectedPrinter}`,
      noticeCount > 0 ? "info" : "success"
    );
  } catch (err) {
    if (err instanceof ApiError && err.status === 401) return;
    await renderPrintErrorCard(err, payload, idempotencyKey);
  } finally {
    state.printing = false;
    updatePrintSummaries();
  }
}

// ==================== 两步模板页（第一步选打印机 → 第二步浏览该机模板） ====================

function getTemplatesMatchingPrinterObj(printerObj) {
  if (!printerObj?.name) return [];
  const pName = printerObj.name;
  const cachedSizes = printerSizesCache.get(pName.trim().toLowerCase());
  return state.templates.filter((tpl) => {
    if (Array.isArray(tpl.recommended_printers) && tpl.recommended_printers.length > 0) {
      return isPrinterRecommended(pName, tpl.recommended_printers, tpl.recommended_printer_names);
    }
    return cachedSizes ? doesTemplateFitPrinterSizes(tpl, cachedSizes, pName) : false;
  });
}

function summarizePrinterConsumables(printerObj, matchedTemplates) {
  const probe = [printerObj?.driver, printerObj?.model, printerObj?.name].filter(Boolean).join(" ");
  const builtinMatched = matchedTemplates.filter((t) => t.builtin);
  const sourceTemplates = builtinMatched.length > 0 ? builtinMatched : matchedTemplates;
  if (isLwPrinter(printerObj)) {
    const widths = new Set();
    for (const tpl of sourceTemplates) {
      const w = Number(tpl?.width_mm);
      const h = Number(tpl?.height_mm);
      if (Number.isFinite(w) && Number.isFinite(h) && w > 0 && h > 0) {
        const s = Math.round(Math.min(w, h));
        if (RIBBON_TAPE_WIDTHS.has(s)) widths.add(s);
      }
    }
    const sorted = [...widths].sort((a, b) => a - b);
    if (sorted.length > 0) return `色带 ${sorted.join("/")}mm`;
    return printerObj?.comment || "色带标签（6/12/18/24mm）";
  }

  const sizeLabels = [];
  const seen = new Set();
  for (const tpl of sourceTemplates) {
    const b = getTemplateSizeBucket(tpl);
    if (b && !seen.has(b.key)) {
      seen.add(b.key);
      sizeLabels.push(b.label);
    }
  }

  if (/tm-?c/i.test(probe)) {
    return sizeLabels.length > 0 ? `30mm 彩色连续纸（${sizeLabels.slice(0, 3).join(" / ")}）` : "30mm 彩色连续纸";
  }
  if (/dl-?\d|deli/i.test(probe)) {
    return sizeLabels.length > 0 ? `${sizeLabels.slice(0, 2).join(" / ")} 热敏纸` : "热敏标签纸";
  }
  if (sizeLabels.length > 0) {
    return `${sizeLabels.slice(0, 3).join(" / ")} mm`;
  }
  return printerObj?.comment || getPrinterShortModel(printerObj) || printerObj?.driver || "通用纸张";
}

function createTplPrinterCard(printerObj) {
  const matched = getTemplatesMatchingPrinterObj(printerObj);
  const st = PRINTER_STATUS_MAP[printerObj.status] || PRINTER_STATUS_MAP.unknown;
  const isDimmed = ["offline", "error", "paused"].includes(printerObj.status);
  const isSelected = !state.templateShowAllPrinters && state.selectedPrinter === printerObj.name;
  const modelText = getPrinterShortModel(printerObj) || printerObj.driver || "";
  const consumableText = summarizePrinterConsumables(printerObj, matched);

  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = `tpl-printer-card${isSelected ? " is-selected" : ""}${isDimmed ? " is-dimmed" : ""}`;
  btn.dataset.printerName = printerObj.name;
  btn.setAttribute("role", "listitem");
  btn.addEventListener("click", () => selectTplStepPrinter(printerObj.name));

  const top = document.createElement("div");
  top.className = "tpl-printer-card-top";
  const titleWrap = document.createElement("div");
  titleWrap.className = "tpl-printer-card-title";
  const nameEl = document.createElement("span");
  nameEl.className = "tpl-printer-card-name";
  nameEl.textContent = printerObj.name;
  titleWrap.appendChild(nameEl);
  if (modelText && modelText.toLowerCase() !== printerObj.name.toLowerCase()) {
    const modelEl = document.createElement("span");
    modelEl.className = "tpl-printer-card-model";
    modelEl.textContent = `· ${modelText}`;
    titleWrap.appendChild(modelEl);
  }
  const badge = document.createElement("span");
  badge.className = `status-badge ${st.cls}`;
  badge.textContent = st.label;
  top.append(titleWrap, badge);

  const bottom = document.createElement("div");
  bottom.className = "tpl-printer-card-bottom";
  const media = document.createElement("span");
  media.className = "tpl-printer-card-media";
  media.textContent = consumableText;
  const countEl = document.createElement("span");
  countEl.className = "tpl-printer-card-count";
  countEl.textContent = `${matched.length} 个模板`;
  bottom.append(media, countEl);

  btn.append(top, bottom);
  return btn;
}

function renderTplPrinterPickerStep() {
  if (!dom.tplLabelPrintersGrid) return;
  const labelPrinters = state.printers.filter((p) => p.kind === "label");
  const otherPrinters = state.printers.filter((p) => p.kind !== "label");

  dom.tplLabelPrintersGrid.innerHTML = "";
  for (const p of labelPrinters) {
    dom.tplLabelPrintersGrid.appendChild(createTplPrinterCard(p));
  }
  dom.tplNoLabelPrintersHint?.classList.toggle("hidden", labelPrinters.length > 0 || !state.printersLoaded);

  if (dom.tplOtherPrintersWrap && dom.tplOtherPrintersGrid) {
    dom.tplOtherPrintersGrid.innerHTML = "";
    if (otherPrinters.length > 0) {
      dom.tplOtherPrintersWrap.classList.remove("hidden");
      if (dom.tplOtherPrintersSummary) {
        dom.tplOtherPrintersSummary.textContent = `其他打印机（${otherPrinters.length}）`;
      }
      if (labelPrinters.length === 0) {
        dom.tplOtherPrintersWrap.open = true;
      }
      for (const p of otherPrinters) {
        dom.tplOtherPrintersGrid.appendChild(createTplPrinterCard(p));
      }
    } else {
      dom.tplOtherPrintersWrap.classList.add("hidden");
    }
  }

  if (dom.tplBrowseAllBtn) {
    dom.tplBrowseAllBtn.textContent =
      state.templates.length > 0 ? `浏览全部打印机的模板（${state.templates.length}）` : "浏览全部打印机的模板";
  }
}

function updateTplSelectedPrinterBar() {
  if (!dom.tplSelectedPrinterName) return;
  if (state.templateShowAllPrinters) {
    dom.tplSelectedPrinterName.textContent = "全部打印机";
    dom.tplSelectedPrinterStatus?.classList.add("hidden");
    return;
  }
  const p = getPrinterByName(state.selectedPrinter);
  if (!p) {
    dom.tplSelectedPrinterName.textContent = state.selectedPrinter || "未选择打印机";
    dom.tplSelectedPrinterStatus?.classList.add("hidden");
    return;
  }
  const modelOrDriver = String(p.model || p.driver || "").trim();
  dom.tplSelectedPrinterName.textContent =
    modelOrDriver && modelOrDriver.toLowerCase() !== p.name.toLowerCase()
      ? `${p.name} · ${modelOrDriver}`
      : p.name;
  if (dom.tplSelectedPrinterStatus) {
    const st = PRINTER_STATUS_MAP[p.status] || PRINTER_STATUS_MAP.unknown;
    dom.tplSelectedPrinterStatus.className = `status-badge ${st.cls}`;
    dom.tplSelectedPrinterStatus.textContent = st.label;
  }
}

function setTplStep(step) {
  state.tplStep = step === "browse" ? "browse" : "pick-printer";
  document.body.dataset.tplStep = state.tplStep;
  if (state.tplStep === "pick-printer") {
    renderTplPrinterPickerStep();
  } else {
    updateTplSelectedPrinterBar();
    renderTemplateList();
  }
  if (MOBILE_VIEW_MQ.matches && state.labelView === "templates") {
    window.scrollTo({ top: 0, behavior: "instant" });
  }
}

async function selectTplStepPrinter(printerName) {
  try {
    window.localStorage.setItem(TPL_STEP_PRINTER_STORAGE_KEY, printerName);
  } catch {
    // ignore
  }
  state.templateShowAllPrinters = false;
  saveTemplateFilters();
  setTplStep("browse");
  await onPrinterChanged(printerName);
  updateTplSelectedPrinterBar();
}

function selectTplBrowseAll() {
  try {
    window.localStorage.setItem(TPL_STEP_PRINTER_STORAGE_KEY, "__all__");
  } catch {
    // ignore
  }
  state.templateShowAllPrinters = true;
  saveTemplateFilters();
  setTplStep("browse");
}

// ==================== Tab 与 #templates / #editor 视图切换 ====================

const MOBILE_VIEW_MQ = window.matchMedia("(max-width: 767px)");
let focusTemplatesTimer = null;

function getLabelViewFromHash() {
  return window.location.hash.trim().toLowerCase() === "#templates" ? "templates" : "editor";
}

function applyLabelView({ fromNavigation = false } = {}) {
  const view = getLabelViewFromHash();
  const prevView = state.labelView;
  state.labelView = view;
  document.body.dataset.labelView = view;
  document.body.dataset.tplStep = state.tplStep;
  if (dom.workspace) {
    dom.workspace.dataset.labelView = view;
  }

  const isMobile = MOBILE_VIEW_MQ.matches;
  if (view === "templates") {
    if (isMobile) {
      if (state.tplStep === "pick-printer") {
        renderTplPrinterPickerStep();
      } else {
        updateTplSelectedPrinterBar();
        if (state.templatesLoaded && prevView !== "templates") {
          renderTemplateList();
        }
      }
      if (fromNavigation) {
        window.scrollTo({ top: 0, behavior: "instant" });
      }
    } else if (fromNavigation && dom.templateLibraryCard) {
      if (window.innerWidth < 1080) {
        setMobileTab("elements");
      }
      window.requestAnimationFrame(() => {
        const leftPane = dom.templateLibraryCard.closest(".label-left-pane");
        if (leftPane && window.innerWidth >= 1080) {
          const paneRect = leftPane.getBoundingClientRect();
          const cardRect = dom.templateLibraryCard.getBoundingClientRect();
          const targetTop = Math.max(0, leftPane.scrollTop + (cardRect.top - paneRect.top) - 4);
          leftPane.scrollTo({ top: targetTop, behavior: "smooth" });
        } else {
          dom.templateLibraryCard.scrollIntoView({ behavior: "smooth", block: "start" });
        }
        dom.templateLibraryCard.classList.add("is-focused-panel");
        if (focusTemplatesTimer) window.clearTimeout(focusTemplatesTimer);
        focusTemplatesTimer = window.setTimeout(() => {
          dom.templateLibraryCard.classList.remove("is-focused-panel");
        }, 1600);
        dom.templateSearchInput?.focus({ preventScroll: true });
      });
    }
  } else {
    window.requestAnimationFrame(() => {
      updateCanvasShellSize();
    });
  }
}

function setInspectorTab(tab) {
  state.activeInspectorTab = tab;
  for (const btn of dom.inspectorTabs.querySelectorAll(".seg-btn")) {
    const active = btn.dataset.tab === tab;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", active ? "true" : "false");
  }
  dom.tabProps.classList.toggle("hidden", tab !== "props");
  dom.tabVars.classList.toggle("hidden", tab !== "vars");
  dom.tabPrint.classList.toggle("hidden", tab !== "print");
}

function setMobileTab(tab) {
  state.activeMobileTab = tab;
  dom.workspace.dataset.activeMobileTab = tab;
  for (const btn of dom.mobileEditorTabs.querySelectorAll(".mobile-tab-btn")) {
    btn.classList.toggle("active", btn.dataset.mobileTab === tab);
  }
  if (tab === "props" || tab === "vars" || tab === "print") {
    setInspectorTab(tab);
  }
}

function setDataMode(mode) {
  state.dataMode = mode;
  for (const btn of dom.dataModeGroup.querySelectorAll(".seg-btn")) {
    const active = btn.dataset.dataMode === mode;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-pressed", active ? "true" : "false");
  }
  dom.singleVarsSection.classList.toggle("hidden", mode !== "single");
  dom.batchVarsSection.classList.toggle("hidden", mode !== "batch");
  renderVariablesPanel();
  saveDraft();
  scheduleRender(true);
}

// ==================== 全量 UI 同步 ====================

function syncAllUI({ rebuildProps = false, triggerRender = false, immediateRender = false } = {}) {
  syncLabelMetaInputs();
  updateCanvasShellSize();
  renderLayers();
  renderTemplateList();
  renderCanvasOverlay();
  if (rebuildProps) renderPropertiesForm();
  renderVariablesPanel();
  updateSelectionButtonsAndCoords();
  updatePrintSummaries();
  saveDraft();
  if (triggerRender) scheduleRender(immediateRender);
}

// ==================== 口令登录弹窗 ====================

function openLoginModal() {
  dom.loginError.classList.add("hidden");
  dom.loginPasswordInput.value = "";
  dom.loginModal.classList.remove("hidden");
  dom.loginPasswordInput.focus();
}

function closeLoginModal() {
  dom.loginModal.classList.add("hidden");
}

// ==================== 事件绑定与初始化 ====================

function bindEvents() {
  // 添加元素按钮
  dom.elementPalette.addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-add-type]");
    if (!btn) return;
    addElement(btn.dataset.addType);
  });

  // 画布空白区取消选中
  dom.canvasOverlay.addEventListener("pointerdown", (ev) => {
    if (ev.target === dom.canvasOverlay) {
      selectElement(null);
    }
  });

  // 标签名修改
  dom.labelNameInput.addEventListener("input", () => {
    state.label.name = dom.labelNameInput.value.slice(0, 80);
    state.dirty = true;
    saveDraft();
  });

  // 网格对齐切换
  dom.gridSnapGroup.addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-grid]");
    if (!btn) return;
    state.gridStep = Number(btn.dataset.grid);
    for (const s of dom.gridSnapGroup.querySelectorAll(".seg-btn")) {
      const active = s === btn;
      s.classList.toggle("active", active);
      s.setAttribute("aria-pressed", active ? "true" : "false");
    }
    updateCanvasShellSize();
  });

  // 缩放按钮
  dom.zoomOutBtn.addEventListener("click", () => {
    state.zoomMode = "manual";
    state.zoomPxPerMm = clamp(state.zoomPxPerMm * 0.85, 2, 24);
    updateCanvasShellSize();
  });
  dom.zoomInBtn.addEventListener("click", () => {
    state.zoomMode = "manual";
    state.zoomPxPerMm = clamp(state.zoomPxPerMm * 1.18, 2, 24);
    updateCanvasShellSize();
  });
  dom.zoomFitBtn.addEventListener("click", () => {
    state.zoomMode = "fit";
    updateCanvasShellSize();
  });

  // 选中元素工具栏
  dom.layerUpBtn.addEventListener("click", () => moveSelectedLayer(1));
  dom.layerDownBtn.addEventListener("click", () => moveSelectedLayer(-1));
  dom.duplicateElBtn.addEventListener("click", duplicateSelectedElement);
  dom.deleteElBtn.addEventListener("click", deleteSelectedElement);

  // 批量预览翻页
  dom.batchPrevBtn.addEventListener("click", () => {
    if (state.batchIndex > 0) {
      state.batchIndex -= 1;
      renderVariablesPanel();
      scheduleRender(true);
    }
  });
  dom.batchNextBtn.addEventListener("click", () => {
    if (state.batchIndex < state.batchRecords.length - 1) {
      state.batchIndex += 1;
      renderVariablesPanel();
      scheduleRender(true);
    }
  });

  // 右栏桌面 Tab & 手机 Tab
  dom.inspectorTabs.addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-tab]");
    if (btn) setInspectorTab(btn.dataset.tab);
  });
  dom.mobileEditorTabs.addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-mobile-tab]");
    if (btn) setMobileTab(btn.dataset.mobileTab);
  });

  // 变量模式与 CSV 输入
  dom.dataModeGroup.addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-data-mode]");
    if (btn) setDataMode(btn.dataset.dataMode);
  });
  dom.batchCsvInput.addEventListener("input", () => {
    state.batchText = dom.batchCsvInput.value;
    state.batchIndex = 0;
    renderVariablesPanel();
    saveDraft();
    scheduleRender();
  });
  dom.fillSampleCsvBtn.addEventListener("click", () => {
    const vars = extractVariables(state.label);
    const cols = vars.length ? vars : ["name", "price", "sku"];
    const sampleRow1 = cols.map((c, i) =>
      c === "name" ? "无线鼠标" : c === "price" ? "89.00" : c === "sku" ? "MS-1001" : `示例${i + 1}A`
    );
    const sampleRow2 = cols.map((c, i) =>
      c === "name" ? "机械键盘" : c === "price" ? "299.00" : c === "sku" ? "KB-2048" : `示例${i + 1}B`
    );
    const sampleRow3 = cols.map((c, i) =>
      c === "name" ? "Type-C 扩展坞" : c === "price" ? "149.00" : c === "sku" ? "HUB-309" : `示例${i + 1}C`
    );
    state.batchText = [cols.join(","), sampleRow1.join(","), sampleRow2.join(","), sampleRow3.join(",")].join("\n");
    state.batchIndex = 0;
    renderVariablesPanel();
    saveDraft();
    scheduleRender(true);
  });
  dom.clearCsvBtn.addEventListener("click", () => {
    state.batchText = "";
    state.batchIndex = 0;
    renderVariablesPanel();
    saveDraft();
    scheduleRender(true);
  });

  // 模板按钮与模板库搜索
  dom.newTemplateBtn.addEventListener("click", () => {
    if (state.dirty && !window.confirm("新建标签将清空当前画布元素，确定继续吗？")) return;
    state.label = createBlankLabel(state.label.width_mm, state.label.height_mm, state.label.dpi);
    state.templateId = null;
    state.templateBuiltin = false;
    state.activeRecommendedPrinters = [];
    state.activeRecommendedPrinterNames = null;
    state.recommendBannerDismissed = false;
    state.selectedId = state.label.elements[0]?.id || null;
    state.dirty = false;
    syncBuiltinUIState();
    updatePrinterRecommendBanner();
    syncAllUI({ rebuildProps: true, triggerRender: true, immediateRender: true });
    if (MOBILE_VIEW_MQ.matches && getLabelViewFromHash() === "templates") {
      window.location.hash = "#editor";
    }
    showToast("已新建空白标签", "info");
  });
  dom.saveTemplateBtn.addEventListener("click", () => handleSaveTemplate(false));
  dom.saveAsTemplateBtn.addEventListener("click", () => handleSaveTemplate(true));
  dom.refreshTemplatesBtn.addEventListener("click", loadTemplates);

  dom.templateSearchInput.addEventListener("input", () => {
    state.templateQuery = dom.templateSearchInput.value;
    dom.templateSearchClear.classList.toggle("hidden", !state.templateQuery);
    saveTemplateFilters();
    renderTemplateList();
  });
  dom.templateSearchClear.addEventListener("click", () => {
    state.templateQuery = "";
    dom.templateSearchInput.value = "";
    dom.templateSearchClear.classList.add("hidden");
    saveTemplateFilters();
    renderTemplateList();
    dom.templateSearchInput.focus();
  });
  dom.templateShowAllPrinters?.addEventListener("change", () => {
    state.templateShowAllPrinters = Boolean(dom.templateShowAllPrinters.checked);
    saveTemplateFilters();
    renderTemplateList();
  });
  dom.templateSizeFilter?.addEventListener("change", () => {
    state.templateSize = dom.templateSizeFilter.value || "all";
    saveTemplateFilters();
    renderTemplateList();
  });
  dom.templateClearFiltersBtn?.addEventListener("click", clearTemplateSubFilters);
  dom.templateClearFiltersInlineBtn?.addEventListener("click", clearTemplateSubFilters);
  dom.templateEmptyShowAllBtn?.addEventListener("click", () => {
    selectTplBrowseAll();
  });
  dom.tplBrowseAllBtn?.addEventListener("click", () => {
    selectTplBrowseAll();
  });
  dom.tplBackToPrintersBtn?.addEventListener("click", () => {
    setTplStep("pick-printer");
  });
  dom.printerRecommendDismiss.addEventListener("click", () => {
    state.recommendBannerDismissed = true;
    updatePrinterRecommendBanner();
  });

  // 打印机与尺寸
  dom.refreshLabelPrintersBtn.addEventListener("click", loadPrinters);
  dom.labelPrinterSelect.addEventListener("change", () => onPrinterChanged(dom.labelPrinterSelect.value));
  dom.labelSizePresetSelect.addEventListener("change", () => {
    const val = dom.labelSizePresetSelect.value;
    if (val === "custom") return;
    const item = state.labelSizes[Number(val)];
    if (!item) return;
    state.label.width_mm = roundMm(clamp(Number(item.width_mm) || 50, 1, 3276.7));
    state.label.height_mm = roundMm(clamp(Number(item.height_mm) || 30, 1, 3276.7));
    state.dirty = true;
    syncAllUI({ rebuildProps: true, triggerRender: true, immediateRender: true });
  });

  const onSizeInput = () => {
    const bounds = getDimensionBounds();
    const w = Number.parseFloat(dom.labelWidthInput.value);
    const h = Number.parseFloat(dom.labelHeightInput.value);
    if (Number.isFinite(w)) {
      state.label.width_mm = roundMm(clamp(w, bounds.minW, bounds.maxW));
      dom.labelWidthInput.value = String(state.label.width_mm);
    }
    if (Number.isFinite(h)) {
      state.label.height_mm = roundMm(clamp(h, bounds.minH, bounds.maxH));
      dom.labelHeightInput.value = String(state.label.height_mm);
    }
    state.dirty = true;
    syncLabelSizeSelectToCurrent();
    updateCanvasShellSize();
    renderCanvasOverlay();
    updatePrintSummaries();
    saveDraft();
    scheduleRender();
  };
  dom.labelWidthInput.addEventListener("change", onSizeInput);
  dom.labelHeightInput.addEventListener("change", onSizeInput);
  dom.labelDpiSelect.addEventListener("change", () => {
    state.label.dpi = Math.round(Number(dom.labelDpiSelect.value) || 300);
    state.dirty = true;
    updateCanvasShellSize();
    saveDraft();
    scheduleRender();
  });

  dom.labelBgInput.addEventListener("input", () => {
    state.label.background = normalizeHexColor(dom.labelBgInput.value, "#ffffff");
    dom.labelBgText.value = state.label.background;
    state.dirty = true;
    updateCanvasShellSize();
    saveDraft();
    scheduleRender();
  });
  dom.labelBgText.addEventListener("change", () => {
    const val = normalizeHexColor(dom.labelBgText.value, "#ffffff");
    state.label.background = val;
    dom.labelBgText.value = val;
    dom.labelBgInput.value = val;
    state.dirty = true;
    updateCanvasShellSize();
    saveDraft();
    scheduleRender();
  });

  dom.labelColorGroup.addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-color]");
    if (!btn) return;
    state.color = btn.dataset.color;
    state.lastPrintRetry = null;
    for (const s of dom.labelColorGroup.querySelectorAll(".seg-btn")) {
      const active = s === btn;
      s.classList.toggle("active", active);
      s.setAttribute("aria-pressed", active ? "true" : "false");
    }
    scheduleRender();
  });

  dom.labelCopiesDec.addEventListener("click", () => setCopies(state.copies - 1));
  dom.labelCopiesInc.addEventListener("click", () => setCopies(state.copies + 1));
  dom.labelCopiesInput.addEventListener("change", () => setCopies(dom.labelCopiesInput.value));

  dom.labelPresetSelect.addEventListener("change", () => {
    state.selectedPresetId = dom.labelPresetSelect.value;
    state.lastPrintRetry = null;
    scheduleRender();
  });

  // 打印按钮（页头 / 桌面面板 / 手机底栏）
  dom.printLabelBtn.addEventListener("click", () => handlePrintLabel());
  dom.mobilePrintLabelBtn.addEventListener("click", () => handlePrintLabel());
  dom.headerPrintBtn.addEventListener("click", () => handlePrintLabel());

  // 图片元素上传
  dom.labelImageFileInput.addEventListener("change", async () => {
    const file = dom.labelImageFileInput.files?.[0];
    const elId = state.pendingImageElementId;
    state.pendingImageElementId = null;
    if (!file || !elId) return;
    const el = state.label.elements.find((item) => item.id === elId && item.type === "image");
    if (!el) return;

    try {
      if (state.imageEmbedSmall && file.size <= INLINE_IMAGE_MAX_BYTES) {
        const dataUri = await new Promise((resolve, reject) => {
          const reader = new FileReader();
          reader.onload = () => resolve(String(reader.result || ""));
          reader.onerror = () => reject(new Error("读取图片失败"));
          reader.readAsDataURL(file);
        });
        el.src = dataUri;
        showToast("已内嵌小图到标签模板", "success");
      } else {
        const uploaded = await uploadImageFile(file);
        el.src = uploaded.file_id;
        showToast(`图片已上传（${uploaded.file_id}）`, "success");
      }
      renderPropertiesForm();
      onElementMutated({ refreshLayers: true });
    } catch (err) {
      showToast(`图片处理失败：${getErrMsg(err)}`, "error");
    }
  });

  // 登录表单
  dom.loginForm.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const pwd = dom.loginPasswordInput.value;
    dom.loginSubmitBtn.disabled = true;
    dom.loginError.classList.add("hidden");
    try {
      await login(pwd);
      closeLoginModal();
      showToast("登录成功", "success");
      await Promise.all([loadPrinters(), loadTemplates()]);
      scheduleRender(true);
    } catch (err) {
      dom.loginError.textContent = getErrMsg(err);
      dom.loginError.classList.remove("hidden");
    } finally {
      dom.loginSubmitBtn.disabled = false;
    }
  });

  // 全局快捷键：Ctrl/Cmd+P 打印、Ctrl/Cmd+S 保存、Ctrl/Cmd+D 复制、方向键微调、Delete 删除
  window.addEventListener("keydown", (ev) => {
    const mod = ev.ctrlKey || ev.metaKey;
    if (mod && ev.key.toLowerCase() === "s") {
      ev.preventDefault();
      handleSaveTemplate(false);
      return;
    }
    if (mod && ev.key.toLowerCase() === "p") {
      ev.preventDefault();
      handlePrintLabel();
      return;
    }
    if (ev.key === "Escape") {
      if (!dom.loginModal.classList.contains("hidden")) {
        closeLoginModal();
      } else {
        selectElement(null);
      }
      return;
    }

    const active = document.activeElement;
    const isTyping =
      active &&
      (active.tagName === "INPUT" ||
        active.tagName === "TEXTAREA" ||
        active.tagName === "SELECT" ||
        active.isContentEditable);
    if (isTyping) return;

    if (mod && ev.key.toLowerCase() === "d") {
      if (state.selectedId) {
        ev.preventDefault();
        duplicateSelectedElement();
      }
      return;
    }
    if (ev.key === "Delete" || ev.key === "Backspace") {
      if (state.selectedId) {
        ev.preventDefault();
        deleteSelectedElement();
      }
      return;
    }
    if (["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(ev.key) && state.selectedId) {
      ev.preventDefault();
      const base = state.gridStep > 0 ? state.gridStep : 0.5;
      const step = ev.shiftKey ? 5 : base;
      const dx = ev.key === "ArrowLeft" ? -step : ev.key === "ArrowRight" ? step : 0;
      const dy = ev.key === "ArrowUp" ? -step : ev.key === "ArrowDown" ? step : 0;
      nudgeSelected(dx, dy);
    }
  });

  window.addEventListener("hashchange", () => {
    applyLabelView({ fromNavigation: true });
  });
  MOBILE_VIEW_MQ.addEventListener("change", () => {
    applyLabelView({ fromNavigation: false });
  });

  window.addEventListener("resize", () => {
    if (state.zoomMode === "fit") {
      updateCanvasShellSize();
    }
  });
}

async function init() {
  registerUnauthorizedHandler(openLoginModal);

  if (IS_MOCK_MODE) {
    dom.mockBadge.classList.remove("hidden");
    dom.navDocLink.href = "./?mock=1";
    dom.navLabelLink.href = "./labels.html?mock=1";
  }

  restoreDraftIfAny();
  restoreTemplateFilters();
  if (!state.selectedId && state.label.elements.length > 0) {
    // 默认选中首个文字元素，方便用户直接看到属性面板
    const firstText = state.label.elements.find((e) => e.type === "text") || state.label.elements[0];
    state.selectedId = firstText.id;
  }

  dom.workspace.dataset.activeMobileTab = state.activeMobileTab;
  syncBuiltinUIState();
  applyLabelView({ fromNavigation: false });
  bindEvents();
  setDataMode(state.dataMode);
  syncAllUI({ rebuildProps: true, triggerRender: false });

  await Promise.all([loadPrinters(), loadTemplates()]);
  if (getLabelViewFromHash() === "templates") {
    applyLabelView({ fromNavigation: true });
  }
  scheduleRender(true);
}

init();
