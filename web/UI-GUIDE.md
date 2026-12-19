# WinPrint Web UI 规范指南（UI-GUIDE）

本规范定义 WinPrint Web 的统一视觉语言、设计令牌与组件约定，供所有前端样式模块共同遵循。

- **技术约束**：原生 CSS，零构建、零外部 CDN/字体；系统亮色/暗色自动跟随；移动端竖屏优先（390px）+ 桌面两栏（≥960px）。
- **令牌来源**：[theme.css](./theme.css)（已在 `index.html` 中优先加载于 `style.css` 之前）。**所有颜色、圆角、阴影、间距、字号、动效与焦点环必须使用 `var(--...)` 令牌，严禁硬编码裸色值**（仅纸张白底 `#ffffff` 及 Lightbox 暗色遮罩内纯白文字除外）。
- **DOM 兼容**：严禁改动 `app.js` / `advanced-ui.js` / `driver-ui.js` 依赖的 `id` 与类名。全局已在 `theme.css` 与 `style.css` 中统一设置 `[hidden] { display: none !important; }`，确保使用原生 `hidden` 属性的容器（如 `#driverPresetPanel`）不会被自定义 `display` 规则意外显示。
- **旧令牌向后兼容**：原 `style.css` 的全部 29 个 `:root` 变量（`--bg`、`--bg-canvas`、`--surface`、`--surface-2`、`--surface-hover`、`--border`、`--border-strong`、`--text`、`--text-secondary`、`--text-muted`、`--primary`、`--primary-hover`、`--primary-soft`、`--primary-text`、`--success`/`-soft`、`--warn`/`-soft`、`--danger`/`-soft`、`--info`/`-soft`、`--printable-stroke`、`--sheet-shadow`、`--card-shadow`、`--radius-sm/md/lg`、`--header-height`、`--mobile-bar-height`）已在 `theme.css` 中**原名保留**，无重命名破坏，可与新增令牌直接混用。

---

## 1. 模块分工与加载顺序

`index.html` 样式加载顺序：
1. `./theme.css` — 全局设计令牌（亮/暗两套）
2. `./style.css` — 基础布局、页头、上传与文件列表、打印设置与高级驱动面板、底部/侧边打印栏
3. `./preview.css` — 预览卡片、纸张阴影与可打印区虚线、页码/翻页控件、缩放切换、放大 Lightbox、加载/空状态（由 Copilot 负责覆盖增强）
4. `./jobs.css` — 作业列表卡片、作业行与状态、Toast 提示（由 DeepSeek 负责覆盖增强）
5. `./driver-ui.css` — 登录模态框、驱动预设面板与远程驱动 `<dialog>` 窗口外观（由 Qwen 负责覆盖增强）
6. `./nav.css` / `./nav.js` — 各页面共享导航，手机底栏、桌面顶栏及安全区留白。

导航约定：手机底栏依次为「打印 / 模板 / 标签 / 更多」，桌面顶栏依次为
「打印 / 模板 / 标签 / 任务 / 更多」。文档打印使用 `index.html`（或 `#print`）；
`labels.html#templates` 为模板库，`labels.html` 或 `labels.html#editor` 为标签编辑器；
任务使用 `index.html#jobs`，手机从 `index.html#more` 的「打印任务」进入，
任务视图手机底栏高亮「更多」。API 文档属于「更多」。
导航保留 `?mock=1`。手机打印栏位于导航栏上方，非打印视图不显示；
浏览器后退/前进和窗口尺寸变化须同步更新选中态与可见视图。
`manifest.webmanifest` 的静态主题色采用浅色背景，页面 `theme-color` 根据系统亮暗色覆盖。

---

## 2. 设计令牌速查（来自 `theme.css`）

| 分类 | 核心令牌 |
|---|---|
| 页面与表面 | `--bg`、`--bg-canvas`、`--surface`、`--surface-2`、`--surface-3`、`--surface-hover`、`--surface-elevated`、`--surface-glass`、`--backdrop` |
| 边框 | `--border`、`--border-subtle`、`--border-strong` |
| 文字 | `--text`、`--text-secondary`、`--text-muted` |
| 主色 | `--primary`、`--primary-hover`、`--primary-active`、`--primary-soft`、`--primary-border`、`--primary-gradient`、`--primary-text` |
| 语义色 | `--success` / `--success-soft` / `--success-border`；`--warn*`；`--danger*`；`--info*`；`--neutral-soft` |
| 字体字号 | `--font-sans`、`--font-mono`；`--text-xs`(12) / `--text-sm`(13) / `--text-base`(14) / `--text-md`(15) / `--text-lg`(17) / `--text-xl`(20) |
| 间距 | `--space-1`(4) ~ `--space-10`(40) |
| 圆角 | `--radius-xs`(6) / `--radius-sm`(8) / `--radius-md`(12) / `--radius-lg`(16) / `--radius-xl`(20) / `--radius-full`(9999) |
| 阴影 | `--shadow-xs` / `--shadow-sm` / `--shadow-md` / `--shadow-lg` / `--shadow-xl` / `--shadow-primary` / `--card-shadow` / `--sheet-shadow` |
| 焦点与动效 | `--focus-ring`、`--focus-ring-offset`、`--duration-fast`(120ms) / `--duration-normal`(200ms) / `--duration-slow`(300ms)、`--ease-out` |
| 层级 | `--z-sticky`(20) / `--z-mobile-bar`(30) / `--z-header`(40) / `--z-drag`(60) / `--z-modal`(80) / `--z-toast`(100) |

---

## 3. 组件规范

### 3.1 卡片（`.card`）
- 背景 `var(--surface)`，边框 `1px solid var(--border)`，圆角 `var(--radius-lg)`，阴影 `var(--card-shadow)`，内边距 `var(--space-4)`（桌面 `var(--space-5)`）。
- 卡片头 `.card-header`：`display: flex; align-items: center; justify-content: space-between; gap: var(--space-2); margin-bottom: var(--space-3)`。标题 `.card-title` 字号 `var(--text-md)`，字重 `var(--weight-semibold)`，字距 `-0.01em`。

### 3.2 按钮（`.btn` 及变体）
- 最小可点击高度：常规 `38px`，`.btn-sm` `32px`，`.btn-xs` `28px`，`.btn-lg` `44px`（满足移动端触控热区）。
- 圆角 `var(--radius-sm)`（大按钮 `var(--radius-md)`），过渡 `var(--duration-fast) var(--ease-out)`，`:focus-visible` 统一使用 `box-shadow: var(--focus-ring); outline: none`。
- 变体：
  - `.btn-primary`：背景 `var(--primary-gradient)`，文字 `var(--primary-text)`，阴影 `var(--shadow-primary)`，悬停提亮/加深，按下 `translateY(1px)`。
  - `.btn-secondary`：背景 `var(--surface-2)`，边框 `1px solid var(--border)`，文字 `var(--text)`，悬停 `var(--surface-hover)` + `var(--border-strong)`。
  - `.btn-ghost`：透明背景，文字 `var(--text-secondary)`，悬停 `var(--surface-hover)` + `var(--text)`。
  - `.btn-danger-ghost`：透明背景，文字 `var(--danger)`，悬停 `var(--danger-soft)` + `1px solid var(--danger-border)`。

### 3.3 分段按钮（`.segmented` / `.seg-btn`）
- 容器背景 `var(--surface-2)`，边框 `1px solid var(--border)`，圆角 `var(--radius-sm)`，内边距 `3px`，`display: grid; grid-auto-flow: column; grid-auto-columns: 1fr; gap: 3px`。
- 选中态 `.seg-btn.active`：背景 `var(--surface)`，文字 `var(--primary)`，字重 `var(--weight-semibold)`，阴影 `var(--shadow-xs)`，边框 `1px solid var(--border-subtle)`。
- 三态高级设置分段按钮（`跟随预设` / `关` / `开`）：当处于非继承态时容器或外层 `.adv-item.is-modified` 显示柔和主色高亮 `var(--primary-soft)`。

### 3.4 下拉与输入（`.form-control`）
- 高度 `38px`，圆角 `var(--radius-sm)`，边框 `1px solid var(--border)`，背景 `var(--surface)`，文字 `var(--text)`，字号 `var(--text-base)`。
- `:hover` 边框升至 `var(--border-strong)`；`:focus-visible` 边框 `var(--primary)` + `box-shadow: var(--focus-ring)`。
- 下拉箭头统一用 `currentColor` SVG 数据 URI，避免系统原生箭头在暗色模式下对比度不足。

### 3.5 开关与复选（`.switch-row` / `.checkbox-chip`）
- 复选框使用 `accent-color: var(--primary)`，容器配 `var(--surface-2)` 底色、圆角 `var(--radius-sm)`、边框 `1px solid var(--border)`，悬停态切换 `var(--surface-hover)`。

### 3.6 数值步进（`.stepper`）
- 整体圆角 `var(--radius-sm)`，边框 `1px solid var(--border)`，背景 `var(--surface)`，左右按钮宽 `36px` 悬停 `var(--surface-hover)`，中间数值等宽对齐 `font-variant-numeric: tabular-nums`。

### 3.7 徽章与状态点（`.badge` / `.status-badge` / `.polling-dot`）
- 胶囊圆角 `var(--radius-full)`，字号 `var(--text-xs)`，字重 `var(--weight-semibold)`，内边距 `2px 9px`，`display: inline-flex; align-items: center; gap: 5px`。
- **类名锁定**：`.status-badge` 及其全部 10 个修饰类 `.status-ready` / `.status-busy` / `.status-paused` / `.status-offline` / `.status-error` / `.status-unknown` / `.status-spooling` / `.status-printing` / `.status-done` / `.status-cancelled` 均由 `app.js` 动态拼接，且**打印机状态与作业列表共用**，类名不可修改或拆分。
- 状态色映射（同时用于打印机状态与作业状态）：
  - `.status-ready` / `.status-done` / `.badge-success`：`--success-soft` 底、`--success` 字、`--success-border` 框
  - `.status-busy` / `.status-printing` / `.status-spooling` / `.badge-info`：`--info-soft` 底、`--info` 字、`--info-border` 框
  - `.status-paused` / `.badge-warn`：`--warn-soft` 底、`--warn` 字、`--warn-border` 框
  - `.status-error` / `.status-offline` / `.badge-danger`：`--danger-soft` 底、`--danger` 字、`--danger-border` 框
  - `.status-cancelled` / `.status-unknown` / `.badge-neutral`：`--neutral-soft` 底、`--text-secondary` 字、`--border` 框
- 活跃状态可在 `.status-badge::before` 呈现 `6px` 圆点（`border-radius: var(--radius-full); background: currentColor`）；`.polling-dot` 为 `8px` 脉动圆点（`var(--info)` + 低幅度脉冲动画，遵守 `prefers-reduced-motion`）。

### 3.8 横幅提示（`.inline-notice` / `.adv-adjust-banner` / `.field-error`）
- 信息/加载横幅：`var(--info-soft)` 背景、`1px solid var(--info-border)`、`var(--info)` 文字、圆角 `var(--radius-sm)`。
- 冲突/警告横幅（如 `#driverAdvancedAdjustBanner`）：`var(--warn-soft)` 背景、左侧 `3px solid var(--warn)` 强调条、`var(--warn)` 标题、圆角 `var(--radius-sm)`，列表紧凑排版。
- 错误提示（`.field-error` / `.job-error`）：`var(--danger)` 文字或 `var(--danger-soft)` 浅底卡片。

### 3.9 列表行（`.file-item` / `.job-item`）
- 背景 `var(--surface-2)`，边框 `1px solid var(--border)`，圆角 `var(--radius-md)`，内边距 `var(--space-3)`，行距 `var(--space-2)`。
- 悬停态：`background: var(--surface-hover); border-color: var(--border-strong)`；过渡 `var(--duration-fast) var(--ease-out)`。
- 选中态（如 `.file-item.active`）：`border-color: var(--primary); background: var(--primary-soft); box-shadow: inset 0 0 0 1px var(--primary-border)`。
- 文件名/作业名使用单行省略 `overflow: hidden; text-overflow: ellipsis; white-space: nowrap`，元信息使用 `var(--text-xs)` + `var(--text-muted)` + `font-variant-numeric: tabular-nums`。

### 3.10 空状态与加载骨架（`.preview-state` / `.jobs-empty` / `.skeleton`）
- 空状态：居中布局、柔和图标（`var(--text-muted)`、不透明度 `0.7`）、标题 `var(--text-base)` `var(--text-secondary)`、说明 `var(--text-xs)` `var(--text-muted)`；虚线浅框 `1px dashed var(--border-strong)` + `var(--surface-2)`。
- 骨架屏（可选工具类 `.skeleton`）：`linear-gradient(90deg, var(--skeleton-base) 25%, var(--skeleton-highlight) 50%, var(--skeleton-base) 75%)`，圆角 `var(--radius-sm)`，遵守 `prefers-reduced-motion`。

### 3.11 模态框与 `<dialog>`（供 `web/driver-ui.css` 使用）
**涉及 DOM / 选择器**：
- 口令登录模态框：`#loginModal.modal.login-modal`、`.modal-card`、`#loginTitle.modal-title`、`.modal-desc`、`#loginForm.login-form`、`#loginPasswordInput`、`#loginError`、`#loginSubmitBtn`
- 驱动预设面板：`#driverPresetPanel`、`.driver-presets`、`#driverPresetSelect`、`#driverPresetActions.driver-actions`（内含 `[data-action="open|rename|default|remove"]` 按钮）、`#driverPresetStatus`
- 远程驱动对话框：`dialog#driverDialog.driver-dialog`、`::backdrop`、`#driverStatus`、`#driverWindows.driver-windows`、`.driver-window`（含 `figcaption` + `canvas`）、`.driver-text-input`、`#driverText`、`#driverSendText`、`#driverClose`

**视觉约定**：
- 遮罩层（`.modal` / `.driver-dialog::backdrop`）：背景 `var(--backdrop)` + `backdrop-filter: blur(6px)`。
- 弹窗容器（`.modal-card` / `.driver-dialog`）：背景 `var(--surface-elevated)`，边框 `1px solid var(--border)`，圆角 `var(--radius-xl)`，阴影 `var(--shadow-xl)`，内边距 `var(--space-6)`（移动端 `var(--space-4)`）。
- 驱动预设面板（`#driverPresetPanel`）：作为设置卡片内嵌分组区，使用 `var(--surface-2)` 底色、`1px solid var(--border)`、圆角 `var(--radius-md)`、内边距 `var(--space-3)`；操作按钮对齐 `.btn-secondary` / `.btn-sm` 视觉（主操作 `[data-action="open"]` 可配主色软底 `--primary-soft` + `--primary-border` + `--primary` 字，删除按钮 `[data-action="remove"]` 悬停使用 `--danger-soft` + `--danger` 字）。
- 远程驱动窗口（`.driver-window`）：每扇 Windows 窗口呈现为清晰卡片（`var(--surface-2)` 背景、`1px solid var(--border)`、圆角 `var(--radius-md)`、阴影 `var(--shadow-md)`），`figcaption` 作为窗口标题栏（`var(--text-xs)` `var(--text-secondary)`），`canvas` 居中展示并支持 `:focus-visible` `var(--focus-ring)`。
- **Top Layer 提示注意**：原生 `<dialog id="driverDialog">` 通过 `showModal()` 打开后位于浏览器 Top Layer，层级高于常规文档流中的 `#toastContainer`（即使 `z-index` 更高也会被盖住）；因此远程驱动会话内的即时状态与提示须继续渲染在对话框内部的 `#driverStatus` 中，避免依赖外部 Toast。
- 底部文字输入栏（`.driver-text-input`）：输入框对齐 `.form-control` 风格，发送/关闭按钮分别对齐 `.btn-primary` 与 `.btn-secondary` 风格。

### 3.12 作业列表与 Toast（供 `web/jobs.css` 使用）
**涉及 DOM / 选择器**：
- 作业卡片：`#jobsSection.card.jobs-card`、`.jobs-title-wrap`、`#jobsPollingIndicator.polling-dot`、`#refreshJobsBtn`、`#jobsEmpty.jobs-empty`、`#jobsList.jobs-list`
- 作业行（由 `app.js` 动态生成）：`li.job-item` > `.job-main`（`.job-top` > `.status-badge.status-{spooling|printing|done|cancelled|error}` + `.job-filename`；`.job-meta`；可选 `.job-error`）+ `.job-actions`（取消按钮）
- Toast 提示：`#toastContainer.toast-container`、`div.toast.toast-{info|success|error}`

**视觉约定**：
- `.jobs-card` 遵守 3.1 卡片与 3.9 列表行规范；为不同状态的 `.job-item` 增加细微左侧状态色条（或柔和状态点），使进行中（`printing`/`spooling`）、已完成（`done`）、错误（`error`）与已取消（`cancelled`）一眼区分。
- `.jobs-empty` 遵守 3.10 空状态规范（居中柔和虚线框 + 合适上下留白）。
- `.toast-container` 固定在右下角（桌面，距边 `var(--space-5)`）或底部打印栏上方（手机，`bottom: calc(var(--mobile-bar-height) + env(safe-area-inset-bottom) + 12px)`），`z-index: var(--z-toast)`。
- `.toast` 使用 `var(--surface-elevated)` 卡片底色（带 `backdrop-filter: blur(10px)`）、`1px solid var(--border)`、`var(--radius-md)`、`var(--shadow-lg)`，左侧 `3.5px` 语义强调色条（`.toast-success` → `--success`、`.toast-error` → `--danger`、`.toast-info` → `--info`），入场使用平滑上移淡入（`var(--duration-normal) var(--ease-out)`）。

### 3.13 预览区与 Lightbox（供 `web/preview.css` 使用）
**涉及 DOM / 选择器**：
- 预览卡片：`.preview-card`、`.preview-header`、`.preview-title-group`（`#previewTitle`、`#previewSheetInfo`、`#previewCountBadge`）、`.preview-toolbar`（`.checkbox-chip` + `#showPrintableCheckbox`、`#previewViewModeGroup.segmented.segmented-sm`）
- 翻页控件：`#previewPager.preview-pager`、`#prevPageBtn`、`#pagerIndicator.pager-indicator`、`#nextPageBtn`
- 画布与状态：`#previewViewport.preview-viewport`（含 `.hide-printable` 修饰类）、`#previewEmpty.preview-state`、`#previewError.preview-state`（`#previewErrorText.preview-error-msg`、`#retryPreviewBtn`）、`#previewPages.preview-pages`（含 `.multi-grid` 修饰类）、`.preview-page-card`、`.preview-sheet`、`.printable-box`、`.preview-page-caption`、`#previewLoading.preview-loading`（`.spinner`）、`#previewLegend.preview-legend`
- 放大 Lightbox：`#lightboxModal.modal.lightbox-modal`、`.lightbox-topbar`、`#lightboxTitle.lightbox-title`、`.lightbox-controls`（`#lightboxZoomOutBtn` / `#lightboxZoomResetBtn` / `#lightboxZoomInBtn` / `#lightboxCloseBtn`）、`#lightboxStage.lightbox-stage`、`#lightboxPrevBtn.lightbox-nav.lightbox-prev`、`#lightboxSheetWrap.lightbox-sheet-wrap`、`.lightbox-sheet`、`#lightboxNextBtn.lightbox-nav.lightbox-next`

**视觉约定**：
- 画布背景使用 `var(--bg-canvas)` + `var(--bg-canvas-dot)` 细点阵网格；纸张本体保持纯白 `#ffffff`，阴影使用 `var(--sheet-shadow)` / 悬停 `var(--sheet-shadow-hover)`，可打印虚线框使用 `var(--printable-stroke)`。
- Lightbox 背景使用 `var(--backdrop-strong)`，内部按钮对齐 `.btn-dark` 玻璃态，确保暗/亮系统模式下预览白纸与边框对比清晰。
- 桌面端（`≥920px`）保持 `.main-stage .preview-card` 与 `.preview-viewport` 在右栏内的自适应高度与滚动不溢出；移动端（`390px`）确保工具栏换行整齐、不触发横向滚动条。
