// 纯工具函数：页码范围校验、张数计算、纸张几何、localStorage 设置持久化

const STORAGE_KEY = "winprint_web_printer_settings_v1";

export const PRINTER_STATUS_MAP = {
  ready: { label: "就绪", cls: "status-ready" },
  busy: { label: "忙碌", cls: "status-busy" },
  paused: { label: "已暂停", cls: "status-paused" },
  offline: { label: "离线", cls: "status-offline" },
  error: { label: "故障", cls: "status-error" },
  unknown: { label: "未知", cls: "status-unknown" },
};

export const JOB_STATUS_MAP = {
  spooling: { label: "缓冲中", cls: "status-spooling", active: true },
  printing: { label: "打印中", cls: "status-printing", active: true },
  done: { label: "已完成", cls: "status-done", active: false },
  error: { label: "失败", cls: "status-error", active: false },
  cancelled: { label: "已取消", cls: "status-cancelled", active: false },
};

export const ALLOWED_EXTENSIONS = new Set([
  "pdf",
  "jpg",
  "jpeg",
  "png",
  "webp",
  "heic",
  "heif",
  "tif",
  "tiff",
  "bmp",
  "gif",
]);

export function getPrinterStatusInfo(status) {
  return PRINTER_STATUS_MAP[status] || PRINTER_STATUS_MAP.unknown;
}

export function getJobStatusInfo(status) {
  return JOB_STATUS_MAP[status] || { label: status || "未知", cls: "status-unknown", active: false };
}

export function isActiveJobStatus(status) {
  return status === "spooling" || status === "printing";
}

export function isSupportedFile(file) {
  if (!file) return false;
  const name = (file.name || "").toLowerCase();
  const ext = name.includes(".") ? name.split(".").pop() : "";
  if (ext && ALLOWED_EXTENSIONS.has(ext)) return true;
  if (file.type === "application/pdf") return true;
  if (file.type && file.type.startsWith("image/")) return true;
  return false;
}

/**
 * 校验并解析页码范围（如 "1-3,5"）
 * @param {string} raw
 * @param {number} totalPages
 */
export function parsePageRanges(raw, totalPages) {
  const cleaned = String(raw ?? "")
    .replace(/[，、]/g, ",")
    .replace(/[－—–~～]/g, "-")
    .replace(/\s+/g, "");

  if (!cleaned) {
    const pages = totalPages > 0 ? Array.from({ length: totalPages }, (_, i) => i + 1) : [];
    return { valid: true, pages, count: pages.length, normalized: "", error: "" };
  }

  const parts = cleaned.split(",");
  const selected = new Set();

  for (const part of parts) {
    if (!part) {
      return { valid: false, pages: [], count: 0, normalized: cleaned, error: "页码格式有误（存在多余逗号）" };
    }
    const singleMatch = /^(\d+)$/.exec(part);
    if (singleMatch) {
      const p = Number.parseInt(singleMatch[1], 10);
      if (p < 1) {
        return { valid: false, pages: [], count: 0, normalized: cleaned, error: "页码必须从 1 开始" };
      }
      if (totalPages > 0 && p > totalPages) {
        return {
          valid: false,
          pages: [],
          count: 0,
          normalized: cleaned,
          error: `页码 ${p} 超出总页数（共 ${totalPages} 页）`,
        };
      }
      selected.add(p);
      continue;
    }

    const rangeMatch = /^(\d+)-(\d+)$/.exec(part);
    if (rangeMatch) {
      const start = Number.parseInt(rangeMatch[1], 10);
      const end = Number.parseInt(rangeMatch[2], 10);
      if (start < 1 || end < 1) {
        return { valid: false, pages: [], count: 0, normalized: cleaned, error: "页码必须从 1 开始" };
      }
      if (start > end) {
        return {
          valid: false,
          pages: [],
          count: 0,
          normalized: cleaned,
          error: `范围 ${start}-${end} 起始页不能大于结束页`,
        };
      }
      if (totalPages > 0 && end > totalPages) {
        return {
          valid: false,
          pages: [],
          count: 0,
          normalized: cleaned,
          error: `范围 ${start}-${end} 超出总页数（共 ${totalPages} 页）`,
        };
      }
      for (let p = start; p <= end; p += 1) {
        selected.add(p);
      }
      continue;
    }

    return {
      valid: false,
      pages: [],
      count: 0,
      normalized: cleaned,
      error: `无法识别页码片段 “${part}”，示例：1-3,5`,
    };
  }

  const pages = Array.from(selected).sort((a, b) => a - b);
  return { valid: true, pages, count: pages.length, normalized: cleaned, error: "" };
}

/**
 * 计算页数与纸张数（双面按 2 页/张向上取整）
 */
export function calculateSheets(pageCount, copies, duplex) {
  const pagesPerCopy = Math.max(0, Number(pageCount) || 0);
  const safeCopies = Math.max(1, Number.parseInt(copies, 10) || 1);
  const isDuplex = duplex === "long" || duplex === "short";
  const sheetsPerCopy = isDuplex ? Math.ceil(pagesPerCopy / 2) : pagesPerCopy;
  const totalSheets = sheetsPerCopy * safeCopies;
  return { pagesPerCopy, copies: safeCopies, isDuplex, sheetsPerCopy, totalSheets };
}

/**
 * 格式化页数与张数提示文案
 */
export function formatPageSheetSummary(pageCount, copies, duplex) {
  const { pagesPerCopy, copies: safeCopies, isDuplex, totalSheets } = calculateSheets(
    pageCount,
    copies,
    duplex
  );
  if (pagesPerCopy <= 0) return "0 页";
  const copyPart = safeCopies > 1 ? ` × ${safeCopies} 份` : "";
  const duplexPart = isDuplex ? "（双面）" : "";
  return `共 ${pagesPerCopy} 页${copyPart} · ${totalSheets} 张纸${duplexPart}`;
}

/**
 * 根据 sheet 几何和单页 landscape 标记计算实际展示尺寸及可打印区域百分比
 */
export function computePageGeometry(sheet, landscape) {
  const rawW = Number(sheet?.width_mm) || 210;
  const rawH = Number(sheet?.height_mm) || 297;
  const sheetIsLandscape = rawW > rawH;
  const needSwap = Boolean(landscape) !== sheetIsLandscape;

  const widthMm = needSwap ? rawH : rawW;
  const heightMm = needSwap ? rawW : rawH;

  const p = sheet?.printable || { x_mm: 0, y_mm: 0, width_mm: rawW, height_mm: rawH };
  const px = needSwap ? Number(p.y_mm) || 0 : Number(p.x_mm) || 0;
  const py = needSwap ? Number(p.x_mm) || 0 : Number(p.y_mm) || 0;
  const pw = needSwap ? Number(p.height_mm) || heightMm : Number(p.width_mm) || widthMm;
  const ph = needSwap ? Number(p.width_mm) || widthMm : Number(p.height_mm) || heightMm;

  const clampPct = (v) => Math.max(0, Math.min(100, v));

  return {
    widthMm,
    heightMm,
    aspectRatio: widthMm / heightMm,
    printablePct: {
      left: clampPct((px / widthMm) * 100),
      top: clampPct((py / heightMm) * 100),
      width: clampPct((pw / widthMm) * 100),
      height: clampPct((ph / heightMm) * 100),
    },
  };
}

/**
 * 读取全部按打印机保存的设置
 */
function readAllStoredSettings() {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch {
    return {};
  }
}

export function loadPrinterSettings(printerName) {
  if (!printerName) return null;
  const all = readAllStoredSettings();
  return all[printerName] || null;
}

export function savePrinterSettings(printerName, settings) {
  if (!printerName || !settings) return;
  try {
    const all = readAllStoredSettings();
    const { page_ranges: _ignored, ...persistable } = settings;
    all[printerName] = persistable;
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(all));
  } catch {
    // 隐私模式或配额满时静默忽略
  }
}

/**
 * 将已保存的设置与打印机 capabilities 对齐合并，生成合法的 §3.5 settings 对象
 */
export function reconcileSettings(saved, capabilities, currentPageRanges = "") {
  const caps = capabilities || {};
  const defaults = caps.defaults || {};
  const papers = Array.isArray(caps.papers) ? caps.papers : [];
  const bins = Array.isArray(caps.bins) ? caps.bins : [];
  const mediaTypes = Array.isArray(caps.media_types) ? caps.media_types : [];
  const resolutions = Array.isArray(caps.resolutions) ? caps.resolutions : [];
  const maxCopies = Math.max(1, Number.parseInt(caps.max_copies, 10) || 10);
  const src = saved && typeof saved === "object" ? saved : {};

  // paper_id
  let paperId = null;
  if (src.paper_id != null && papers.some((p) => p.id === src.paper_id)) {
    paperId = src.paper_id;
  } else if (defaults.paper_id != null && papers.some((p) => p.id === defaults.paper_id)) {
    paperId = defaults.paper_id;
  } else if (papers.length > 0) {
    const a4 = papers.find((p) => p.id === 9 || /^a4\b/i.test(p.name));
    paperId = (a4 || papers[0]).id;
  } else {
    paperId = defaults.paper_id ?? 9;
  }

  // orientation
  const validOrientations = ["auto", "portrait", "landscape"];
  const orientation = validOrientations.includes(src.orientation) ? src.orientation : "auto";

  // bin_id
  let binId = null;
  if (src.bin_id === null) {
    binId = null;
  } else if (src.bin_id != null && bins.some((b) => b.id === src.bin_id)) {
    binId = src.bin_id;
  } else if (defaults.bin_id != null && bins.some((b) => b.id === defaults.bin_id)) {
    binId = defaults.bin_id;
  }

  // media_type_id
  let mediaTypeId = null;
  if (src.media_type_id === null) {
    mediaTypeId = null;
  } else if (src.media_type_id != null && mediaTypes.some((m) => m.id === src.media_type_id)) {
    mediaTypeId = src.media_type_id;
  } else if (defaults.media_type_id != null && mediaTypes.some((m) => m.id === defaults.media_type_id)) {
    mediaTypeId = defaults.media_type_id;
  }

  // duplex
  const validDuplex = ["none", "long", "short"];
  let duplex = "none";
  if (caps.duplex) {
    if (validDuplex.includes(src.duplex)) {
      duplex = src.duplex;
    } else if (validDuplex.includes(defaults.duplex)) {
      duplex = defaults.duplex;
    }
  }

  // color
  let color = "mono";
  if (caps.color) {
    if (src.color === "color" || src.color === "mono") {
      color = src.color;
    } else if (defaults.color === "color" || defaults.color === "mono") {
      color = defaults.color;
    } else {
      color = "color";
    }
  }

  // copies
  const rawCopies = Number.parseInt(src.copies, 10);
  const copies = Number.isFinite(rawCopies) ? Math.max(1, Math.min(maxCopies, rawCopies)) : 1;

  // collate
  const collate = typeof src.collate === "boolean" ? src.collate : true;

  // fit
  const validFit = ["fit", "fill", "actual"];
  const fit = validFit.includes(src.fit) ? src.fit : "fit";

  // margin_mm
  const rawMargin = Number(src.margin_mm);
  const marginMm = Number.isFinite(rawMargin) ? Math.max(0, Math.min(100, rawMargin)) : 0;

  // align
  const align = src.align === "top-left" ? "top-left" : "center";

  // dpi
  const resValues = new Set(resolutions.map((r) => Number(r[0])).filter((v) => Number.isFinite(v) && v > 0));
  let dpi = null;
  if (src.dpi === null) {
    dpi = null;
  } else if (src.dpi != null && resValues.has(Number(src.dpi))) {
    dpi = Number(src.dpi);
  } else if (defaults.dpi != null && (resValues.size === 0 || resValues.has(Number(defaults.dpi)))) {
    dpi = Number(defaults.dpi);
  } else if (resolutions.length > 0) {
    dpi = Number(resolutions[0][0]) || null;
  }

  return {
    paper_id: paperId,
    orientation,
    bin_id: binId,
    media_type_id: mediaTypeId,
    duplex,
    color,
    copies,
    collate,
    page_ranges: currentPageRanges,
    fit,
    margin_mm: marginMm,
    align,
    dpi,
  };
}

export function debounce(fn, waitMs) {
  let timer = null;
  const debounced = (...args) => {
    if (timer !== null) clearTimeout(timer);
    timer = window.setTimeout(() => {
      timer = null;
      fn(...args);
    }, waitMs);
  };
  debounced.cancel = () => {
    if (timer !== null) {
      clearTimeout(timer);
      timer = null;
    }
  };
  return debounced;
}

export function formatTime(isoOrTimestamp) {
  if (!isoOrTimestamp) return "";
  const date = new Date(isoOrTimestamp);
  if (Number.isNaN(date.getTime())) return String(isoOrTimestamp);
  const hh = String(date.getHours()).padStart(2, "0");
  const mm = String(date.getMinutes()).padStart(2, "0");
  const ss = String(date.getSeconds()).padStart(2, "0");
  return `${hh}:${mm}:${ss}`;
}

export function formatFileSize(bytes) {
  if (!Number.isFinite(bytes) || bytes < 0) return "";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}
