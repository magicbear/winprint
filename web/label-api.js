// WinPrint 标签编辑器 API 客户端（严格遵循 DESIGN.md §8；?mock=1 时按需加载 label-mock.js）

import { ApiError, IS_MOCK_MODE, login as baseLogin, requestJson, setUnauthorizedHandler } from "./api.js";

export { ApiError, IS_MOCK_MODE, setUnauthorizedHandler };

let mockPromise = null;
let onUnauthorized = null;

export function registerUnauthorizedHandler(fn) {
  onUnauthorized = fn;
  setUnauthorizedHandler(fn);
}

async function getMock() {
  if (!mockPromise) {
    mockPromise = import("./label-mock.js");
  }
  return mockPromise;
}

const LABEL_PRINTER_RE = /tm-?c?\d|lw-?\d|deli|dl-?\d|tsc|zebra|ql-?\d|pt-?\d|godex|bixolon|dymo|niimbot|gprinter|xprinter|label|标签|条码/i;

export function inferPrinterKind(printer) {
  if (printer && (printer.kind === "label" || printer.kind === "document")) {
    return printer.kind;
  }
  const probe = [printer?.name, printer?.driver, printer?.model].filter(Boolean).join(" ");
  return LABEL_PRINTER_RE.test(probe) ? "label" : "document";
}

export function sortLabelPrintersFirst(printers) {
  if (!Array.isArray(printers)) return [];
  return printers
    .map((p) => ({ ...p, kind: inferPrinterKind(p) }))
    .sort((a, b) => {
      if (a.kind !== b.kind) return a.kind === "label" ? -1 : 1;
      if (Boolean(a.default) !== Boolean(b.default)) return a.default ? -1 : 1;
      return (a.name || "").localeCompare(b.name || "", "zh-CN");
    });
}

async function parseErrorPayload(res) {
  const fallback = `请求失败（HTTP ${res.status}）`;
  try {
    const text = await res.text();
    if (!text) return { detail: fallback, data: null };
    try {
      const data = JSON.parse(text);
      let detail = fallback;
      if (typeof data?.detail === "string" && data.detail.trim()) {
        detail = data.detail.trim();
      } else if (Array.isArray(data?.detail) && data.detail.length) {
        detail = data.detail.map((d) => d.msg || JSON.stringify(d)).join("；");
      }
      return { detail, data };
    } catch {
      return { detail: text.slice(0, 200), data: null };
    }
  } catch {
    return { detail: fallback, data: null };
  }
}

function parseWarningsHeader(headerVal) {
  if (!headerVal) return [];
  const candidates = [headerVal];
  try {
    candidates.unshift(decodeURIComponent(headerVal));
  } catch {
    // ignore malformed percent encoding
  }
  for (const raw of candidates) {
    try {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed)) return parsed.map((x) => String(x));
    } catch {
      // try next
    }
  }
  return [];
}

export async function login(password) {
  if (IS_MOCK_MODE) {
    const m = await getMock();
    return m.login(password);
  }
  return baseLogin(password);
}

export async function fetchPrinters() {
  if (IS_MOCK_MODE) {
    const m = await getMock();
    return sortLabelPrintersFirst(await m.getPrinters());
  }
  const list = await requestJson("/api/printers", { method: "GET" });
  return sortLabelPrintersFirst(list || []);
}

function parseLabelSizesResponse(data) {
  const arr = Array.isArray(data)
    ? data
    : Array.isArray(data?.sizes)
      ? data.sizes
      : Array.isArray(data?.papers)
        ? data.papers
        : [];
  let customRange = null;
  const sizes = [];
  for (const item of arr) {
    if (!item || typeof item !== "object") continue;
    if (item.custom === true) {
      const minW = Number(item.min_width_mm);
      const minH = Number(item.min_height_mm);
      const maxW = Number(item.max_width_mm);
      const maxH = Number(item.max_height_mm);
      if (Number.isFinite(minW) && Number.isFinite(minH) && Number.isFinite(maxW) && Number.isFinite(maxH)) {
        customRange = {
          name: item.name || "自定义尺寸",
          min_width_mm: minW,
          min_height_mm: minH,
          max_width_mm: maxW,
          max_height_mm: maxH,
        };
      }
      continue;
    }
    sizes.push(item);
  }
  return { sizes, customRange };
}

export async function fetchLabelSizes(printerName) {
  if (!printerName) return { sizes: [], customRange: null };
  if (IS_MOCK_MODE) {
    const m = await getMock();
    return parseLabelSizesResponse(await m.getLabelSizes(printerName));
  }
  const data = await requestJson(`/api/printers/${encodeURIComponent(printerName)}/label-sizes`, {
    method: "GET",
  });
  return parseLabelSizesResponse(data);
}

export async function fetchPrinterCapabilities(printerName) {
  if (!printerName) return null;
  if (IS_MOCK_MODE) {
    const m = await getMock();
    return typeof m.getCapabilities === "function" ? m.getCapabilities(printerName) : { max_copies: 10 };
  }
  try {
    return await requestJson(`/api/printers/${encodeURIComponent(printerName)}/capabilities`, {
      method: "GET",
    });
  } catch (err) {
    if (err instanceof ApiError && err.status === 401) throw err;
    return null;
  }
}

export async function fetchDriverPresets(printerName) {
  if (!printerName) return { supported: false, presets: [] };
  if (IS_MOCK_MODE) {
    const m = await getMock();
    return m.getDriverPresets(printerName);
  }
  try {
    const data = await requestJson(`/api/driver-presets?printer=${encodeURIComponent(printerName)}`, {
      method: "GET",
    });
    return {
      supported: Boolean(data?.supported),
      presets: Array.isArray(data?.presets) ? data.presets : [],
    };
  } catch (err) {
    if (err instanceof ApiError && (err.status === 403 || err.status === 404)) {
      return { supported: false, presets: [] };
    }
    throw err;
  }
}

export async function renderLabelPreview(
  { label = null, template_id = null, variables = {}, scale = 8, printer = null, settings = null },
  signal
) {
  if (IS_MOCK_MODE) {
    const m = await getMock();
    return m.renderLabel({ label, template_id, variables, scale, printer, settings }, signal);
  }
  const body = { variables, scale };
  if (template_id) {
    body.template_id = template_id;
  } else {
    body.label = label;
  }
  if (printer) {
    body.printer = printer;
    if (settings && typeof settings === "object") {
      body.settings = settings;
    }
  }
  let res;
  try {
    res = await fetch("/api/labels/render", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal,
    });
  } catch (err) {
    if (err?.name === "AbortError") throw err;
    throw new ApiError("无法连接到打印服务器，请检查局域网连接", 0);
  }
  if (!res.ok) {
    const { detail, data } = await parseErrorPayload(res);
    if (res.status === 401 && typeof onUnauthorized === "function") onUnauthorized();
    const err = new ApiError(detail, res.status, detail);
    err.data = data;
    throw err;
  }
  const blob = await res.blob();
  const warnings = parseWarningsHeader(res.headers.get("X-Label-Warnings"));
  return { blob, warnings };
}

export async function listTemplates() {
  if (IS_MOCK_MODE) {
    const m = await getMock();
    return m.listTemplates();
  }
  const data = await requestJson("/api/labels/templates", { method: "GET" });
  return Array.isArray(data) ? data : [];
}

export async function getTemplate(id) {
  if (IS_MOCK_MODE) {
    const m = await getMock();
    const data = await m.getTemplate(id);
    if (data && typeof data === "object" && data.label && typeof data.label === "object") {
      return {
        id: data.id || id,
        label: data.label,
        builtin: Boolean(data.builtin),
        category: data.category || "",
        description: data.description || "",
        recommended_printers: Array.isArray(data.recommended_printers) ? data.recommended_printers : [],
        sample_variables: data.sample_variables && typeof data.sample_variables === "object" ? data.sample_variables : null,
      };
    }
    return { id, label: data };
  }
  const data = await requestJson(`/api/labels/templates/${encodeURIComponent(id)}`, { method: "GET" });
  if (data && typeof data === "object" && data.label && typeof data.label === "object") {
    return {
      id: data.id || id,
      label: data.label,
      builtin: Boolean(data.builtin),
      category: data.category || "",
      description: data.description || "",
      recommended_printers: Array.isArray(data.recommended_printers) ? data.recommended_printers : [],
      sample_variables: data.sample_variables && typeof data.sample_variables === "object" ? data.sample_variables : null,
    };
  }
  return { id, label: data };
}

export async function createTemplate(label) {
  if (IS_MOCK_MODE) {
    const m = await getMock();
    return m.createTemplate(label);
  }
  return requestJson("/api/labels/templates", {
    method: "POST",
    body: JSON.stringify(label),
  });
}

export async function updateTemplate(id, label) {
  if (IS_MOCK_MODE) {
    const m = await getMock();
    return m.updateTemplate(id, label);
  }
  return requestJson(`/api/labels/templates/${encodeURIComponent(id)}`, {
    method: "PUT",
    body: JSON.stringify(label),
  });
}

export async function deleteTemplate(id) {
  if (IS_MOCK_MODE) {
    const m = await getMock();
    return m.deleteTemplate(id);
  }
  return requestJson(`/api/labels/templates/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export async function uploadImageFile(file) {
  if (IS_MOCK_MODE) {
    const m = await getMock();
    return m.uploadImageFile(file);
  }
  const formData = new FormData();
  formData.append("file", file);
  return requestJson("/api/files", {
    method: "POST",
    body: formData,
  });
}

export async function printLabel(payload, { idempotencyKey = null } = {}) {
  if (IS_MOCK_MODE) {
    const m = await getMock();
    return m.printLabel(payload, { idempotencyKey });
  }
  const headers = { "Content-Type": "application/json" };
  if (idempotencyKey) {
    headers["Idempotency-Key"] = idempotencyKey;
  }
  let res;
  try {
    res = await fetch("/api/labels/print", {
      method: "POST",
      credentials: "same-origin",
      headers,
      body: JSON.stringify(payload),
    });
  } catch {
    throw new ApiError("无法连接到打印服务器，请检查局域网连接", 0);
  }
  if (!res.ok) {
    const { detail, data } = await parseErrorPayload(res);
    if (res.status === 401 && typeof onUnauthorized === "function") onUnauthorized();
    const err = new ApiError(detail, res.status, detail);
    err.data = data;
    throw err;
  }
  return res.json();
}

export async function fetchJobs() {
  if (IS_MOCK_MODE) {
    const m = await getMock();
    return m.getJobs();
  }
  try {
    const data = await requestJson("/api/jobs", { method: "GET" });
    return Array.isArray(data) ? data : [];
  } catch {
    return [];
  }
}
