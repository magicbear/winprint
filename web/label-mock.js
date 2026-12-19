// 标签编辑器离线开发 Mock 后端（仅在 ?mock=1 时按需加载）

import { ApiError } from "./api.js";

const MOCK_TEMPLATES_KEY = "winprint_mock_label_templates_v1";
const uploadedImages = new Map(); // file_id -> dataUrl
const mockBatches = new Map(); // idempotencyKey -> { fingerprint, status, result, errorData }
const mockJobs = []; // recent mock jobs for GET /api/jobs lookup

const MOCK_PRINTERS = [
  {
    name: "大标签打印机",
    driver: "Deli DL-750W",
    model: "DL-750W",
    default: false,
    status: "ready",
    location: "仓库",
    comment: "热敏大标签机（100×100mm）",
    jobs: 0,
    kind: "label",
  },
  {
    name: "彩色标签打印机",
    driver: "EPSON TM-C3520 Ver2",
    model: "TM-C3520",
    default: false,
    status: "ready",
    location: "办公桌",
    comment: "彩色标签打印机（30mm 连续纸）",
    jobs: 0,
    kind: "label",
  },
  {
    name: "色带标签打印机",
    driver: "EPSON LW-1000P(Network)",
    model: "LW-1000P",
    default: false,
    status: "offline",
    location: "收发室",
    comment: "色带标签机（6/12/18/24mm）",
    jobs: 0,
    kind: "label",
  },
  {
    name: "小标签打印机",
    driver: "Deli DL-720C",
    model: "DL-720C",
    default: false,
    status: "ready",
    location: "前台",
    comment: "热敏标签机（50×40mm）",
    jobs: 0,
    kind: "label",
  },
  {
    name: "文档打印机",
    driver: "EPSON L15160 Series",
    model: "L15160",
    default: true,
    status: "ready",
    location: "办公室",
    comment: "A3 彩色喷墨多功能机",
    jobs: 0,
    kind: "document",
  },
  {
    name: "照片打印机",
    driver: "EPSON SC-P700 Series",
    model: "SC-P700",
    default: false,
    status: "ready",
    location: "办公室",
    comment: "A3+ 专业照片打印机",
    jobs: 0,
    kind: "document",
  },
  {
    name: "文档打印机 (IPP)",
    driver: "EPSON L15160 Series",
    model: "L15160",
    default: false,
    status: "ready",
    location: "办公室（仅 PDF 原生 IPP）",
    comment: "原生 IPP 队列（仅支持 PDF，不支持标签点阵）",
    jobs: 0,
    kind: "document",
  },
];

const MOCK_SIZES = {
  "大标签打印机": [
    { id: 601, name: "100×100 mm 热敏方标", width_mm: 100, height_mm: 100 },
    { id: 602, name: "100×150 mm 面单", width_mm: 100, height_mm: 150 },
    { id: 0, name: "自定义尺寸", custom: true, min_width_mm: 40, min_height_mm: 30, max_width_mm: 108, max_height_mm: 300 },
  ],
  "彩色标签打印机": [
    { id: 301, name: "30×40 mm 彩色条", width_mm: 30, height_mm: 40 },
    { id: 302, name: "30×50 mm 彩色条", width_mm: 30, height_mm: 50 },
    { id: 303, name: "30×60 mm 彩色条", width_mm: 30, height_mm: 60 },
    { id: 304, name: "60×30 mm 横向彩色条", width_mm: 60, height_mm: 30 },
    { id: 0, name: "自定义尺寸", custom: true, min_width_mm: 25, min_height_mm: 25, max_width_mm: 120, max_height_mm: 120 },
  ],
  "色带标签打印机": [
    { id: 401, name: "30×6 mm 细线色带", width_mm: 30, height_mm: 6 },
    { id: 402, name: "40×12 mm 12mm 色带", width_mm: 40, height_mm: 12 },
    { id: 403, name: "60×18 mm 18mm 色带", width_mm: 60, height_mm: 18 },
    { id: 404, name: "60×24 mm 24mm 色带", width_mm: 60, height_mm: 24 },
    { id: 0, name: "自定义尺寸", custom: true, min_width_mm: 10, min_height_mm: 6, max_width_mm: 200, max_height_mm: 24 },
  ],
  "小标签打印机": [
    { id: 501, name: "50×40 mm 热敏标签", width_mm: 50, height_mm: 40 },
    { id: 0, name: "自定义尺寸", custom: true, min_width_mm: 20, min_height_mm: 15, max_width_mm: 108, max_height_mm: 220 },
  ],
};

const MOCK_MODEL_RE = /\b(?:DL[- ]?\d+[A-Z]*|TM[- ]?[CL]\d+[A-Z]*|LW[- ]?\d+[A-Z]*|L\d{4,}[A-Z]*|SC[- ]?P\d+[A-Z]*)\b/i;

function mockPrinterModel(text) {
  const s = String(text || "").trim();
  const m = MOCK_MODEL_RE.exec(s);
  return m ? m[0].toUpperCase().replace(/\s+/g, "-") : s;
}

function mockRecommendedQueueNames(models) {
  const keywords = (models || []).map((m) => mockPrinterModel(m).toLowerCase()).filter(Boolean);
  if (keywords.length === 0) return [];
  return MOCK_PRINTERS.filter((p) =>
    keywords.some((kw) =>
      [p.driver, p.model, p.name].some((field) => String(field || "").toLowerCase().includes(kw))
    )
  ).map((p) => p.name);
}

const BUILTIN_TEMPLATES = [
  {
    id: "builtin:food-label-100x100",
    builtin: true,
    category: "食品",
    description: "通用食品信息大标签：品名、配料、生产与保质日期、贮存条件（耗材：DL-750W 100×100 热敏标签）",
    recommended_printers: ["Deli DL-750W"],
    sample_variables: {
      name: "手工蔓越莓曲奇",
      ingredients: "低筋面粉、发酵黄油、蔓越莓干、糖粉、鸡蛋",
      prod_date: "2026-12-19",
      best_before: "2027-01-02",
      storage: "阴凉干燥处密封保存",
    },
    label: {
      version: 1,
      name: "食品标签 100×100",
      width_mm: 100,
      height_mm: 100,
      dpi: 203,
      background: "#ffffff",
      elements: [
        { id: "frame", type: "rect", x_mm: 4, y_mm: 4, w_mm: 92, h_mm: 92, stroke_mm: 0.4, stroke: "#000000", fill: null, radius_mm: 2, rotate: 0 },
        { id: "title", type: "text", x_mm: 8, y_mm: 8, w_mm: 84, h_mm: 16, text: "{{name}}", font_size_pt: 22, bold: true, italic: false, align: "center", valign: "middle", color: "#000000", font: "sans", wrap: true, shrink_to_fit: true, rotate: 0 },
        { id: "rule", type: "line", x_mm: 8, y_mm: 26, x2_mm: 92, y2_mm: 26, stroke_mm: 0.35, stroke: "#000000" },
        { id: "ing", type: "text", x_mm: 8, y_mm: 30, w_mm: 84, h_mm: 26, text: "配料：{{ingredients}}", font_size_pt: 12, bold: false, italic: false, align: "left", valign: "top", color: "#000000", font: "sans", wrap: true, shrink_to_fit: true, rotate: 0 },
        { id: "dates", type: "text", x_mm: 8, y_mm: 60, w_mm: 84, h_mm: 16, text: "制作日期：{{prod_date}}\n建议食用前：{{best_before}}", font_size_pt: 12, bold: true, italic: false, align: "left", valign: "middle", color: "#000000", font: "sans", wrap: true, shrink_to_fit: true, rotate: 0 },
        { id: "store", type: "text", x_mm: 8, y_mm: 79, w_mm: 84, h_mm: 12, text: "贮存：{{storage}}", font_size_pt: 11, bold: false, italic: false, align: "left", valign: "middle", color: "#222222", font: "sans", wrap: true, shrink_to_fit: true, rotate: 0 },
      ],
    },
  },
  {
    id: "builtin:spice-jar-color-30x40",
    builtin: true,
    category: "厨房",
    description: "调料罐彩色标签：分类色条、调料名大字、开封日期，贴在调料罐或分装瓶身（耗材：TM-C3520 30mm 宽连续纸，宽 30 × 长 40 mm）",
    recommended_printers: ["EPSON TM-C3520 Ver2"],
    sample_variables: {
      category: "香辛料",
      name: "十三香",
      opened: "2026-11-20",
    },
    label: {
      version: 1,
      name: "调料罐彩色标签 30×40",
      width_mm: 30,
      height_mm: 40,
      dpi: 360,
      background: "#ffffff",
      elements: [
        { id: "band", type: "rect", x_mm: 2, y_mm: 2, w_mm: 26, h_mm: 7, stroke_mm: 0, stroke: "#c62828", fill: "#c62828", radius_mm: 1.5, rotate: 0 },
        { id: "category", type: "text", x_mm: 2, y_mm: 2, w_mm: 26, h_mm: 7, text: "{{category}}", font_size_pt: 11, bold: true, italic: false, font: "sans", align: "center", valign: "middle", color: "#ffffff", wrap: false, shrink_to_fit: true, rotate: 0 },
        { id: "name", type: "text", x_mm: 2, y_mm: 11, w_mm: 26, h_mm: 16, text: "{{name}}", font_size_pt: 22, bold: true, italic: false, font: "sans", align: "center", valign: "middle", color: "#000000", wrap: true, shrink_to_fit: true, rotate: 0 },
        { id: "opened", type: "text", x_mm: 2, y_mm: 30, w_mm: 26, h_mm: 7, text: "开封：{{opened}}", font_size_pt: 8.5, bold: false, italic: false, font: "sans", align: "center", valign: "middle", color: "#424242", wrap: false, shrink_to_fit: true, rotate: 0 },
      ],
    },
  },
  {
    id: "builtin:fridge-food-50x40",
    builtin: true,
    category: "冰箱",
    description: "冰箱食品标签：菜名/食材、放入日期、建议食用前与备注，适合保鲜盒（耗材：DL-720C 50×40 标签纸）",
    recommended_printers: ["Deli DL-720C"],
    sample_variables: {
      name: "红烧排骨",
      put_in: "2026-12-19",
      eat_by: "2026-12-22",
      note: "微波加热 2 分钟",
    },
    label: {
      version: 1,
      name: "冰箱食品 50×40",
      width_mm: 50,
      height_mm: 40,
      dpi: 203,
      background: "#ffffff",
      elements: [
        { id: "frame", type: "rect", x_mm: 2, y_mm: 2, w_mm: 46, h_mm: 36, stroke_mm: 0.25, stroke: "#000000", fill: null, radius_mm: 1, rotate: 0 },
        { id: "name", type: "text", x_mm: 4, y_mm: 3.5, w_mm: 42, h_mm: 7, text: "{{name}}", font_size_pt: 12, bold: true, italic: false, align: "center", valign: "middle", color: "#000000", font: "sans", wrap: false, shrink_to_fit: true, rotate: 0 },
        { id: "line", type: "line", x_mm: 4, y_mm: 11.5, x2_mm: 46, y2_mm: 11.5, stroke_mm: 0.25, stroke: "#000000" },
        { id: "put_in", type: "text", x_mm: 4, y_mm: 13.5, w_mm: 42, h_mm: 6, text: "放入日期：{{put_in}}", font_size_pt: 8.5, bold: false, italic: false, align: "left", valign: "middle", color: "#000000", font: "sans", wrap: false, shrink_to_fit: true, rotate: 0 },
        { id: "eat_by", type: "text", x_mm: 4, y_mm: 20.5, w_mm: 42, h_mm: 6, text: "建议食用前：{{eat_by}}", font_size_pt: 8.5, bold: true, italic: false, align: "left", valign: "middle", color: "#000000", font: "sans", wrap: false, shrink_to_fit: true, rotate: 0 },
        { id: "note", type: "text", x_mm: 4, y_mm: 28, w_mm: 42, h_mm: 8, text: "备注：{{note}}", font_size_pt: 8, bold: false, italic: false, align: "left", valign: "top", color: "#333333", font: "sans", wrap: true, shrink_to_fit: true, rotate: 0 },
      ],
    },
  },
  {
    id: "builtin:medicine-color-30x60",
    builtin: true,
    category: "药品",
    description: "家用药品彩色标签：药名、主治、用法用量、开封日期，底部红底醒目提示有效期（耗材：TM-C3520 30mm 宽连续纸，宽 30 × 长 60 mm）",
    recommended_printers: ["EPSON TM-C3520 Ver2"],
    sample_variables: {
      name: "布洛芬缓释胶囊",
      effect: "解热镇痛",
      dose: "每次一粒，饭后服，日2次",
      opened: "2026-10-05",
      expiry: "2027-09",
    },
    label: {
      version: 1,
      name: "药品彩色标签 30×60",
      width_mm: 30,
      height_mm: 60,
      dpi: 360,
      background: "#ffffff",
      elements: [
        { id: "name", type: "text", x_mm: 2, y_mm: 2, w_mm: 26, h_mm: 9, text: "{{name}}", font_size_pt: 13, bold: true, italic: false, align: "center", valign: "middle", color: "#000000", font: "sans", wrap: true, shrink_to_fit: true, rotate: 0 },
        { id: "rule", type: "line", x_mm: 2.2, y_mm: 12, x2_mm: 27.8, y2_mm: 12, stroke_mm: 0.25, stroke: "#9e9e9e" },
        { id: "effect", type: "text", x_mm: 2, y_mm: 13, w_mm: 26, h_mm: 6, text: "主治：{{effect}}", font_size_pt: 8.5, bold: false, italic: false, align: "left", valign: "middle", color: "#000000", font: "sans", wrap: true, shrink_to_fit: true, rotate: 0 },
        { id: "dose", type: "text", x_mm: 2, y_mm: 19.5, w_mm: 26, h_mm: 9.5, text: "用法：{{dose}}", font_size_pt: 8.5, bold: false, italic: false, align: "left", valign: "middle", color: "#000000", font: "sans", wrap: true, shrink_to_fit: true, rotate: 0 },
        { id: "opened", type: "text", x_mm: 2, y_mm: 29.5, w_mm: 26, h_mm: 5.5, text: "开封：{{opened}}", font_size_pt: 8.5, bold: false, italic: false, align: "left", valign: "middle", color: "#424242", font: "sans", wrap: false, shrink_to_fit: true, rotate: 0 },
        { id: "expiry_block", type: "rect", x_mm: 2, y_mm: 36.5, w_mm: 26, h_mm: 19.5, stroke_mm: 0, stroke: "#ffebee", fill: "#ffebee", radius_mm: 2, rotate: 0 },
        { id: "expiry", type: "text", x_mm: 2, y_mm: 36.5, w_mm: 26, h_mm: 19.5, text: "有效期至\n{{expiry}}", font_size_pt: 14, bold: true, italic: false, align: "center", valign: "middle", color: "#c62828", font: "sans", wrap: true, shrink_to_fit: true, rotate: 0 },
      ],
    },
  },
  {
    id: "builtin:cable-flag-lw-12x60",
    builtin: true,
    category: "线材",
    description: "线缆旗形标签：左右两端各印一份相同文字，中间折线绕线对折粘贴后双面皆正向可读（耗材：LW-1000P 12mm 色带）",
    recommended_printers: ["EPSON LW-1000P(Network)"],
    sample_variables: {
      cable_id: "HDMI-1",
    },
    label: {
      version: 1,
      name: "线缆旗形标签 12×60",
      width_mm: 60,
      height_mm: 12,
      dpi: 180,
      background: "#ffffff",
      elements: [
        { id: "end_a", type: "text", x_mm: 2, y_mm: 1, w_mm: 23.5, h_mm: 10, text: "{{cable_id}}", font_size_pt: 16, bold: true, italic: false, align: "center", valign: "middle", color: "#000000", font: "sans", wrap: false, shrink_to_fit: true, rotate: 0 },
        { id: "fold_mark", type: "line", x_mm: 30, y_mm: 1.5, x2_mm: 30, y2_mm: 10.5, stroke_mm: 0.25, stroke: "#000000" },
        { id: "end_b", type: "text", x_mm: 34.5, y_mm: 1, w_mm: 23.5, h_mm: 10, text: "{{cable_id}}", font_size_pt: 16, bold: true, italic: false, align: "center", valign: "middle", color: "#000000", font: "sans", wrap: false, shrink_to_fit: true, rotate: 0 },
      ],
    },
  },
  {
    id: "builtin:storage-color-60x30",
    builtin: true,
    category: "收纳",
    description: "收纳箱横向彩色标签：顶部色条分类 + 物品大字（耗材：TM-C3520 30mm 宽连续纸，横向 60×30 mm）",
    recommended_printers: ["EPSON TM-C3520 Ver2"],
    sample_variables: {
      zone: "电视柜下层",
      items: "遥控器 / 电池 / 数据线",
    },
    label: {
      version: 1,
      name: "收纳横向彩色标签 60×30",
      width_mm: 60,
      height_mm: 30,
      dpi: 360,
      background: "#ffffff",
      elements: [
        { id: "band", type: "rect", x_mm: 2, y_mm: 2, w_mm: 56, h_mm: 7, stroke_mm: 0, stroke: "#1565c0", fill: "#1565c0", radius_mm: 1.5, rotate: 0 },
        { id: "zone", type: "text", x_mm: 3, y_mm: 2, w_mm: 54, h_mm: 7, text: "{{zone}}", font_size_pt: 11, bold: true, italic: false, align: "center", valign: "middle", color: "#ffffff", font: "sans", wrap: false, shrink_to_fit: true, rotate: 0 },
        { id: "items", type: "text", x_mm: 3, y_mm: 11, w_mm: 54, h_mm: 16, text: "{{items}}", font_size_pt: 14, bold: true, italic: false, align: "center", valign: "middle", color: "#000000", font: "sans", wrap: true, shrink_to_fit: true, rotate: 0 },
      ],
    },
  },
  {
    id: "builtin:name-sticker-lw-12x40",
    builtin: true,
    category: "儿童",
    description: "儿童物品姓名贴：姓名大字 + 班级标识，防水耐磨（耗材：LW-1000P 12mm 色带，40×12 mm）",
    recommended_printers: ["EPSON LW-1000P(Network)"],
    sample_variables: {
      child: "乐乐 · 大二班",
    },
    label: {
      version: 1,
      name: "姓名贴色带 12×40",
      width_mm: 40,
      height_mm: 12,
      dpi: 180,
      background: "#ffffff",
      elements: [
        { id: "child", type: "text", x_mm: 2, y_mm: 1, w_mm: 36, h_mm: 10, text: "{{child}}", font_size_pt: 15, bold: true, italic: false, align: "center", valign: "middle", color: "#000000", font: "sans", wrap: false, shrink_to_fit: true, rotate: 0 },
      ],
    },
  },
];

const SEED_USER_TEMPLATES = [
  {
    id: "11112222333344445555666677778888",
    updated_at: "2026-12-18T10:00:00Z",
    label: {
      version: 1,
      name: "我的货架模板",
      width_mm: 50,
      height_mm: 30,
      dpi: 300,
      background: "#ffffff",
      elements: [
        {
          id: "e1",
          type: "rect",
          x_mm: 2,
          y_mm: 2,
          w_mm: 46,
          h_mm: 26,
          stroke_mm: 0.35,
          stroke: "#111827",
          fill: null,
          radius_mm: 1.5,
          rotate: 0,
        },
        {
          id: "e2",
          type: "text",
          x_mm: 3.5,
          y_mm: 3,
          w_mm: 30,
          h_mm: 7,
          text: "{{name}}",
          font_size_pt: 11,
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
          y_mm: 3,
          w_mm: 12.5,
          h_mm: 7,
          text: "¥{{price}}",
          font_size_pt: 11,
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
          x_mm: 3,
          y_mm: 11,
          x2_mm: 47,
          y2_mm: 11,
          stroke_mm: 0.3,
          stroke: "#64748b",
        },
        {
          id: "e5",
          type: "barcode",
          x_mm: 4,
          y_mm: 12.5,
          w_mm: 30,
          h_mm: 14,
          symbology: "code128",
          data: "{{sku}}",
          show_text: true,
          rotate: 0,
        },
        {
          id: "e6",
          type: "qrcode",
          x_mm: 35.5,
          y_mm: 13.5,
          w_mm: 11,
          h_mm: 11,
          data: "https://shop.local/item/{{sku}}",
          ecc: "M",
          rotate: 0,
        },
      ],
    },
  },
];

function loadStore() {
  try {
    const raw = window.localStorage.getItem(MOCK_TEMPLATES_KEY);
    if (raw) {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed)) return parsed;
    }
  } catch {
    // ignore
  }
  return structuredClone(SEED_USER_TEMPLATES);
}

function saveStore(items) {
  try {
    window.localStorage.setItem(MOCK_TEMPLATES_KEY, JSON.stringify(items));
  } catch {
    // ignore
  }
}

function delay(ms, signal) {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException("Aborted", "AbortError"));
      return;
    }
    const timer = setTimeout(resolve, ms);
    signal?.addEventListener(
      "abort",
      () => {
        clearTimeout(timer);
        reject(new DOMException("Aborted", "AbortError"));
      },
      { once: true }
    );
  });
}

function substituteVars(str, vars, warnings) {
  if (typeof str !== "string") return "";
  return str.replace(/\{\{\s*([^{}]+?)\s*\}\}/g, (match, name) => {
    if (vars && Object.prototype.hasOwnProperty.call(vars, name) && vars[name] !== "" && vars[name] != null) {
      return String(vars[name]);
    }
    const msg = `未提供变量：${name}`;
    if (!warnings.includes(msg)) warnings.push(msg);
    return match;
  });
}

function hashSeed(text) {
  let h = 2166136261;
  for (let i = 0; i < text.length; i += 1) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return h >>> 0;
}

function drawRoundedRectPath(ctx, x, y, w, h, r) {
  const rad = Math.max(0, Math.min(r, w / 2, h / 2));
  ctx.beginPath();
  ctx.moveTo(x + rad, y);
  ctx.arcTo(x + w, y, x + w, y + h, rad);
  ctx.arcTo(x + w, y + h, x, y + h, rad);
  ctx.arcTo(x, y + h, x, y, rad);
  ctx.arcTo(x, y, x + w, y, rad);
  ctx.closePath();
}

function drawMockBarcode(ctx, x, y, w, h, data, showText) {
  const textH = showText ? Math.max(10, Math.min(18, h * 0.28)) : 0;
  const barH = Math.max(4, h - textH - (showText ? 2 : 0));
  const quiet = Math.max(4, w * 0.04);
  const innerW = Math.max(8, w - quiet * 2);

  let seed = hashSeed(data || "BARCODE");
  const modules = [];
  // Start pattern
  modules.push(1, 1, 0, 1, 0, 0);
  const count = Math.max(24, Math.min(68, Math.floor(innerW / 2.2)));
  for (let i = 0; i < count; i += 1) {
    seed = (seed * 1664525 + 1013904223) >>> 0;
    modules.push((seed >>> 28) % 2 === 0 ? 1 : 0);
  }
  modules.push(1, 1, 0, 1, 1);

  const modW = innerW / modules.length;
  ctx.fillStyle = "#000000";
  for (let i = 0; i < modules.length; i += 1) {
    if (modules[i]) {
      ctx.fillRect(x + quiet + i * modW, y, Math.ceil(modW), barH);
    }
  }

  if (showText) {
    ctx.fillStyle = "#111827";
    ctx.font = `600 ${Math.round(textH * 0.82)}px ui-monospace, Menlo, Consolas, monospace`;
    ctx.textAlign = "center";
    ctx.textBaseline = "bottom";
    ctx.fillText(data || "12345678", x + w / 2, y + h, w - 4);
  }
}

function drawMockQr(ctx, x, y, w, h, data) {
  const size = Math.min(w, h);
  const ox = x + (w - size) / 2;
  const oy = y + (h - size) / 2;
  const n = 21;
  const cell = size / n;

  const isFinder = (r, c) =>
    (r < 7 && c < 7) || (r < 7 && c >= n - 7) || (r >= n - 7 && c < 7);

  ctx.fillStyle = "#ffffff";
  ctx.fillRect(ox, oy, size, size);

  const drawFinder = (fr, fc) => {
    ctx.fillStyle = "#000000";
    ctx.fillRect(ox + fc * cell, oy + fr * cell, 7 * cell, 7 * cell);
    ctx.fillStyle = "#ffffff";
    ctx.fillRect(ox + (fc + 1) * cell, oy + (fr + 1) * cell, 5 * cell, 5 * cell);
    ctx.fillStyle = "#000000";
    ctx.fillRect(ox + (fc + 2) * cell, oy + (fr + 2) * cell, 3 * cell, 3 * cell);
  };
  drawFinder(0, 0);
  drawFinder(0, n - 7);
  drawFinder(n - 7, 0);

  let seed = hashSeed(data || "QR");
  ctx.fillStyle = "#000000";
  for (let r = 0; r < n; r += 1) {
    for (let c = 0; c < n; c += 1) {
      if (isFinder(r, c)) continue;
      if ((r === 7 && c < 8) || (c === 7 && r < 8) || (r === 7 && c >= n - 8) || (c === n - 8 && r < 8) || (r === n - 8 && c < 8) || (c === 7 && r >= n - 8)) {
        continue;
      }
      seed = (seed * 1664525 + 1013904223) >>> 0;
      if (((seed >>> 24) & 1) === 1) {
        ctx.fillRect(ox + c * cell, oy + r * cell, Math.ceil(cell), Math.ceil(cell));
      }
    }
  }
}

function loadImage(src) {
  return new Promise((resolve) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = () => resolve(null);
    img.src = src;
  });
}

function wrapTextLines(ctx, text, maxWidth) {
  const paragraphs = String(text || "").split(/\r?\n/);
  const lines = [];
  for (const para of paragraphs) {
    if (!para) {
      lines.push("");
      continue;
    }
    let current = "";
    for (const ch of para) {
      const next = current + ch;
      if (current && ctx.measureText(next).width > maxWidth) {
        lines.push(current);
        current = ch;
      } else {
        current = next;
      }
    }
    if (current) lines.push(current);
  }
  return lines.length ? lines : [""];
}

function drawMockText(ctx, el, text, pxPerMm) {
  const w = el.w_mm * pxPerMm;
  const h = el.h_mm * pxPerMm;
  const familyMap = {
    sans: '-apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif',
    serif: '"Songti SC", "SimSun", Georgia, serif',
    mono: 'ui-monospace, Menlo, Consolas, monospace',
  };
  const family = familyMap[el.font] || familyMap.sans;
  const style = el.italic ? "italic " : "";
  const weight = el.bold ? "700 " : "400 ";

  let fontPx = Math.max(6, ((el.font_size_pt || 12) * pxPerMm * 25.4) / 72);
  let lines = [text];

  const measure = (sizePx) => {
    ctx.font = `${style}${weight}${sizePx}px ${family}`;
    return el.wrap ? wrapTextLines(ctx, text, Math.max(4, w)) : String(text || "").split(/\r?\n/);
  };

  lines = measure(fontPx);
  if (el.shrink_to_fit) {
    while (fontPx > 6) {
      const lineH = fontPx * 1.22;
      const totalH = lines.length * lineH;
      const maxLineW = Math.max(...lines.map((l) => ctx.measureText(l).width), 0);
      if (totalH <= h + 0.5 && maxLineW <= w + 0.5) break;
      fontPx = Math.max(6, fontPx - 1);
      lines = measure(fontPx);
      if (fontPx <= 6) break;
    }
  }

  const lineH = fontPx * 1.22;
  const totalH = lines.length * lineH;
  let startY = 0;
  if (el.valign === "middle") startY = (h - totalH) / 2;
  else if (el.valign === "bottom") startY = h - totalH;

  let drawX = 0;
  ctx.textAlign = "left";
  if (el.align === "center") {
    drawX = w / 2;
    ctx.textAlign = "center";
  } else if (el.align === "right") {
    drawX = w;
    ctx.textAlign = "right";
  }

  ctx.save();
  ctx.beginPath();
  ctx.rect(0, 0, w, h);
  ctx.clip();
  ctx.fillStyle = el.color || "#000000";
  ctx.textBaseline = "top";
  for (let i = 0; i < lines.length; i += 1) {
    ctx.fillText(lines[i], drawX, startY + i * lineH);
  }
  ctx.restore();
}

export async function login(password) {
  await delay(100);
  if (!password) throw new ApiError("请输入口令", 401);
  return { ok: true };
}

export async function getPrinters() {
  await delay(80);
  return structuredClone(MOCK_PRINTERS);
}

export async function getLabelSizes(printerName) {
  await delay(60);
  return structuredClone(
    MOCK_SIZES[printerName] || [
      { id: 301, name: "50×30 mm 标准标签", width_mm: 50, height_mm: 30 },
      { id: 302, name: "60×40 mm 通用标签", width_mm: 60, height_mm: 40 },
      { id: 303, name: "100×60 mm 大号标签", width_mm: 100, height_mm: 60 },
      { id: 0, name: "自定义尺寸", custom: true, min_width_mm: 15, min_height_mm: 10, max_width_mm: 120, max_height_mm: 300 },
    ]
  );
}

export async function getCapabilities() {
  await delay(40);
  return { max_copies: 10 };
}

export async function getDriverPresets(printerName) {
  await delay(60);
  const p = MOCK_PRINTERS.find((item) => item.name === printerName);
  const probe = [printerName, p?.driver, p?.model].filter(Boolean).join(" ");
  if (/TM-C3520|DL-720C|DL-750W|LW-1000P/i.test(probe)) {
    return {
      supported: true,
      presets: [
        { id: "mock_preset_dark", name: "高对比深色打印", valid: true, is_default: false },
        { id: "mock_preset_photo", name: "哑光合成纸", valid: true, is_default: false },
      ],
    };
  }
  return { supported: false, presets: [] };
}

export async function listTemplates() {
  await delay(60);
  const userItems = loadStore().map((item) => ({
    id: item.id,
    name: item.label.name,
    width_mm: item.label.width_mm,
    height_mm: item.label.height_mm,
    updated_at: item.updated_at,
    builtin: false,
    recommended_printer_names: [],
  }));
  const builtinItems = BUILTIN_TEMPLATES.map((item) => ({
    id: item.id,
    name: item.label.name,
    width_mm: item.label.width_mm,
    height_mm: item.label.height_mm,
    updated_at: null,
    builtin: true,
    category: item.category,
    description: item.description,
    recommended_printers: [...item.recommended_printers],
    recommended_printer_names: mockRecommendedQueueNames(item.recommended_printers),
    sample_variables: { ...item.sample_variables },
  }));
  return [...userItems, ...builtinItems];
}

function randomHex32() {
  const bytes = new Uint8Array(16);
  if (globalThis.crypto?.getRandomValues) {
    globalThis.crypto.getRandomValues(bytes);
  } else {
    for (let i = 0; i < 16; i += 1) bytes[i] = Math.floor(Math.random() * 256);
  }
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

export async function getTemplate(id) {
  await delay(50);
  const builtin = BUILTIN_TEMPLATES.find((item) => item.id === id);
  if (builtin) return structuredClone(builtin.label);
  const found = loadStore().find((item) => item.id === id);
  if (!found) throw new ApiError("模板不存在", 404);
  return structuredClone(found.label);
}

export async function createTemplate(label) {
  await delay(80);
  const items = loadStore();
  const id = randomHex32();
  items.unshift({
    id,
    updated_at: new Date().toISOString(),
    label: structuredClone(label),
  });
  saveStore(items);
  return { id };
}

export async function updateTemplate(id, label) {
  await delay(80);
  if (BUILTIN_TEMPLATES.some((item) => item.id === id)) {
    throw new ApiError("内置模板为只读，无法覆盖修改", 403);
  }
  const items = loadStore();
  const idx = items.findIndex((item) => item.id === id);
  if (idx < 0) throw new ApiError("模板不存在", 404);
  items[idx] = {
    id,
    updated_at: new Date().toISOString(),
    label: structuredClone(label),
  };
  saveStore(items);
  return { ok: true };
}

export async function deleteTemplate(id) {
  await delay(60);
  if (BUILTIN_TEMPLATES.some((item) => item.id === id)) {
    throw new ApiError("内置模板不可删除", 403);
  }
  const items = loadStore().filter((item) => item.id !== id);
  saveStore(items);
  return { ok: true };
}

export async function uploadImageFile(file) {
  await delay(100);
  const dataUrl = await new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ""));
    reader.onerror = () => reject(new ApiError("读取图片失败", 400));
    reader.readAsDataURL(file);
  });
  const fileId = `f_mock_${Math.random().toString(16).slice(2, 14)}`;
  uploadedImages.set(fileId, dataUrl);
  return { file_id: fileId, name: file.name, kind: "image", pages: 1, page_sizes_mm: [[50, 50]] };
}

function drawMockHeart(ctx, cx, cy, r) {
  ctx.beginPath();
  ctx.moveTo(cx, cy + r * 0.72);
  ctx.bezierCurveTo(cx - r * 1.1, cy + r * 0.1, cx - r * 0.95, cy - r * 0.8, cx, cy - r * 0.25);
  ctx.bezierCurveTo(cx + r * 0.95, cy - r * 0.8, cx + r * 1.1, cy + r * 0.1, cx, cy + r * 0.72);
  ctx.closePath();
  ctx.fill();
}

function drawMockStar(ctx, cx, cy, r) {
  const inner = r * 0.44;
  ctx.beginPath();
  for (let i = 0; i < 10; i += 1) {
    const ang = -Math.PI / 2 + (i * Math.PI) / 5;
    const rad = i % 2 === 0 ? r : inner;
    const px = cx + Math.cos(ang) * rad;
    const py = cy + Math.sin(ang) * rad;
    if (i === 0) ctx.moveTo(px, py);
    else ctx.lineTo(px, py);
  }
  ctx.closePath();
  ctx.fill();
}

function drawMockFlower(ctx, cx, cy, r) {
  const petalR = r * 0.36;
  const ringR = r * 0.54;
  for (let i = 0; i < 5; i += 1) {
    const ang = -Math.PI / 2 + (i * Math.PI * 2) / 5;
    ctx.beginPath();
    ctx.arc(cx + Math.cos(ang) * ringR, cy + Math.sin(ang) * ringR, petalR, 0, Math.PI * 2);
    ctx.stroke();
  }
  ctx.beginPath();
  ctx.arc(cx, cy, r * 0.22, 0, Math.PI * 2);
  ctx.fill();
}

function distributeBorderPoints(x0, y0, x1, y1, step) {
  const pts = [];
  const bw = Math.max(1, x1 - x0);
  const bh = Math.max(1, y1 - y0);
  const nx = Math.max(2, Math.round(bw / step));
  const ny = Math.max(2, Math.round(bh / step));
  for (let i = 0; i <= nx; i += 1) pts.push([x0 + (bw * i) / nx, y0]);
  for (let i = 1; i <= ny; i += 1) pts.push([x1, y0 + (bh * i) / ny]);
  for (let i = 1; i <= nx; i += 1) pts.push([x1 - (bw * i) / nx, y1]);
  for (let i = 1; i < ny; i += 1) pts.push([x0, y1 - (bh * i) / ny]);
  return pts;
}

function drawMockFrame(ctx, el, w, h, pxPerMm) {
  const pattern = el.pattern || "scallop";
  const color = el.color || "#000000";
  const strokeW = Math.max(1, (Number(el.stroke_mm) || 0.4) * pxPerMm);
  const unitPx = Math.max(4, Math.min(Math.min(w, h) * 0.35, (Number(el.size_mm) || 3) * pxPerMm));
  const radiusPx = Math.max(0, Math.min(Math.min(w, h) * 0.4, (Number(el.radius_mm) || 0) * pxPerMm));

  ctx.save();
  ctx.beginPath();
  ctx.rect(0, 0, w, h);
  ctx.clip();

  ctx.strokeStyle = color;
  ctx.fillStyle = color;
  ctx.lineWidth = strokeW;
  ctx.lineCap = "round";
  ctx.lineJoin = "round";

  const pad = strokeW / 2;

  if (pattern === "hazard" || pattern === "chevron") {
    const bandPx = Math.max(2, Math.min(w / 2, h / 2, (Number(el.size_mm) || 3) * pxPerMm));
    const hollow = (Number(el.size_mm) || 3) * 2 < Math.min(Number(el.w_mm) || 10, Number(el.h_mm) || 10);
    ctx.save();
    ctx.beginPath();
    ctx.rect(0, 0, w, h);
    if (hollow && w - bandPx * 2 > 2 && h - bandPx * 2 > 2) {
      ctx.rect(bandPx, bandPx, w - bandPx * 2, h - bandPx * 2);
      ctx.clip("evenodd");
    } else {
      ctx.clip();
    }
    if (el.color2) {
      ctx.fillStyle = el.color2;
      ctx.fillRect(0, 0, w, h);
    }
    if (pattern === "hazard") {
      ctx.fillStyle = color;
      const u = Math.max(3, (Number(el.size_mm) || 3) * pxPerMm);
      const start = Math.floor(-h / (2 * u)) * 2 * u;
      for (let x = start; x < w + h; x += u * 2) {
        ctx.beginPath();
        ctx.moveTo(x, 0);
        ctx.lineTo(x + u, 0);
        ctx.lineTo(x + u + h, h);
        ctx.lineTo(x + h, h);
        ctx.closePath();
        ctx.fill();
      }
    } else {
      ctx.strokeStyle = color;
      ctx.lineWidth = strokeW;
      const step = Math.max(4, (Number(el.size_mm) || 3) * pxPerMm);
      const drawEdge = (vertical, opposite) => {
        const len = vertical ? h : w;
        const span = Math.max(1, len - bandPx);
        const count = Math.max(1, Math.round(span / step));
        ctx.beginPath();
        for (let i = 0; i <= count * 2; i += 1) {
          const along = bandPx / 2 + (span * i) / (count * 2);
          let depth = bandPx * (i === 0 || i === count * 2 ? 0.5 : i % 2 === 0 ? 0.2 : 0.8);
          if (opposite) depth = (vertical ? w : h) - depth;
          const px = vertical ? depth : along;
          const py = vertical ? along : depth;
          if (i === 0) ctx.moveTo(px, py);
          else ctx.lineTo(px, py);
        }
        ctx.stroke();
      };
      drawEdge(false, false);
      drawEdge(false, true);
      drawEdge(true, false);
      drawEdge(true, true);
    }
    ctx.restore();
    ctx.restore();
    return;
  }

  if (pattern === "double-round") {
    const gap = Math.max(strokeW * 2.2, unitPx * 0.55);
    drawRoundedRectPath(ctx, pad, pad, Math.max(2, w - pad * 2), Math.max(2, h - pad * 2), radiusPx);
    ctx.stroke();
    if (w - (pad + gap) * 2 > 4 && h - (pad + gap) * 2 > 4) {
      drawRoundedRectPath(
        ctx,
        pad + gap,
        pad + gap,
        w - (pad + gap) * 2,
        h - (pad + gap) * 2,
        Math.max(0, radiusPx - gap * 0.6)
      );
      ctx.stroke();
    }
  } else if (pattern === "stitch") {
    const inset = pad + unitPx * 0.25;
    ctx.setLineDash([Math.max(3, unitPx * 0.65), Math.max(2.5, unitPx * 0.45)]);
    drawRoundedRectPath(ctx, inset, inset, Math.max(2, w - inset * 2), Math.max(2, h - inset * 2), radiusPx);
    ctx.stroke();
    ctx.setLineDash([]);
  } else if (pattern === "ticket") {
    const notch = Math.max(unitPx * 0.9, Math.min(Math.min(w, h) * 0.28, radiusPx || unitPx * 1.1));
    const x0 = pad;
    const y0 = pad;
    const x1 = w - pad;
    const y1 = h - pad;
    ctx.beginPath();
    ctx.moveTo(x0 + notch, y0);
    ctx.lineTo(x1 - notch, y0);
    ctx.arc(x1, y0, notch, Math.PI, Math.PI / 2, true);
    ctx.lineTo(x1, y1 - notch);
    ctx.arc(x1, y1, notch, -Math.PI / 2, Math.PI, true);
    ctx.lineTo(x0 + notch, y1);
    ctx.arc(x0, y1, notch, 0, -Math.PI / 2, true);
    ctx.lineTo(x0, y0 + notch);
    ctx.arc(x0, y0, notch, Math.PI / 2, 0, true);
    ctx.closePath();
    ctx.stroke();
    const inner = Math.max(strokeW * 2.5, notch * 0.55);
    if (w - inner * 2 > 8 && h - inner * 2 > 8) {
      ctx.save();
      ctx.lineWidth = Math.max(1, strokeW * 0.7);
      ctx.setLineDash([Math.max(2, unitPx * 0.45), Math.max(2, unitPx * 0.35)]);
      ctx.strokeRect(inner, inner, w - inner * 2, h - inner * 2);
      ctx.restore();
    }
  } else if (pattern === "scallop") {
    const r = Math.max(3, unitPx * 0.5);
    const x0 = pad + r;
    const y0 = pad + r;
    const x1 = w - pad - r;
    const y1 = h - pad - r;
    const bw = Math.max(2, x1 - x0);
    const bh = Math.max(2, y1 - y0);
    const nx = Math.max(2, Math.round(bw / (r * 2)));
    const ny = Math.max(2, Math.round(bh / (r * 2)));
    const rx = bw / (nx * 2);
    const ry = bh / (ny * 2);
    for (let i = 0; i < nx; i += 1) {
      ctx.beginPath();
      ctx.arc(x0 + (i * 2 + 1) * rx, y0, rx, Math.PI, 0, false);
      ctx.stroke();
      ctx.beginPath();
      ctx.arc(x0 + (i * 2 + 1) * rx, y1, rx, 0, Math.PI, false);
      ctx.stroke();
    }
    for (let i = 0; i < ny; i += 1) {
      ctx.beginPath();
      ctx.arc(x0, y0 + (i * 2 + 1) * ry, ry, Math.PI / 2, -Math.PI / 2, false);
      ctx.stroke();
      ctx.beginPath();
      ctx.arc(x1, y0 + (i * 2 + 1) * ry, ry, -Math.PI / 2, Math.PI / 2, false);
      ctx.stroke();
    }
  } else if (pattern === "wave") {
    const amp = Math.max(1.5, unitPx * 0.32);
    const x0 = pad + amp;
    const y0 = pad + amp;
    const x1 = w - pad - amp;
    const y1 = h - pad - amp;
    const drawWaveEdge = (ax, ay, bx, by) => {
      const len = Math.hypot(bx - ax, by - ay);
      const cycles = Math.max(2, Math.round(len / Math.max(4, unitPx)));
      const steps = cycles * 12;
      const ux = (bx - ax) / len;
      const uy = (by - ay) / len;
      const nx = -uy;
      const ny = ux;
      ctx.beginPath();
      for (let i = 0; i <= steps; i += 1) {
        const t = i / steps;
        const off = Math.sin(t * cycles * Math.PI * 2) * amp;
        const px = ax + (bx - ax) * t + nx * off;
        const py = ay + (by - ay) * t + ny * off;
        if (i === 0) ctx.moveTo(px, py);
        else ctx.lineTo(px, py);
      }
      ctx.stroke();
    };
    drawWaveEdge(x0, y0, x1, y0);
    drawWaveEdge(x1, y0, x1, y1);
    drawWaveEdge(x1, y1, x0, y1);
    drawWaveEdge(x0, y1, x0, y0);
  } else {
    // dots / hearts / stars / flowers：四边均匀排布、四角对齐
    const r = Math.max(2, unitPx * 0.42);
    const x0 = pad + r;
    const y0 = pad + r;
    const x1 = w - pad - r;
    const y1 = h - pad - r;
    const step = Math.max(r * 2.5, unitPx * 1.15);
    const pts = distributeBorderPoints(x0, y0, x1, y1, step);
    for (const [px, py] of pts) {
      if (pattern === "dots") {
        ctx.beginPath();
        ctx.arc(px, py, Math.max(1.5, r * 0.65), 0, Math.PI * 2);
        ctx.fill();
      } else if (pattern === "hearts") {
        drawMockHeart(ctx, px, py, r * 0.95);
      } else if (pattern === "stars") {
        drawMockStar(ctx, px, py, r);
      } else if (pattern === "flowers") {
        drawMockFlower(ctx, px, py, r);
      }
    }
  }

  ctx.restore();
}

function drawMockIcon(ctx, el, w, h) {
  const name = el.name || "warning";
  const color = el.color || "#000000";
  const fill = el.fill || null;
  const s = Math.max(8, Math.min(w, h));
  const ox = (w - s) / 2;
  const oy = (h - s) / 2;
  const cx = ox + s / 2;
  const cy = oy + s / 2;
  const lw = Math.max(1.4, s * 0.06);

  ctx.save();
  ctx.lineWidth = lw;
  ctx.lineCap = "round";
  ctx.lineJoin = "round";
  ctx.strokeStyle = color;
  ctx.fillStyle = color;

  if (name === "warning" || name === "electric" || name === "hot") {
    ctx.beginPath();
    ctx.moveTo(cx, oy + s * 0.08);
    ctx.lineTo(ox + s * 0.92, oy + s * 0.88);
    ctx.lineTo(ox + s * 0.08, oy + s * 0.88);
    ctx.closePath();
    if (fill) {
      ctx.fillStyle = fill;
      ctx.fill();
    }
    ctx.strokeStyle = color;
    ctx.stroke();
    ctx.fillStyle = color;
    ctx.font = `700 ${Math.max(8, Math.round(s * 0.42))}px sans-serif`;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(name === "warning" ? "!" : name === "electric" ? "⚡" : "♨", cx, oy + s * 0.62);
  } else if (name === "prohibit" || name === "no-touch") {
    const r = s * 0.42;
    ctx.beginPath();
    ctx.arc(cx, cy, r, 0, Math.PI * 2);
    if (fill) {
      ctx.fillStyle = fill;
      ctx.fill();
    }
    ctx.strokeStyle = color;
    ctx.lineWidth = Math.max(2, s * 0.09);
    ctx.stroke();
    const d = r * 0.7;
    ctx.beginPath();
    ctx.moveTo(cx - d, cy - d);
    ctx.lineTo(cx + d, cy + d);
    ctx.stroke();
  } else if (name === "exclamation" || name === "info") {
    const r = s * 0.42;
    ctx.beginPath();
    ctx.arc(cx, cy, r, 0, Math.PI * 2);
    if (fill) {
      ctx.fillStyle = fill;
      ctx.fill();
    }
    ctx.stroke();
    ctx.fillStyle = color;
    ctx.font = `700 ${Math.max(8, Math.round(s * 0.5))}px sans-serif`;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(name === "info" ? "i" : "!", cx, cy + s * 0.03);
  } else if (name.startsWith("ghs") || name.startsWith("dg-")) {
    ctx.beginPath();
    ctx.moveTo(cx, oy + s * 0.06);
    ctx.lineTo(ox + s * 0.94, cy);
    ctx.lineTo(cx, oy + s * 0.94);
    ctx.lineTo(ox + s * 0.06, cy);
    ctx.closePath();
    ctx.fillStyle = fill || "#ffffff";
    ctx.fill();
    ctx.strokeStyle = color;
    ctx.lineWidth = Math.max(2, s * 0.08);
    ctx.stroke();
    ctx.fillStyle = "#000000";
    ctx.font = `700 ${Math.max(7, Math.round(s * 0.2))}px sans-serif`;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(name.toUpperCase(), cx, cy);
  } else {
    const pad = s * 0.14;
    if (fill) {
      ctx.fillStyle = fill;
      ctx.fillRect(ox + pad, oy + pad, s - pad * 2, s - pad * 2);
    }
    ctx.strokeStyle = color;
    ctx.strokeRect(ox + pad, oy + pad, s - pad * 2, s - pad * 2);
    ctx.fillStyle = color;
    ctx.font = `600 ${Math.max(7, Math.round(s * 0.19))}px sans-serif`;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(name.slice(0, 6), cx, cy);
  }
  ctx.restore();
}

function checkMockPrintableWarnings(label, printer) {
  if (!printer || !label) return [];
  const p = MOCK_PRINTERS.find((item) => item.name === printer);
  const probe = [printer, p?.driver, p?.model].filter(Boolean).join(" ");
  const margin = /L15160|SC-P700/i.test(probe) ? 4.2 : 0.5;
  const lw = Number(label.width_mm) || 50;
  const lh = Number(label.height_mm) || 30;
  const warnings = [];
  for (const el of label.elements || []) {
    let x1;
    let y1;
    let x2;
    let y2;
    if (el.type === "line") {
      const pad = (Number(el.stroke_mm) || 0.3) / 2;
      x1 = Math.min(el.x_mm, el.x2_mm) - pad;
      x2 = Math.max(el.x_mm, el.x2_mm) + pad;
      y1 = Math.min(el.y_mm, el.y2_mm) - pad;
      y2 = Math.max(el.y_mm, el.y2_mm) + pad;
    } else {
      const rotated = el.rotate === 90 || el.rotate === 270;
      const w = rotated ? el.h_mm : el.w_mm;
      const h = rotated ? el.w_mm : el.h_mm;
      x1 = el.x_mm + (el.w_mm - w) / 2;
      y1 = el.y_mm + (el.h_mm - h) / 2;
      x2 = x1 + w;
      y2 = y1 + h;
    }
    if (x1 < margin || y1 < margin || x2 > lw - margin || y2 > lh - margin) {
      warnings.push(`元素“${el.id}”超出打印机可打印区域，将被裁切`);
    }
  }
  return warnings;
}

export async function renderLabel({ label = null, template_id = null, variables = {}, scale = 8, printer = null }, signal) {
  await delay(60, signal);
  let targetLabel = label;
  if (!targetLabel && template_id) {
    targetLabel = await getTemplate(template_id);
  }
  if (!targetLabel) {
    throw new ApiError("必须提供 label 或 template_id", 422);
  }
  const warnings = checkMockPrintableWarnings(targetLabel, printer);
  const pxPerMm = Math.max(4, Math.min(16, Number(scale) || 8));
  const widthPx = Math.max(40, Math.round((Number(targetLabel.width_mm) || 50) * pxPerMm));
  const heightPx = Math.max(40, Math.round((Number(targetLabel.height_mm) || 30) * pxPerMm));

  const canvas = document.createElement("canvas");
  canvas.width = widthPx;
  canvas.height = heightPx;
  const ctx = canvas.getContext("2d");

  ctx.fillStyle = targetLabel.background || "#ffffff";
  ctx.fillRect(0, 0, widthPx, heightPx);

  for (const el of targetLabel.elements || []) {
    if (el.type === "line") {
      ctx.save();
      ctx.strokeStyle = el.stroke || "#000000";
      ctx.lineWidth = Math.max(1, (el.stroke_mm ?? 0.3) * pxPerMm);
      ctx.lineCap = "round";
      ctx.beginPath();
      ctx.moveTo((el.x_mm || 0) * pxPerMm, (el.y_mm || 0) * pxPerMm);
      ctx.lineTo((el.x2_mm || 0) * pxPerMm, (el.y2_mm || 0) * pxPerMm);
      ctx.stroke();
      ctx.restore();
      continue;
    }

    const x = (el.x_mm || 0) * pxPerMm;
    const y = (el.y_mm || 0) * pxPerMm;
    const w = Math.max(1, (el.w_mm || 10) * pxPerMm);
    const h = Math.max(1, (el.h_mm || 10) * pxPerMm);
    const rot = ((Number(el.rotate) || 0) * Math.PI) / 180;

    ctx.save();
    ctx.translate(x + w / 2, y + h / 2);
    if (rot) ctx.rotate(rot);
    ctx.translate(-w / 2, -h / 2);

    if (el.type === "rect") {
      const radius = (el.radius_mm || 0) * pxPerMm;
      drawRoundedRectPath(ctx, 0, 0, w, h, radius);
      if (el.fill) {
        ctx.fillStyle = el.fill;
        ctx.fill();
      }
      if ((el.stroke_mm ?? 0.3) > 0 && el.stroke) {
        ctx.strokeStyle = el.stroke;
        ctx.lineWidth = Math.max(1, (el.stroke_mm ?? 0.3) * pxPerMm);
        ctx.stroke();
      }
    } else if (el.type === "frame") {
      drawMockFrame(ctx, el, w, h, pxPerMm);
    } else if (el.type === "icon") {
      drawMockIcon(ctx, el, w, h);
    } else if (el.type === "text") {
      const rendered = substituteVars(el.text || "", variables, warnings);
      drawMockText(ctx, el, rendered, pxPerMm);
    } else if (el.type === "barcode") {
      const rendered = substituteVars(el.data || "", variables, warnings);
      drawMockBarcode(ctx, 0, 0, w, h, rendered, el.show_text !== false);
    } else if (el.type === "qrcode") {
      const rendered = substituteVars(el.data || "", variables, warnings);
      drawMockQr(ctx, 0, 0, w, h, rendered);
    } else if (el.type === "image") {
      const src = el.src?.startsWith("data:") ? el.src : uploadedImages.get(el.src) || "";
      const img = src ? await loadImage(src) : null;
      if (img) {
        ctx.save();
        ctx.beginPath();
        ctx.rect(0, 0, w, h);
        ctx.clip();
        if (el.fit === "stretch") {
          ctx.drawImage(img, 0, 0, w, h);
        } else {
          const scaleRatio =
            el.fit === "cover"
              ? Math.max(w / img.naturalWidth, h / img.naturalHeight)
              : Math.min(w / img.naturalWidth, h / img.naturalHeight);
          const dw = img.naturalWidth * scaleRatio;
          const dh = img.naturalHeight * scaleRatio;
          ctx.drawImage(img, (w - dw) / 2, (h - dh) / 2, dw, dh);
        }
        ctx.restore();
      } else {
        ctx.fillStyle = "#f1f5f9";
        ctx.fillRect(0, 0, w, h);
        ctx.strokeStyle = "#94a3b8";
        ctx.setLineDash([4, 3]);
        ctx.strokeRect(1, 1, w - 2, h - 2);
        ctx.setLineDash([]);
        ctx.fillStyle = "#64748b";
        ctx.font = `600 ${Math.max(9, Math.min(14, h * 0.22))}px sans-serif`;
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText("图片", w / 2, h / 2);
      }
    }
    ctx.restore();
  }

  const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/png"));
  return { blob, warnings };
}

export async function getJobs() {
  return structuredClone(mockJobs);
}

export async function printLabel(payload, { idempotencyKey = null } = {}) {
  await delay(180);
  const fingerprint = JSON.stringify(payload);
  if (idempotencyKey && mockBatches.has(idempotencyKey)) {
    const existing = mockBatches.get(idempotencyKey);
    if (existing.fingerprint !== fingerprint) {
      throw new ApiError("Idempotency-Key 已用于其他打印请求", 400, "Idempotency-Key 已用于其他打印请求");
    }
    if (existing.status === "done") {
      return structuredClone(existing.result);
    }
    const detail = "该批次已提交或中断，请核对已提交及不确定的作业，不能自动重试";
    const err = new ApiError(detail, 409, detail);
    err.data = structuredClone(existing.errorData);
    throw err;
  }

  const records = Array.isArray(payload.records) && payload.records.length > 0
    ? payload.records
    : [payload.variables || {}];
  const count = records.length;
  const copies = Math.max(1, Number(payload.copies) || 1);
  const batchId = `b_${randomHex32()}`;
  const plannedIds = Array.from({ length: count }, () => `j_${randomHex32()}`);

  // 模拟原生 IPP 仅支持 PDF（不支持 PWG Raster）时拒绝标签打印
  if (/\(IPP\)/i.test(payload.printer || "")) {
    const failReason = "上游 IPP 不支持 PWG Raster，无法保证标签按设备点阵输出";
    const items = plannedIds.map((id, i) => ({ job_id: id, state: i === 0 ? "uncertain" : "pending" }));
    mockJobs.unshift({
      job_id: plannedIds[0],
      file_name: payload.label?.name || "标签",
      printer: payload.printer,
      pages: 1,
      status: "error",
      error: failReason,
    });
    const errorData = {
      detail: "批量打印中断，请核对已提交和当前作业，勿直接重试整批",
      batch_id: batchId,
      job_ids: [],
      failed_index: 0,
      attempted_job_id: plannedIds[0],
      items,
    };
    if (idempotencyKey) {
      mockBatches.set(idempotencyKey, { fingerprint, status: "failed", errorData });
    }
    const err = new ApiError(errorData.detail, 502, errorData.detail);
    err.data = errorData;
    throw err;
  }

  const warnings = checkMockPrintableWarnings(payload.label, payload.printer);
  const label = payload.label;
  if (label) {
    for (const rec of records) {
      for (const el of label.elements || []) {
        if (el.type === "text") substituteVars(el.text, rec, warnings);
        if (el.type === "barcode") substituteVars(el.data, rec, warnings);
        if (el.type === "qrcode") substituteVars(el.data, rec, warnings);
      }
    }
  }

  // 模拟批量部分失败（某条记录包含 sku="FAIL" 时在第 i 条中断）
  const failIdx = records.findIndex((r) => String(r?.sku || "").toUpperCase() === "FAIL");
  if (failIdx >= 0) {
    const submittedIds = plannedIds.slice(0, failIdx);
    const items = plannedIds.map((id, i) => ({
      job_id: id,
      state: i < failIdx ? "submitted" : i === failIdx ? "uncertain" : "pending",
    }));
    for (let i = 0; i < count; i += 1) {
      mockJobs.unshift({
        job_id: plannedIds[i],
        file_name: payload.label?.name || "标签",
        printer: payload.printer,
        pages: 1,
        status: i < failIdx ? "done" : "error",
        error: i === failIdx ? "打印机通信超时（模拟部分失败）" : i > failIdx ? "批次前序作业失败，未提交" : null,
      });
    }
    const errorData = {
      detail: "批量打印中断，请核对已提交和当前作业，勿直接重试整批",
      batch_id: batchId,
      job_ids: submittedIds,
      failed_index: failIdx,
      attempted_job_id: plannedIds[failIdx],
      items,
    };
    if (idempotencyKey) {
      mockBatches.set(idempotencyKey, { fingerprint, status: "failed", errorData });
    }
    const err = new ApiError(errorData.detail, 502, errorData.detail);
    err.data = errorData;
    throw err;
  }

  const adjustments = [];
  if (payload.settings?.preset_id === "mock_preset_photo" && payload.settings?.color === "mono") {
    adjustments.push({
      feature: "psk:PageOutputColor",
      display_name: "色彩模式",
      requested: "psk:Monochrome",
      requested_display: "黑白",
      actual: "psk:Color",
      actual_display: "彩色",
      reason: "哑光合成纸预设约束自动切换为彩色",
    });
  }

  for (const jid of plannedIds) {
    mockJobs.unshift({
      job_id: jid,
      file_name: payload.label?.name || "标签",
      printer: payload.printer,
      pages: 1,
      status: "done",
      error: null,
    });
  }

  const result = {
    batch_id: batchId,
    job_ids: plannedIds,
    records: count,
    sheets: count * copies,
    warnings,
    adjustments,
  };
  if (idempotencyKey) {
    mockBatches.set(idempotencyKey, { fingerprint, status: "done", result });
  }
  return result;
}
