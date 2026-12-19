import { getPrinters } from "./api.js";
import { getPrinterStatusInfo } from "./utils.js";

const mount = document.getElementById("appNav");

if (mount) {
  const isLabels = location.pathname.endsWith("/labels.html");
  const isApi = location.pathname.endsWith("/api.html");
  const isIndex = !isLabels && !isApi;
  const mobile = window.matchMedia("(max-width: 767px)");
  const icons = {
    print: '<path d="M6 9V3h12v6M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2"/><path d="M6 14h12v7H6z"/>',
    templates: '<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/>',
    jobs: '<rect x="4" y="3" width="16" height="18" rx="2"/><path d="M8 8h8M8 12h8M8 16h5"/>',
    labels: '<path d="M20.6 13.4 13.4 20.6a2 2 0 0 1-2.8 0L2 12V3h9l9.6 7.6a2 2 0 0 1 0 2.8Z"/><circle cx="7" cy="8" r="1"/>',
    more: '<circle cx="5" cy="12" r="1.5"/><circle cx="12" cy="12" r="1.5"/><circle cx="19" cy="12" r="1.5"/>',
  };
  const tabs = [
    ["print", "打印"],
    ["templates", "模板"],
    ["labels", "标签"],
    ["jobs", "任务"],
    ["more", "更多"],
  ];

  function destination(tab) {
    const labelPage = tab === "labels" || tab === "templates";
    const url = new URL(labelPage ? "./labels.html" : "./index.html", location.href);
    if (new URLSearchParams(location.search).get("mock") === "1") {
      url.searchParams.set("mock", "1");
    }
    if (tab === "jobs" || tab === "more") url.hash = tab;
    if (tab === "templates") url.hash = "templates";
    if (isIndex && !labelPage) {
      url.pathname = location.pathname;
      url.search = location.search;
    }
    return url.href;
  }

  function makeNav(className) {
    const nav = document.createElement("nav");
    nav.className = className;
    nav.setAttribute("aria-label", "主导航");
    for (const [tab, title] of tabs) {
      if (className === "app-nav-bottom" && tab === "jobs") continue;
      const link = document.createElement("a");
      link.className = "app-nav-link";
      link.dataset.appTab = tab;
      link.href = destination(tab);
      link.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${icons[tab]}</svg><span>${title}</span>`;
      nav.appendChild(link);
    }
    return nav;
  }

  const bottom = makeNav("app-nav-bottom");
  const top = makeNav("app-nav-top");
  mount.appendChild(bottom);
  const header = document.querySelector(".header-inner") || document.querySelector(".topbar");
  if (header) header.insertBefore(top, header.querySelector(".header-actions") || null);
  document.body.classList.add("has-app-nav");

  const apiLink = document.querySelector("[data-app-api-link]");
  if (apiLink && new URLSearchParams(location.search).get("mock") === "1") {
    apiLink.href = "./api.html?mock=1";
  }

  let printerRequest = 0;
  async function refreshMorePrinters() {
    const list = document.getElementById("morePrinters");
    const status = document.getElementById("morePrintersStatus");
    if (!list || !status) return;
    const request = ++printerRequest;
    status.textContent = "正在读取打印机状态…";
    list.replaceChildren();
    try {
      const printers = await getPrinters();
      if (request !== printerRequest) return;
      status.textContent = printers.length ? "" : "暂无可用打印机";
      for (const printer of printers) {
        const row = document.createElement("li");
        row.className = "more-printer";
        const name = document.createElement("span");
        name.textContent = printer.name;
        const info = getPrinterStatusInfo(printer.status);
        const badge = document.createElement("span");
        badge.className = `status-badge ${info.cls}`;
        badge.textContent = info.label;
        row.append(name, badge);
        list.appendChild(row);
      }
    } catch (error) {
      if (request !== printerRequest) return;
      status.textContent = `获取打印机失败：${error.message || "请稍后重试"}`;
    }
  }

  document.getElementById("moreRefreshPrinters")?.addEventListener("click", refreshMorePrinters);

  function updateView() {
    const hash = location.hash.trim().toLowerCase();
    let active = isLabels ? (hash === "#templates" ? "templates" : "labels") : isApi ? "more" : "print";
    if (isIndex && ["#jobs", "#more"].includes(hash)) {
      active = hash.slice(1);
    }
    document.body.dataset.appView = active;
    for (const link of document.querySelectorAll("[data-app-tab]")) {
      const selected = active === "jobs" && link.closest(".app-nav-bottom") ? "more" : active;
      if (link.dataset.appTab === selected) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    }
    if (!isIndex) return;
    const sidebar = document.querySelector(".app-layout > .sidebar");
    const stage = document.querySelector(".app-layout > .main-stage");
    const preview = stage.querySelector(".preview-card");
    const jobs = document.getElementById("jobsSection");
    const more = document.getElementById("moreSection");
    sidebar.hidden = active !== "print";
    stage.hidden = active === "more";
    preview.hidden = active === "jobs";
    jobs.hidden = active === "print" && mobile.matches;
    more.hidden = active !== "more";
    if (active === "more") refreshMorePrinters();
  }

  window.addEventListener("hashchange", updateView);
  mobile.addEventListener("change", updateView);
  updateView();
}
