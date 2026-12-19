# WinPrint

**WinPrint is a self-hosted print server for Windows.** It lets phones, Macs and other devices on your LAN print through the Windows printer drivers already installed on one PC — upload photos or PDFs in the browser, or use AirPrint / IPP Everywhere discovery. It also includes a label editor with built-in templates and a small printing API.

WinPrint 是一个跑在你家里/办公室 **Windows 机器**上的局域网打印服务：手机、Mac、平板用浏览器上传照片或 PDF 选参数打印，或者通过 AirPrint / IPP 网关像用原生打印机一样发现它；再附一个标签编辑器（文字/条码/二维码/图片/线框）、67 个家庭场景内置模板（含花边、警示图标与「安全警示」分类）和一套给脚本用的打印 API。服务端**不需要为每台客户端装驱动**——所有打印都走 Windows 上装好的驱动。

![手机打印、模板库和标签编辑器](docs/images/mobile-overview.png)

## 为什么做

- **Mac / Android 用不了 Windows 驱动。** 很多打印机（特别是 Epson 的 A3 喷墨、带无边距/照片纸/特殊纸盒的机器）在 Windows 上驱动最全，到了 Mac / Android 只剩通用 PPD 或干脆没有。WinPrint 让这些设备通过网页借用 Windows 驱动：纸张、纸盒、双面、彩色、分辨率、驱动私有选项都在服务端按 DEVMODE 设置。
- **iOS 不认 SMB 共享，也不让装驱动。** 只共享 Windows 队列，iPhone 依然找不到；WinPrint 用 IPP + DNS-SD 把队列广播成 AirPrint / IPP Everywhere 打印机。
- **顺手把驱动对话框搬进浏览器。** 网页里点「在驱动对话框中设置…」，就能看到并操作 Windows 上那个驱动自带的弹窗（Epson 墨水监视器也算），把结果存成预设，下次直接用。
- **标签机也要能用。** 热敏标签机、色带机在手机上几乎没法排版；内置标签编辑器按毫米坐标排版，服务端渲染，打印时按设备 DPI 生成条码/二维码。

## 功能一览

- **照片 / PDF 上传与预览**：JPG / PNG / WEBP / HEIC / TIFF / BMP / GIF / PDF，按 EXIF 方向转正；预览就是最终排版（预览与打印共用同一套排版代码）。
- **基础打印参数**：纸张、纸盒、介质类型、方向、双面（长边/短边）、彩色/黑白、份数、逐份、页码、适应/铺满/原尺寸、边距、对齐、DPI。
- **驱动高级设置（PrintTicket）**：从驱动读取 `PrintCapabilities`，自动生成「无边距、质量/省墨、ICM、装订边、多合一…」等面板；驱动改写的值会在 `adjustments` 里回显。
- **远程驱动对话框**：在浏览器里操作 Windows 驱动自己的对话框（点击、拖动、文字、滚轮、常用按键），保存/改名/删除预设，设为默认。
- **AirPrint / IPP Everywhere 网关**：每台打印机一条稳定 IPP 队列，DNS-SD 广播主服务与 `_universal` / `_print` 子类型；`windows` / `upstream` 两种 relay 模式，支持向原生 IPP 设备透传 PDF / JPEG / URF / PWG Raster。
- **标签编辑器与内置模板**：文字、条码（Code128 / EAN-13 / EAN-8 / UPC-A / Code39 / ITF）、二维码、图片、矩形、直线，以及**花边 / 警示纹**和**警示图标**；按毫米坐标、网格吸附、图层。**67 个**家庭场景内置模板，按分类浏览：安全警示（14）、食品（10）、厨房（4）、冰箱（7）、药品（5）、收纳（6）、衣物（1）、家电（4）、线材（2）、文件（2）、绿植宠物（4）、儿童（3）、通用（5），其中不少模板另有「可爱版」（花边边框、胶囊徽章）。
- **警示 / 安全元素**：`frame` 花边（扇贝、圆点、缝线、波浪、爱心、星星、小花、票券、双线圆角，以及 45° 警示斜纹 `hazard` / 折线 `chevron`；`size_mm ≥ 短边/2` 时变成整块警示条）；`icon` 图标选择器（一般警示、禁止、储运、GHS、危险品运输分组，点击即插入，图标库见下方说明）。
- **打印 API**：`/api/v1/` 稳定接口（OpenAPI 文档、离线 `web/api.html`），支持一次性上传+打印、标签批量打印、`Idempotency-Key` 幂等重试、作业查询/取消。
- **手机 App 式界面**：PWA manifest + 添加到主屏，手机全屏无地址栏，拖拽上传，iOS/Android 主题色自适应。

## 截图

**文档预览与打印设置**

![桌面打印和预览](docs/images/desktop-print.png)

![驱动高级设置](docs/images/desktop-advanced.png)

**标签编辑与模板库**

![桌面标签编辑器（暗色）](docs/images/desktop-label-editor.png)

**图标选择器（GHS 多选 + 信号词）与安全警示模板**

![图标选择器](docs/images/desktop-icon-picker.png)

![安全警示模板](docs/images/templates-safety.png)

<img src="docs/images/mobile-print.png" alt="手机打印预览" width="220"> <img src="docs/images/mobile-templates-printers.png" alt="选择标签打印机" width="220"> <img src="docs/images/mobile-templates.png" alt="手机模板库" width="220"> <img src="docs/images/mobile-label-editor.png" alt="手机标签编辑器" width="220">

![67 个内置标签模板](docs/images/templates-overview.png)

**打印 API**

![API 文档](docs/images/api-docs.png)

## 快速开始

**Windows（推荐，本机装好打印机驱动后）**

1. 用日常打印账户把需要的打印机驱动装好，能打印测试页。
2. 把项目放到账户可读写的固定目录（例如 `C:\Users\<你>\winprint-web`），在**提升权限的 PowerShell** 里：

   ```powershell
   powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File .\scripts\install.ps1
   ```

   脚本会：找 Python 3.11+（没有就下载 python.org 的 3.14 完整包并校验 SHA-256）、建 `.venv`、装依赖、注册 `AtLogOn` 计划任务（`pythonw.exe` 无窗口）、放行防火墙（TCP Web，启用 IPP 时加 TCP IPP 和 UDP 5353）。
3. 在主机打开 `http://localhost:8000/`；同一局域网的设备访问 `http://<这台机器>:8000/`。手机浏览器里「添加到主屏」即可像 App 一样全屏使用。

详见 [docs/INSTALL.md](docs/INSTALL.md)。

**手动运行**

```powershell
.\.venv\Scripts\python.exe -m server.app
# 或（Linux / macOS）
WINPRINT_BACKEND=mock python3 -m server.app
```

单进程运行，不要开多 worker。

**mock 模式（Linux / macOS 开发，不需要 Windows）**

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
WINPRINT_BACKEND=mock .venv/bin/python -m server.app          # http://127.0.0.1:8000/
WINPRINT_BACKEND=mock .venv/bin/python -m pytest tests -q     # 全部测试
```

mock 后端有两台假打印机（`Mock Color Duplex` / `Mock Mono`），"打印"就是把每页渲染成 PNG 存到数据目录 `out/<job_id>/`。

## 文档

| 文档 | 内容 |
|---|---|
| [docs/INSTALL.md](docs/INSTALL.md) | Windows 安装、升级、卸载、自启动、防火墙、日志 |
| [docs/CONFIG.md](docs/CONFIG.md) | 全部环境变量（默认值、类型、说明） |
| [docs/AIRPRINT.md](docs/AIRPRINT.md) | AirPrint / IPP 网关原理、relay 模式、DNS-SD、跨 VLAN 的 mDNS 网关思路 |
| [docs/LABELS.md](docs/LABELS.md) | 标签编辑器用法、模板 JSON、按自己的耗材加内置模板、条码可扫性与边距实测 |
| [docs/USB-PRINT-SERVER.md](docs/USB-PRINT-SERVER.md) | 用树莓派（p910nd / CUPS）把 USB 打印机共享给 Windows |
| [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) | 目录结构、mock、测试、前端无构建约定、生成 `api.html` |
| [API.md](API.md) / [web/api.html](web/api.html) | 对外打印 API。`api.html` 可直接在浏览器打开，或用已部署服务的 `/api.html` |
| [DESIGN.md](DESIGN.md) | 设计与接口约定（权威） |
| [server/labels/builtin/README.md](server/labels/builtin/README.md) | 内置标签模板的格式与版式约束 |

### 标签编辑器里的花边与图标

- **图标选择器**：左侧「添加元素 → 图标」打开，按「警示 / 禁止 / 储运 / GHS / 危险品运输」分组浏览，点击缩略图直接插入到画布中央；选中图标后可随时换成别的图案。热敏 / 色带机上图标自动切到白底线稿或黑框版。
- **禁止组合**：在「禁止」分组里点「禁止吸烟 / 禁止钓鱼 / 禁止触摸…」，会自动插入「内图 + 禁止圈斜杠」两个元素并**对齐成组**，拖动其中一个另一个跟随；也可以先放单个图案，再叠一个「禁止圈」。
- **GHS 多选 + 信号词**：GHS 分组支持多选（按点选顺序编号），一键把 2–3 个象形图等距排成 1–2 行，尺寸按标签宽度自适应；同一栏可以快捷插入「危险」「警告」信号词。彩色机出红框版，热敏机出黑框版。
- **警示条快捷按钮**：点「花边」后，左侧「警示条」一行有「黄黑 / 红白」两个快捷按钮，在标签底部插入整块斜纹条（热敏机自动黑白），再拖动 / 缩放即可。
- **图标来源**：GHS 象形图来自 UNECE 公有领域图形，危险品运输（`dg-*`）来自 Wikimedia Commons 的公有领域文件；`lithium-battery` 与一般警示图标由本项目程序绘制。逐个来源与许可见 [`server/labels/icons/README.md`](server/labels/icons/README.md)。
- **仅作家庭标识**：`ghs-chemical-100x100`、`lithium-un3481-100x100`、`dg-class9-100x100` 等 GHS / 锂电池模板只是家用示意（黑白打印），正式化学品标签须按 **GB 30000** 核对，运输标记须按 **IATA** 与承运人要求核对。

## 已知限制

- PDF 与照片按位图打印，栅格化最高 600 DPI；图片只读首帧；加密 PDF 需先解锁。
- 作业历史在内存中（约 5000 条），重启后丢失；`job_availability` 只是"还能否查询"，不代表物理出纸。
- 服务以登录用户身份运行（网络打印机连接是"按用户"的），**不要**用 LocalSystem 服务。
- 默认 HTTP 传输适用于可信局域网；需要外网访问请自行加 HTTPS 反代（见 `WINPRINT_DRIVER_UI_ORIGIN`）。
- 标签可扫性、边距、双面背面坐标等依赖具体驱动与设备，需在实机验证（见 [docs/LABELS.md](docs/LABELS.md)）。

更多细节与验证清单见 [DESIGN.md](DESIGN.md) 与 [docs/](docs/)。

## 许可证

[MIT](LICENSE) © 2026 magicbear