import { requestJson } from "./api.js";

const root = document.getElementById("driverPresetPanel");
const select = document.getElementById("driverPresetSelect");
const actions = document.getElementById("driverPresetActions");
const dialog = document.getElementById("driverDialog");
const windows = document.getElementById("driverWindows");
const status = document.getElementById("driverStatus");
const panelStatus = document.getElementById("driverPresetStatus");
const text = document.getElementById("driverText");
const figures = new Map();
let printer = "";
let entries = [];
let socket = null;
let selectedWindow = "";
let loading = 0;
let desktopState = "unknown";
let inputNotice = "";
let changed = () => {};
const buttons = Object.fromEntries([...actions.querySelectorAll("button")].map(button => [button.dataset.action, button]));

function endpoint(name, id = "") {
  return "/api/driver-presets" + (id ? "/" + encodeURIComponent(id) : "") + "?printer=" + encodeURIComponent(name);
}

async function json(url, method = "GET", body) {
  const data = await requestJson(url, { method, body: body === undefined ? undefined : JSON.stringify(body) });
  if (!data) throw new Error("服务器返回的驱动设置响应格式无效");
  return data;
}

function current() {
  return entries.find(item => item.id === select.value) || entries.find(item => item.valid && item.is_default);
}

function syncButtons() {
  const selected = current();
  buttons.rename.disabled = buttons.remove.disabled = !selected;
  buttons.default.disabled = !selected?.valid;
  buttons.default.textContent = selected?.is_default ? "取消默认" : "设为默认";
}

async function refresh(name, selected) {
  const pending = ++loading;
  try {
    const data = await json(endpoint(name));
    if (pending !== loading) return;
    entries = data.presets;
    root.hidden = !data.supported;
    select.replaceChildren(new Option("使用队列默认", ""));
    for (const item of entries) {
      const option = new Option(item.name + (item.is_default ? "（默认）" : "") + (item.valid ? "" : "（已失效）"), item.id);
      select.add(option);
    }
    select.value = entries.some(item => item.id === selected) ? selected : "";
    panelStatus.textContent = "";
    syncButtons();
  } catch (error) {
    if (pending === loading) panelStatus.textContent = error.message;
  }
}

export function setDriverPrinter(name, onChange) {
  changed = onChange;
  if (printer === name) return;
  printer = name;
  entries = [];
  select.replaceChildren();
  root.hidden = true;
  if (name) refresh(name);
}

export function selectedDriverPreset(name) {
  const selected = entries.find(item => item.id === select.value);
  return name === printer ? selected?.id || null : null;
}

function send(message) {
  if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify(message));
}

function point(canvas, event) {
  const rect = canvas.getBoundingClientRect();
  return { x: (event.clientX - rect.left) / rect.width, y: (event.clientY - rect.top) / rect.height };
}

function addWindow(id) {
  const figure = document.createElement("figure");
  figure.className = "driver-window";
  const caption = document.createElement("figcaption");
  const canvas = document.createElement("canvas");
  canvas.tabIndex = 0;
  let press = null;
  canvas.style.touchAction = "none";
  canvas.addEventListener("pointerdown", event => {
    if (event.button !== 0) return;
    selectedWindow = id;
    canvas.focus();
    canvas.setPointerCapture(event.pointerId);
    press = { id: event.pointerId, x: event.clientX, y: event.clientY, start: point(canvas, event) };
  });
  canvas.addEventListener("pointerup", event => {
    if (press?.id !== event.pointerId) return;
    const end = point(canvas, event);
    if (Math.hypot(event.clientX - press.x, event.clientY - press.y) > 5) {
      send({ type: "drag", window: id, ...press.start, end_x: end.x, end_y: end.y });
    } else {
      send({ type: "click", window: id, ...press.start });
    }
    press = null;
  });
  canvas.addEventListener("pointercancel", () => {
    press = null;
  });
  canvas.addEventListener("wheel", event => {
    event.preventDefault();
    const delta = Math.sign(-event.deltaY) * 120;
    send({ type: "wheel", window: id, delta, ...point(canvas, event) });
  }, { passive: false });
  canvas.addEventListener("keydown", event => {
    if (event.ctrlKey || event.metaKey || event.altKey || event.isComposing) return;
    if (event.key.length === 1 && event.key !== " ") {
      send({ type: "text", window: id, text: event.key });
    } else {
      send({ type: "key", window: id, key: event.key === " " ? "Space" : event.key });
    }
    event.preventDefault();
  });
  figure.append(caption, canvas);
  windows.append(figure);
  const result = { figure, caption, canvas, revision: 0 };
  figures.set(id, result);
  return result;
}

function updateStatus(empty) {
  status.textContent = inputNotice || (desktopState === "locked"
    ? "Windows 桌面已锁定或不可交互。需前台的操作要先解锁。"
    : empty ? "等待驱动窗口。如果画面持续为空，请确认 Windows 已登录并解锁。" : "");
}

function addExternal(id) {
  const figure = document.createElement("figure");
  figure.className = "driver-window";
  const caption = document.createElement("figcaption");
  const close = document.createElement("button");
  close.type = "button";
  close.className = "btn btn-secondary btn-sm";
  close.textContent = "关闭它";
  close.addEventListener("click", () => send({ type: "close_external", window: id }));
  figure.append(caption, close);
  const result = { figure, caption, external: true };
  figures.set(id, result);
  return result;
}

function updateWindows(list) {
  const ids = new Set(list.map(item => item.id));
  for (const [id, item] of figures) {
    if (!ids.has(id)) {
      item.figure.remove();
      figures.delete(id);
    }
  }
  const operable = list.filter(item => !item.external && item.enabled && item.has_frame);
  if (operable[0]?.popup || !operable.some(item => item.id === selectedWindow)) {
    selectedWindow = operable[0]?.id || "";
  }
  updateStatus(list.length === 0);
  for (const [index, item] of list.entries()) {
    let view = figures.get(item.id);
    if (view && Boolean(view.external) !== item.external) {
      view.figure.remove();
      figures.delete(item.id);
      view = null;
    }
    view ||= item.external ? addExternal(item.id) : addWindow(item.id);
    if (windows.children[index] !== view.figure) {
      windows.insertBefore(view.figure, windows.children[index] || null);
    }
    const title = item.title || "打印驱动窗口";
    if (item.external) {
      view.caption.textContent = `驱动打开了外部程序：${item.process} / ${title}，已忽略`;
      continue;
    }
    view.caption.textContent = title + (item.enabled ? "" : "（等待弹窗关闭）") +
      (item.has_frame ? "" : "（画面暂不可用）");
    view.canvas.hidden = !item.has_frame;
    view.canvas.inert = !item.enabled;
    if (!item.jpeg) continue;
    const revision = ++view.revision;
    const image = new Image();
    image.onload = () => {
      if (revision !== view.revision) return;
      if (view.canvas.width !== item.width) view.canvas.width = item.width;
      if (view.canvas.height !== item.height) view.canvas.height = item.height;
      view.canvas.getContext("2d").drawImage(image, 0, 0);
    };
    image.src = "data:image/jpeg;base64," + item.jpeg;
  }
}

async function launch(name) {
  const title = window.prompt("保存为驱动预设。请输入名称。", current()?.name || "");
  if (!title?.trim()) return;
  const payload = { printer: name, name: title.trim(), base_preset_id: current()?.valid ? current().id : null };
  const opened = await json("/api/driver-ui", "POST", payload);
  figures.clear();
  windows.replaceChildren();
  selectedWindow = "";
  desktopState = opened.desktop_state;
  inputNotice = "";
  updateStatus(true);
  dialog.showModal();
  const url = new URL("/api/driver-ui/" + encodeURIComponent(opened.session_id) + "/ws", location.href);
  url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
  const connection = new WebSocket(url);
  socket = connection;
  connection.onmessage = event => {
    if (socket !== connection) return;
    const data = JSON.parse(event.data);
    if (data.type === "windows") {
      updateWindows(data.windows);
    } else if (data.type === "notice") {
      inputNotice = data.detail;
      updateStatus(figures.size === 0);
    } else {
      socket = null;
      dialog.close();
      if (data.type === "saved" && name === printer) refresh(name, data.preset.id).then(() => { if (name === printer) changed(); });
      if (data.type === "error") panelStatus.textContent = data.detail;
    }
  };
  connection.onclose = () => {
    if (socket === connection) {
      socket = null;
      dialog.close();
      panelStatus.textContent = "驱动窗口连接已关闭";
    }
  };
}

select.addEventListener("change", () => { syncButtons(); changed(); });
actions.addEventListener("click", async event => {
  const action = event.target.closest("button")?.dataset.action;
  if (!action || !printer) return;
  const name = printer;
  const item = current();
  try {
    if (action === "open") {
      buttons.open.disabled = true;
      try { await launch(name); } finally { buttons.open.disabled = false; }
      return;
    }
    if (!item) return;
    if (action === "rename") {
      const title = window.prompt("驱动预设新名称", item.name);
      if (!title?.trim()) return;
      await json(endpoint(name, item.id), "PATCH", { name: title.trim() });
    } else if (action === "default") {
      await json(endpoint(name, item.id), "PATCH", { is_default: !item.is_default });
    } else if (action === "remove" && window.confirm("删除驱动预设“" + item.name + "”？")) {
      await json(endpoint(name, item.id), "DELETE");
    }
    if (name === printer) {
      await refresh(name, select.value);
      changed();
    }
  } catch (error) { panelStatus.textContent = error.message; }
});

dialog.addEventListener("close", () => {
  if (!socket) return;
  send({ type: "cancel" });
  socket.close();
  socket = null;
});
const closeSession = document.getElementById("driverClose");
const closePopup = document.createElement("button");
closePopup.type = "button";
closePopup.className = "btn btn-secondary btn-sm";
closePopup.textContent = "关闭最上层弹窗";
closePopup.addEventListener("click", () => send({ type: "close_popup" }));
closeSession.before(closePopup);
closeSession.addEventListener("click", () => dialog.close());
document.getElementById("driverSendText").addEventListener("click", () => {
  if (!selectedWindow || !text.value) return;
  send({ type: "text", window: selectedWindow, text: text.value });
  text.value = "";
});
