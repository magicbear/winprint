// 开发调试用本地 Mock 后端（仅在 URL 带 ?mock=1 时由 api.js 按需加载）
// 如需测试 401 口令弹窗，可使用 ?mock=1&auth=1（口令：1234）

import { ApiError } from "./api.js";
import { parsePageRanges } from "./utils.js";

const params = new URLSearchParams(window.location.search);
let authenticated = params.get("auth") !== "1";

const MOCK_PRINTERS = [
  {
    name: "HP Color LaserJet M454",
    default: true,
    status: "ready",
    location: "书房 2F",
    comment: "彩色双面激光打印机",
    jobs: 0,
  },
  {
    name: "Brother HL-L2360",
    default: false,
    status: "ready",
    location: "客厅角落",
    comment: "黑白单面办公机",
    jobs: 1,
  },
  {
    name: "Epson L805 照片机",
    default: false,
    status: "paused",
    location: "桌面右侧",
    comment: "六色照片喷墨",
    jobs: 0,
  },
];

const MOCK_CAPABILITIES = {
  "HP Color LaserJet M454": {
    papers: [
      { id: 9, name: "A4", width_mm: 210.0, height_mm: 297.0 },
      { id: 11, name: "A5", width_mm: 148.0, height_mm: 210.0 },
      { id: 1, name: "Letter", width_mm: 215.9, height_mm: 279.4 },
      { id: 13, name: "B5 (JIS)", width_mm: 182.0, height_mm: 257.0 },
    ],
    bins: [
      { id: 7, name: "自动选择" },
      { id: 1, name: "纸盒 1（多功能）" },
      { id: 2, name: "纸盒 2（主纸盒）" },
    ],
    duplex: true,
    color: true,
    resolutions: [
      [600, 600],
      [300, 300],
    ],
    max_copies: 10,
    media_types: [
      { id: 1, name: "普通纸" },
      { id: 2, name: "厚纸" },
      { id: 3, name: "光面纸" },
    ],
    defaults: {
      paper_id: 9,
      bin_id: 7,
      orientation: "portrait",
      duplex: "none",
      color: "color",
      dpi: 600,
      media_type_id: 1,
    },
  },
  "Brother HL-L2360": {
    papers: [
      { id: 9, name: "A4", width_mm: 210.0, height_mm: 297.0 },
      { id: 11, name: "A5", width_mm: 148.0, height_mm: 210.0 },
      { id: 1, name: "Letter", width_mm: 215.9, height_mm: 279.4 },
    ],
    bins: [
      { id: 7, name: "自动选择" },
      { id: 4, name: "手动进纸槽" },
    ],
    duplex: false,
    color: false,
    resolutions: [
      [600, 600],
      [300, 300],
    ],
    max_copies: 10,
    media_types: [
      { id: 1, name: "普通纸" },
      { id: 4, name: "再生纸" },
    ],
    defaults: {
      paper_id: 9,
      bin_id: 7,
      orientation: "portrait",
      duplex: "none",
      color: "mono",
      dpi: 600,
      media_type_id: null,
    },
  },
  "Epson L805 照片机": {
    papers: [
      { id: 9, name: "A4", width_mm: 210.0, height_mm: 297.0 },
      { id: 119, name: "4×6 寸照片 (102×152mm)", width_mm: 101.6, height_mm: 152.4 },
      { id: 120, name: "5×7 寸照片 (127×178mm)", width_mm: 127.0, height_mm: 177.8 },
    ],
    bins: [{ id: 1, name: "后部进纸器" }],
    duplex: false,
    color: true,
    resolutions: [
      [600, 600],
      [360, 360],
    ],
    max_copies: 10,
    media_types: [
      { id: 1, name: "普通纸" },
      { id: 10, name: "高质量光泽照片纸" },
      { id: 11, name: "亚光照片纸" },
    ],
    defaults: {
      paper_id: 119,
      bin_id: 1,
      orientation: "portrait",
      duplex: "none",
      color: "color",
      dpi: 600,
      media_type_id: 10,
    },
  },
};

const uploadedFiles = new Map();
const mockJobs = [];
let fileSeq = 1;
let jobSeq = 100;
let previewSeq = 1;

function delay(ms, signal) {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException("Aborted", "AbortError"));
      return;
    }
    const timer = window.setTimeout(resolve, ms);
    if (signal) {
      signal.addEventListener(
        "abort",
        () => {
          clearTimeout(timer);
          reject(new DOMException("Aborted", "AbortError"));
        },
        { once: true }
      );
    }
  });
}

function requireAuth() {
  if (!authenticated) {
    throw new ApiError("请先输入访问口令登录", 401, "请先输入访问口令登录");
  }
}

export async function login(password) {
  await delay(180);
  if (password === "1234") {
    authenticated = true;
    return { ok: true };
  }
  throw new ApiError("访问口令不正确（Mock 口令为 1234）", 401, "访问口令不正确（Mock 口令为 1234）");
}

export async function getPrinters() {
  await delay(120);
  requireAuth();
  return MOCK_PRINTERS.map((p) => ({ ...p }));
}

const MOCK_ADVANCED = {
  "HP Color LaserJet M454": {
    source: "mock",
    features: [
      {
        name: "psk:PageOutputQuality",
        display_name: "打印质量",
        kind: "select",
        group: "画质与色彩",
        description: "",
        parent: null,
        default: "ns0000:Standard",
        options: [
          { name: "ns0000:Draft", display_name: "经济（省墨）", constrained: false },
          { name: "ns0000:Standard", display_name: "标准", constrained: false },
          { name: "ns0000:HighQuality", display_name: "高质量", constrained: false },
        ],
      },
      {
        name: "psk:PageBorderless",
        display_name: "无边距打印",
        kind: "boolean",
        group: "纸张与版面",
        description: "与双面打印冲突时会由驱动自动关闭",
        parent: null,
        default: "psk:None",
        on_value: "psk:Borderless",
        off_value: "psk:None",
        options: [
          { name: "psk:None", display_name: "关", constrained: false },
          { name: "psk:Borderless", display_name: "开", constrained: false },
        ],
      },
      {
        name: "ns0000:PageFixRedEye",
        display_name: "修正红眼",
        kind: "boolean",
        group: "画质与色彩",
        description: "",
        parent: null,
        default: "psk:Off",
        on_value: "psk:On",
        off_value: "psk:Off",
        options: [
          { name: "psk:Off", display_name: "关", constrained: false },
          { name: "psk:On", display_name: "开", constrained: false },
        ],
      },
    ],
    parameters: [
      {
        name: "psk:JobBindAllDocumentsGutter",
        display_name: "双面装订边宽度",
        kind: "integer",
        group: "纸张与版面",
        description: "",
        min: 0,
        max: 30000,
        step: 1000,
        unit: "microns",
        default: 0,
      },
    ],
  },
  "Brother HL-L2360": {
    source: "mock",
    features: [
      {
        name: "seagull.driver.common:JobMirrorEffect",
        display_name: "镜像打印",
        kind: "boolean",
        group: "标签选项",
        description: "",
        parent: null,
        default: "seagull.driver.common:OptNo",
        on_value: "seagull.driver.common:OptYes",
        off_value: "seagull.driver.common:OptNo",
        options: [
          { name: "seagull.driver.common:OptNo", display_name: "已禁用", constrained: false },
          { name: "seagull.driver.common:OptYes", display_name: "已启用", constrained: false },
        ],
      },
    ],
    parameters: [
      {
        name: "seagull.driver.printer.tsc:JobDarknessLevel",
        display_name: "暗度等级",
        kind: "integer",
        group: "标签选项",
        description: "",
        min: 0,
        max: 15,
        step: 1,
        unit: "level",
        default: 7,
      },
    ],
  },
  "Epson L805 照片机": {
    source: "mock",
    features: [
      {
        name: "psk:PageBorderless",
        display_name: "无边距打印",
        kind: "boolean",
        group: "照片选项",
        description: "",
        parent: null,
        default: "psk:None",
        on_value: "psk:Borderless",
        off_value: "psk:None",
        options: [
          { name: "psk:None", display_name: "关", constrained: false },
          { name: "psk:Borderless", display_name: "开", constrained: false },
        ],
      },
    ],
    parameters: [],
  },
};

export async function getCapabilities(printerName) {
  await delay(140);
  requireAuth();
  const caps = MOCK_CAPABILITIES[printerName];
  if (!caps) {
    throw new ApiError(`找不到打印机：${printerName}`, 404, `找不到打印机：${printerName}`);
  }
  return structuredClone(caps);
}

export async function getAdvancedCapabilities(printerName) {
  await delay(100);
  requireAuth();
  if (!MOCK_CAPABILITIES[printerName]) {
    throw new ApiError(`找不到打印机：${printerName}`, 404, `找不到打印机：${printerName}`);
  }
  return structuredClone(
    MOCK_ADVANCED[printerName] || { source: "none", features: [], parameters: [] }
  );
}

function readImageFromFile(file) {
  return new Promise((resolve) => {
    const url = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => {
      resolve({ img, width: img.naturalWidth || 1200, height: img.naturalHeight || 900, url });
    };
    img.onerror = () => {
      URL.revokeObjectURL(url);
      resolve(null);
    };
    img.src = url;
  });
}

export async function uploadFile(file, onProgress) {
  requireAuth();
  for (const pct of [20, 55, 85, 100]) {
    await delay(70);
    if (typeof onProgress === "function") onProgress(pct);
  }

  const fileId = `f_mock_${fileSeq++}`;
  const isPdf =
    file.type === "application/pdf" || (file.name || "").toLowerCase().endsWith(".pdf");

  if (isPdf) {
    const pageSizes = [
      [210.0, 297.0],
      [210.0, 297.0],
      [297.0, 210.0],
      [210.0, 297.0],
    ];
    const meta = {
      file_id: fileId,
      name: file.name || "document.pdf",
      kind: "pdf",
      pages: pageSizes.length,
      page_sizes_mm: pageSizes,
    };
    uploadedFiles.set(fileId, { meta, image: null });
    return meta;
  }

  const loaded = await readImageFromFile(file);
  const dpi = 300;
  const wMm = loaded ? Number(((loaded.width / dpi) * 25.4).toFixed(1)) : 150.0;
  const hMm = loaded ? Number(((loaded.height / dpi) * 25.4).toFixed(1)) : 100.0;
  const meta = {
    file_id: fileId,
    name: file.name || "photo.jpg",
    kind: "image",
    pages: 1,
    page_sizes_mm: [[wMm, hMm]],
  };
  uploadedFiles.set(fileId, { meta, image: loaded });
  return meta;
}

export async function deleteFile(fileId) {
  await delay(80);
  requireAuth();
  const entry = uploadedFiles.get(fileId);
  if (entry?.image?.url) {
    URL.revokeObjectURL(entry.image.url);
  }
  uploadedFiles.delete(fileId);
  return { ok: true };
}

function renderMockPageDataUrl({
  entry,
  pageIndex,
  sheetW,
  sheetH,
  printable,
  landscape,
  settings,
}) {
  const pxPerMm = 3.2;
  const wMm = landscape ? sheetH : sheetW;
  const hMm = landscape ? sheetW : sheetH;
  const canvas = document.createElement("canvas");
  canvas.width = Math.max(120, Math.round(wMm * pxPerMm));
  canvas.height = Math.max(120, Math.round(hMm * pxPerMm));
  const ctx = canvas.getContext("2d");

  // 整张白纸
  ctx.fillStyle = "#ffffff";
  ctx.fillRect(0, 0, canvas.width, canvas.height);

  // 可打印区 + 附加边距
  const px = (landscape ? printable.y_mm : printable.x_mm) + (Number(settings.margin_mm) || 0);
  const py = (landscape ? printable.x_mm : printable.y_mm) + (Number(settings.margin_mm) || 0);
  const pw = Math.max(
    10,
    (landscape ? printable.height_mm : printable.width_mm) - 2 * (Number(settings.margin_mm) || 0)
  );
  const ph = Math.max(
    10,
    (landscape ? printable.width_mm : printable.height_mm) - 2 * (Number(settings.margin_mm) || 0)
  );

  const areaX = px * pxPerMm;
  const areaY = py * pxPerMm;
  const areaW = pw * pxPerMm;
  const areaH = ph * pxPerMm;

  const pageSize = entry.meta.page_sizes_mm[pageIndex - 1] || [210, 297];
  const srcWmm = pageSize[0];
  const srcHmm = pageSize[1];

  let drawW = areaW;
  let drawH = areaH;
  if (settings.fit === "actual") {
    drawW = srcWmm * pxPerMm;
    drawH = srcHmm * pxPerMm;
  } else if (settings.fit === "fill") {
    const scale = Math.max(areaW / srcWmm, areaH / srcHmm);
    drawW = srcWmm * scale;
    drawH = srcHmm * scale;
  } else {
    const scale = Math.min(areaW / srcWmm, areaH / srcHmm);
    drawW = srcWmm * scale;
    drawH = srcHmm * scale;
  }

  let drawX = areaX;
  let drawY = areaY;
  if (settings.align !== "top-left") {
    drawX = areaX + (areaW - drawW) / 2;
    drawY = areaY + (areaH - drawH) / 2;
  }

  ctx.save();
  ctx.beginPath();
  ctx.rect(areaX, areaY, areaW, areaH);
  ctx.clip();

  if (settings.color === "mono") {
    ctx.filter = "grayscale(100%)";
  }

  if (entry.image?.img) {
    ctx.drawImage(entry.image.img, drawX, drawY, drawW, drawH);
  } else {
    // 绘制模拟 PDF 页面内容
    ctx.fillStyle = "#f8fafc";
    ctx.fillRect(drawX, drawY, drawW, drawH);
    ctx.strokeStyle = "#cbd5e1";
    ctx.lineWidth = 2;
    ctx.strokeRect(drawX + 1, drawY + 1, drawW - 2, drawH - 2);

    ctx.fillStyle = pageIndex % 2 === 0 ? "#0ea5e9" : "#2563eb";
    ctx.fillRect(drawX + drawW * 0.08, drawY + drawH * 0.08, drawW * 0.84, drawH * 0.09);

    ctx.fillStyle = "#ffffff";
    ctx.font = `bold ${Math.max(12, Math.round(drawW * 0.042))}px sans-serif`;
    ctx.fillText(
      `${entry.meta.name} — 第 ${pageIndex} 页`,
      drawX + drawW * 0.11,
      drawY + drawH * 0.135
    );

    ctx.fillStyle = "#334155";
    for (let i = 0; i < 8; i += 1) {
      const lineW = drawW * (i === 7 ? 0.52 : 0.78);
      ctx.fillRect(drawX + drawW * 0.08, drawY + drawH * (0.24 + i * 0.055), lineW, 7);
    }

    // 彩色图表示意（用于直观验证黑白/彩色切换）
    const colors = ["#ef4444", "#f59e0b", "#10b981", "#3b82f6"];
    colors.forEach((c, idx) => {
      ctx.fillStyle = c;
      const barH = drawH * (0.1 + ((idx + pageIndex) % 4) * 0.045);
      const bx = drawX + drawW * (0.12 + idx * 0.19);
      const by = drawY + drawH * 0.88 - barH;
      ctx.fillRect(bx, by, drawW * 0.13, barH);
    });
  }

  ctx.restore();
  return canvas.toDataURL("image/png");
}

export async function createPreview({ file_id, printer, settings }, { signal } = {}) {
  await delay(220, signal);
  requireAuth();
  const entry = uploadedFiles.get(file_id);
  if (!entry) {
    throw new ApiError("文件不存在或已过期", 404, "文件不存在或已过期");
  }
  const caps = MOCK_CAPABILITIES[printer];
  if (!caps) {
    throw new ApiError(`找不到打印机：${printer}`, 404, `找不到打印机：${printer}`);
  }

  const paper = caps.papers.find((p) => p.id === settings.paper_id) || caps.papers[0];
  const parsed = parsePageRanges(settings.page_ranges, entry.meta.pages);
  if (!parsed.valid) {
    throw new ApiError(parsed.error, 400, parsed.error);
  }

  const adjustments = [];
  const adv = settings.advanced || {};
  const wantBorderless = adv["psk:PageBorderless"] === "psk:Borderless" || adv["psk:PageBorderless"] === true;
  if (wantBorderless && settings.duplex && settings.duplex !== "none") {
    adjustments.push({
      name: "psk:PageBorderless",
      display_name: "无边距打印",
      requested: "psk:Borderless",
      requested_display: "开",
      actual: "psk:None",
      actual_display: "关",
      reason: "双面打印与无边距冲突，已由驱动自动关闭",
    });
  }
  const borderlessActive = wantBorderless && (!settings.duplex || settings.duplex === "none");
  const m = borderlessActive ? 0 : 4.2;

  const sheet = {
    width_mm: paper.width_mm,
    height_mm: paper.height_mm,
    printable: {
      x_mm: m,
      y_mm: m,
      width_mm: Number((paper.width_mm - 2 * m).toFixed(1)),
      height_mm: Number((paper.height_mm - 2 * m).toFixed(1)),
    },
  };

  const previewId = `p_mock_${previewSeq++}`;
  const pages = parsed.pages.map((idx) => {
    const [srcW, srcH] = entry.meta.page_sizes_mm[idx - 1] || [210, 297];
    let landscape = false;
    if (settings.orientation === "landscape") {
      landscape = true;
    } else if (settings.orientation === "portrait") {
      landscape = false;
    } else {
      landscape = srcW > srcH;
    }

    const url = renderMockPageDataUrl({
      entry,
      pageIndex: idx,
      sheetW: sheet.width_mm,
      sheetH: sheet.height_mm,
      printable: sheet.printable,
      landscape,
      settings,
    });
    return { index: idx, url, landscape };
  });

  return { preview_id: previewId, sheet, pages, adjustments };
}

export async function submitPrint({ file_id, printer, settings }) {
  await delay(260);
  requireAuth();
  const entry = uploadedFiles.get(file_id);
  if (!entry) {
    throw new ApiError("文件不存在，请重新上传", 404, "文件不存在，请重新上传");
  }
  const caps = MOCK_CAPABILITIES[printer];
  if (!caps) {
    throw new ApiError(`打印机不存在：${printer}`, 404, `打印机不存在：${printer}`);
  }
  if (!caps.duplex && settings.duplex && settings.duplex !== "none") {
    throw new ApiError("该打印机不支持双面打印", 400, "该打印机不支持双面打印");
  }

  const parsed = parsePageRanges(settings.page_ranges, entry.meta.pages);
  if (!parsed.valid) {
    throw new ApiError(parsed.error, 400, parsed.error);
  }

  const idNum = jobSeq++;
  const jobId = `j_${idNum}`;
  const job = {
    job_id: jobId,
    file_name: entry.meta.name,
    printer,
    status: "spooling",
    pages: parsed.count * (Number(settings.copies) || 1),
    submitted_at: new Date().toISOString(),
    error: null,
  };
  mockJobs.unshift(job);

  // 模拟后台作业状态流转
  window.setTimeout(() => {
    if (job.status === "spooling") job.status = "printing";
  }, 1800);
  window.setTimeout(() => {
    if (job.status === "printing") job.status = "done";
  }, 5600);

  const adjustments = [];
  const adv = settings.advanced || {};
  if ((adv["psk:PageBorderless"] === "psk:Borderless" || adv["psk:PageBorderless"] === true) && settings.duplex && settings.duplex !== "none") {
    adjustments.push({
      name: "psk:PageBorderless",
      display_name: "无边距打印",
      requested: "psk:Borderless",
      requested_display: "开",
      actual: "psk:None",
      actual_display: "关",
      reason: "双面打印与无边距冲突，已由驱动自动关闭",
    });
  }

  return { job_id: jobId, spool_job_ids: [idNum], adjustments };
}

export async function getJobs() {
  await delay(100);
  requireAuth();
  return mockJobs.map((j) => ({ ...j }));
}

export async function cancelJob(jobId) {
  await delay(150);
  requireAuth();
  const job = mockJobs.find((j) => j.job_id === jobId);
  if (!job) {
    throw new ApiError("作业不存在", 404, "作业不存在");
  }
  if (job.status === "spooling" || job.status === "printing") {
    job.status = "cancelled";
  }
  return { ok: true };
}
