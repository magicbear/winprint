// HTTP API 客户端（严格遵循 DESIGN.md §3；仅在 ?mock=1 时切换到 dev mock）

export class ApiError extends Error {
  constructor(message, status = 0, detail = "") {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail || message;
  }
}

const searchParams = new URLSearchParams(window.location.search);
export const IS_MOCK_MODE = searchParams.get("mock") === "1";

let unauthorizedHandler = null;
let mockModulePromise = null;

export function setUnauthorizedHandler(fn) {
  unauthorizedHandler = fn;
}

async function getMockBackend() {
  if (!mockModulePromise) {
    mockModulePromise = import("./mock.js");
  }
  return mockModulePromise;
}

function notifyUnauthorizedIfNeeded(status, skipAuthHook) {
  if (status === 401 && !skipAuthHook && typeof unauthorizedHandler === "function") {
    unauthorizedHandler();
  }
}

async function extractErrorMessage(res) {
  const fallback = `请求失败（HTTP ${res.status}）`;
  try {
    const text = await res.text();
    if (!text) return fallback;
    try {
      const data = JSON.parse(text);
      if (data && typeof data.detail === "string" && data.detail.trim()) {
        return data.detail.trim();
      }
      if (data && Array.isArray(data.detail) && data.detail.length > 0) {
        return data.detail.map((item) => item.msg || JSON.stringify(item)).join("；");
      }
    } catch {
      return text.slice(0, 200);
    }
  } catch {
    // ignore
  }
  return fallback;
}

export async function requestJson(url, options = {}) {
  const { skipAuthHook = false, ...fetchOptions } = options;
  let res;
  try {
    res = await fetch(url, {
      credentials: "same-origin",
      ...fetchOptions,
      headers: {
        ...(fetchOptions.body && !(fetchOptions.body instanceof FormData)
          ? { "Content-Type": "application/json" }
          : {}),
        ...(fetchOptions.headers || {}),
      },
    });
  } catch (err) {
    if (err && err.name === "AbortError") {
      throw err;
    }
    throw new ApiError("无法连接到打印服务器，请检查局域网连接", 0);
  }

  if (!res.ok) {
    const detail = await extractErrorMessage(res);
    notifyUnauthorizedIfNeeded(res.status, skipAuthHook);
    throw new ApiError(detail, res.status, detail);
  }

  if (res.status === 204) return null;
  const contentType = res.headers.get("content-type") || "";
  if (contentType.includes("application/json")) {
    return res.json();
  }
  return null;
}

export async function login(password) {
  if (IS_MOCK_MODE) {
    const mock = await getMockBackend();
    return mock.login(password);
  }
  return requestJson("/api/login", {
    method: "POST",
    body: JSON.stringify({ password }),
    skipAuthHook: true,
  });
}

export async function getPrinters() {
  if (IS_MOCK_MODE) {
    const mock = await getMockBackend();
    try {
      return await mock.getPrinters();
    } catch (err) {
      if (err instanceof ApiError) notifyUnauthorizedIfNeeded(err.status, false);
      throw err;
    }
  }
  return requestJson("/api/printers", { method: "GET" });
}

export async function getCapabilities(printerName) {
  if (IS_MOCK_MODE) {
    const mock = await getMockBackend();
    try {
      return await mock.getCapabilities(printerName);
    } catch (err) {
      if (err instanceof ApiError) notifyUnauthorizedIfNeeded(err.status, false);
      throw err;
    }
  }
  return requestJson(`/api/printers/${encodeURIComponent(printerName)}/capabilities`, {
    method: "GET",
  });
}

export async function getAdvancedCapabilities(printerName) {
  if (IS_MOCK_MODE) {
    const mock = await getMockBackend();
    try {
      return await mock.getAdvancedCapabilities(printerName);
    } catch (err) {
      if (err instanceof ApiError) notifyUnauthorizedIfNeeded(err.status, false);
      throw err;
    }
  }
  return requestJson(`/api/printers/${encodeURIComponent(printerName)}/advanced`, {
    method: "GET",
  });
}

const MIME_EXTENSION_MAP = {
  "application/pdf": ".pdf",
  "image/jpeg": ".jpg",
  "image/png": ".png",
  "image/webp": ".webp",
  "image/heic": ".heic",
  "image/heif": ".heif",
  "image/tiff": ".tiff",
  "image/bmp": ".bmp",
  "image/gif": ".gif",
};

function resolveUploadFilename(file) {
  const raw = (file?.name || "").trim();
  if (raw && raw.includes(".") && raw.split(".").pop().length > 0) {
    return raw;
  }
  const ext = MIME_EXTENSION_MAP[(file?.type || "").toLowerCase()] || ".jpg";
  return `${raw || "upload"}${ext}`;
}

/**
 * 上传单个文件，通过 XHR 回调上传进度 (0..100)
 */
export async function uploadFile(file, onProgress) {
  if (IS_MOCK_MODE) {
    const mock = await getMockBackend();
    try {
      return await mock.uploadFile(file, onProgress);
    } catch (err) {
      if (err instanceof ApiError) notifyUnauthorizedIfNeeded(err.status, false);
      throw err;
    }
  }

  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/files");
    xhr.withCredentials = true;

    xhr.upload.onprogress = (evt) => {
      if (typeof onProgress === "function" && evt.lengthComputable && evt.total > 0) {
        const pct = Math.min(100, Math.round((evt.loaded / evt.total) * 100));
        onProgress(pct);
      }
    };

    xhr.onload = () => {
      const status = xhr.status;
      if (status >= 200 && status < 300) {
        try {
          const data = JSON.parse(xhr.responseText);
          if (typeof onProgress === "function") onProgress(100);
          resolve(data);
        } catch {
          reject(new ApiError("服务器返回数据格式错误", status));
        }
        return;
      }

      let detail = `上传失败（HTTP ${status}）`;
      try {
        const parsed = JSON.parse(xhr.responseText);
        if (parsed && typeof parsed.detail === "string" && parsed.detail.trim()) {
          detail = parsed.detail.trim();
        }
      } catch {
        // ignore
      }
      notifyUnauthorizedIfNeeded(status, false);
      reject(new ApiError(detail, status, detail));
    };

    xhr.onerror = () => {
      reject(new ApiError("上传中断，请检查网络连接", 0));
    };

    xhr.onabort = () => {
      reject(new ApiError("上传已取消", 0));
    };

    const formData = new FormData();
    formData.append("file", file, resolveUploadFilename(file));
    xhr.send(formData);
  });
}

export async function deleteFile(fileId) {
  if (IS_MOCK_MODE) {
    const mock = await getMockBackend();
    try {
      return await mock.deleteFile(fileId);
    } catch (err) {
      if (err instanceof ApiError) notifyUnauthorizedIfNeeded(err.status, false);
      throw err;
    }
  }
  return requestJson(`/api/files/${encodeURIComponent(fileId)}`, { method: "DELETE" });
}

export async function createPreview({ file_id, printer, settings }, { signal } = {}) {
  if (IS_MOCK_MODE) {
    const mock = await getMockBackend();
    try {
      return await mock.createPreview({ file_id, printer, settings }, { signal });
    } catch (err) {
      if (err instanceof ApiError) notifyUnauthorizedIfNeeded(err.status, false);
      throw err;
    }
  }
  return requestJson("/api/preview", {
    method: "POST",
    body: JSON.stringify({ file_id, printer, settings }),
    signal,
  });
}

export async function submitPrint({ file_id, printer, settings }) {
  if (IS_MOCK_MODE) {
    const mock = await getMockBackend();
    try {
      return await mock.submitPrint({ file_id, printer, settings });
    } catch (err) {
      if (err instanceof ApiError) notifyUnauthorizedIfNeeded(err.status, false);
      throw err;
    }
  }
  return requestJson("/api/print", {
    method: "POST",
    body: JSON.stringify({ file_id, printer, settings }),
  });
}

export async function getJobs() {
  if (IS_MOCK_MODE) {
    const mock = await getMockBackend();
    try {
      return await mock.getJobs();
    } catch (err) {
      if (err instanceof ApiError) notifyUnauthorizedIfNeeded(err.status, false);
      throw err;
    }
  }
  return requestJson("/api/jobs", { method: "GET" });
}

export async function cancelJob(jobId) {
  if (IS_MOCK_MODE) {
    const mock = await getMockBackend();
    try {
      return await mock.cancelJob(jobId);
    } catch (err) {
      if (err instanceof ApiError) notifyUnauthorizedIfNeeded(err.status, false);
      throw err;
    }
  }
  return requestJson(`/api/jobs/${encodeURIComponent(jobId)}`, { method: "DELETE" });
}
