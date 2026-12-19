# winprint-web — 设计与接口约定（权威）

在一台 **Windows** 机器上常驻的 Web 打印服务：Mac / Android 浏览器上传照片或 PDF，选服务器上已装驱动的打印机，
设纸张/方向/纸盒/双面/彩色/份数/页码/缩放，看打印预览，再实际打印。手机端不需要任何驱动。

## 1. 技术栈

- 后端：Python 3.11+，FastAPI + uvicorn，单进程。
- Windows 打印：`pywin32`（`win32print` / `win32ui` / `win32con`），Pillow（`ImageWin.Dib` 贴图到打印机 DC）。
- 文档渲染：`pypdfium2`（PDF → 位图），Pillow + `pillow-heif`（JPG/PNG/WEBP/HEIC/TIFF，按 EXIF 方向转正）。
- 前端：**不需要构建**的静态页面（原生 HTML + ES modules + CSS），由后端在 `/` 提供。适配手机（Android Chrome）和 Mac Safari。
- **预览与打印共用同一套排版代码**（`layout.py`），保证所见即所得：预览按打印机报告的物理纸张尺寸和可打印区域偏移出图。

## 2. 目录

```
winprint-web/
  DESIGN.md            本文件（接口约定）
  README.md            项目简介、快速开始
  docs/                安装、配置、AirPrint、标签、USB 共享、开发等文档
  requirements.txt
  server/
    app.py             FastAPI 路由、静态文件、鉴权
    config.py          配置（监听地址、端口、访问口令、上传目录、大小上限）
    documents.py       上传文件识别、页数、按页渲染为 PIL.Image
    layout.py          纯函数：页面图 + 纸张几何 + 设置 → 放置矩形（fit/fill/actual、边距、自动方向）
    backends/
      base.py          PrinterBackend 抽象
      win32.py         真实 Windows 实现（只在 Windows 上 import）
      mock.py          假打印机（Linux/Mac 开发与测试用），“打印”=把每页渲染成 PNG 存到 out 目录
    jobs.py            作业记录 + 查询打印队列
  web/                 前端静态文件（index.html、app.js、style.css）
  tests/               pytest，基于 mock 后端，Linux 上可跑
  scripts/install.ps1  Windows 安装（venv、依赖、注册开机自启任务、放行防火墙端口）
```

后端由 `WINPRINT_BACKEND=win32|mock` 选择，默认：Windows 上 win32，其他系统 mock。

## 3. HTTP 接口（前后端都按这里实现）

所有接口前缀 `/api`。若配置了口令，除 `POST /api/login` 和静态文件外都要会话 cookie；未登录返回 401，前端弹出口令框。

### 3.1 `POST /api/login`  `{ "password": "..." }` → `{ "ok": true }`（设置 cookie）

### 3.2 `GET /api/printers`
```json
[{ "name": "HP LaserJet M404", "default": true, "status": "ready", "location": "", "comment": "", "jobs": 0 }]
```
`status`：`ready | paused | offline | error | busy | unknown`。

### 3.3 `GET /api/printers/{name}/capabilities`
```json
{
  "papers": [{ "id": 9, "name": "A4", "width_mm": 210.0, "height_mm": 297.0 }],
  "bins":   [{ "id": 7, "name": "自动选择" }],
  "duplex": true,
  "color": true,
  "resolutions": [[600, 600], [300, 300]],
  "max_copies": 999,
  "media_types": [{ "id": 1, "name": "普通纸" }],
  "defaults": { "paper_id": 9, "bin_id": 7, "orientation": "portrait", "duplex": "none",
                "color": "color", "dpi": 600, "media_type_id": null }
}
```
`id` 是驱动的 DEVMODE 数值（dmPaperSize / dmDefaultSource / dmMediaType），原样回传给打印接口。

### 3.3.1 `GET /api/printers/{name}/advanced`
返回打印机动态高级设置描述（Windows 队列来自 PrintCapabilities XML，原生 IPP 队列来自上游属性映射；字段结构见 §6.2）：
```json
{
  "source": "printticket",
  "features": [
    {
      "name": "psk:PageBorderless",
      "display_name": "无边距",
      "kind": "boolean",
      "group": null,
      "description": "",
      "parent": null,
      "default": "psk:None",
      "on_value": "psk:Borderless",
      "off_value": "psk:None",
      "options": [
        { "name": "psk:None", "display_name": "关", "constrained": false },
        { "name": "psk:Borderless", "display_name": "开", "constrained": false }
      ]
    }
  ],
  "parameters": [
    {
      "name": "seagull.driver.printer.tsc:JobDarknessLevel",
      "display_name": "暗度等级",
      "kind": "integer",
      "group": "选项",
      "description": "",
      "min": 0,
      "max": 15,
      "step": 1,
      "unit": "microns",
      "default": 7
    }
  ]
}
```

能力与预览几何按打印机缓存 10 分钟。Windows 观察到驱动或端口变化后失效。调用 `GET /api/printers/{name}/capabilities?refresh=1` 可手动清除该队列的能力、纸张几何、IPP 静态属性和上游属性缓存，再返回原有格式的能力对象。队列状态独立查询，打印机状态最多短缓存约 3 秒。

### 3.4 `POST /api/files`（multipart，字段 `file`）
支持 `pdf jpg jpeg png webp heic heif tif tiff bmp gif`，上限默认 100 MB。
```json
{ "file_id": "f_ab12cd", "name": "a.pdf", "kind": "pdf", "pages": 3,
  "page_sizes_mm": [[210.0, 297.0], [210.0, 297.0], [297.0, 210.0]] }
```
图片 `kind: "image"`、`pages: 1`，尺寸按 EXIF 转正后的像素和 DPI（无 DPI 按 300 计）。
`DELETE /api/files/{file_id}` 删除；文件 24 小时后自动清理。

### 3.5 打印设置对象 `settings`（预览与打印共用）
```json
{
  "paper_id": 9,
  "orientation": "auto",          // auto | portrait | landscape（auto=按每页宽高比选）
  "bin_id": 7,                    // 可空 = 驱动默认
  "media_type_id": null,
  "duplex": "none",               // none | long | short
  "color": "color",               // color | mono
  "copies": 1,
  "collate": true,
  "page_ranges": "",              // "" = 全部；"1-3,5"
  "fit": "fit",                   // fit（等比完整放入可打印区）| fill（等比铺满裁切）| actual（原始尺寸）
  "margin_mm": 0,                 // 在可打印区域之外再加的边距
  "align": "center",              // center | top-left
  "dpi": 600,                     // 可空 = 驱动默认；也决定渲染分辨率（上限 600）
  "preset_id": null,              // 可选：驱动预设 ID（字符串或 null），未提供时使用驱动默认
  "advanced": null                // 可选：高级设置覆盖 { "<feature_or_param_name>": <option_or_value> }
}
```

### 3.6 `POST /api/preview`  `{ "file_id", "printer", "settings" }`
```json
{
  "preview_id": "p_9f8e",
  "sheet": { "width_mm": 210.0, "height_mm": 297.0,
             "printable": { "x_mm": 4.2, "y_mm": 4.2, "width_mm": 201.6, "height_mm": 288.6 } },
  "pages": [{ "index": 1, "url": "/api/preview/p_9f8e/1.png", "landscape": false }],
  "adjustments": []
}
```
每张 PNG 是**整张纸**（白底）按 ~110 DPI 渲染，内容已按设置放好，彩色设为 mono 时出灰度图；不可打印区在 PNG 上不画，前端用 `printable` 叠一个虚线框。若 `settings.advanced` 与驱动约束或基础字段发生冲突并被修正，`adjustments` 返回修正项列表（见 §6.3）。

### 3.7 `POST /api/print`  `{ "file_id", "printer", "settings" }` → `{ "job_id": "j_1234", "spool_job_ids": [57], "adjustments": [] }`
### 3.8 `GET /api/jobs` → 最近作业 `[{ "job_id", "file_name", "printer", "status", "pages", "submitted_at", "error" }]`
`status`：`spooling | printing | done | error | cancelled`（Windows 上从 `EnumJobs` 刷新）。
`DELETE /api/jobs/{job_id}` 取消。

错误统一 `{ "detail": "中文可读信息" }` + 4xx/5xx。

## 4. Windows 打印实现要点（backends/win32.py）

- 打印机列表 `EnumPrinters(PRINTER_ENUM_LOCAL | PRINTER_ENUM_CONNECTIONS, None, 2)`。
- 能力 `DeviceCapabilities(name, port, DC_PAPERS / DC_PAPERNAMES / DC_PAPERSIZE(0.1mm) / DC_BINS / DC_BINNAMES / DC_DUPLEX / DC_COLORDEVICE / DC_ENUMRESOLUTIONS / DC_COPIES / DC_MEDIATYPES / DC_MEDIATYPENAMES)`。
- 打印：`OpenPrinter` → `GetPrinter(h, 2)["pDevMode"]` 复制一份，改 `PaperSize / Orientation / DefaultSource / MediaType / Duplex / Color / Copies / Collate / PrintQuality / YResolution`，置对应 `Fields` 位，`DocumentProperties(..., DM_IN_BUFFER|DM_OUT_BUFFER)` 让驱动校验合并；
  `win32ui.CreateDC()` + `CreatePrinterDC` 不能传 DEVMODE，所以用 `win32gui.CreateDC("WINSPOOL", name, devmode)` 直接用 `win32print` 的 HDC 接口启动文档和页面，并用 `win32gui.DeleteDC` 释放。
- 几何来自 `GetDeviceCaps`：`PHYSICALWIDTH/HEIGHT`、`PHYSICALOFFSETX/Y`、`HORZRES/VERTRES`、`LOGPIXELSX/Y`。预览时也用带合并后 DEVMODE 的 `CreateDC` 查询同样的几何，不调用 `StartDoc`。pywin32 未提供直接接受 PyDEVMODE 的 `CreateIC` 封装。
- 每页：`documents.render_page(page, dpi)` → `layout.place(...)` → `ImageWin.Dib(img).draw(hdc, rect)`；`StartDoc / StartPage / EndPage / EndDoc`。
- 份数与逐份：驱动支持则交给 DEVMODE，否则按物理双面纸组织软件份数。双面混合方向以首个所选页确定物理方向，其他方向在相应页面旋转，从同一个 spool 作业按顺序输出。驱动不支持双面时报错。
- 服务以**登录用户**身份运行（计划任务“登录时启动”），不要用 LocalSystem 服务：网络打印机连接是按用户的，SYSTEM 看不到。

## 5. AirPrint / IPP

### 5.1 监听与发现

- Windows 上每台选中的打印机对应一条稳定队列 `ipp://host:8631/ipp/print/<slug>`。slug 由队列名与短哈希组成；UUID 由主机身份与队列名派生。Web 的 §3 继续使用原端口。两套监听由同一 Uvicorn 进程驱动，分别路由到 Web 和 IPP ASGI 应用，共享打印后台和作业记录。
- `WINPRINT_IPP_ENABLED` 默认关闭；`WINPRINT_IPP_PORT` 默认 8631；`WINPRINT_IPP_SUFFIX` 默认 ` (winprint-web)`；`WINPRINT_IPP_PRINTERS` 是精确打印机名称的 JSON 数组，未配置时暴露实体队列，默认排除 Fax、OneNote、Microsoft XPS 和 Print to PDF 等虚拟打印机。可用 `WINPRINT_IPP_ADDRESS` 指定本机 IPv4 接口地址，留空则监听 `0.0.0.0`。Web 口令只用于 Web API，系统打印使用独立的无认证 LAN IPP 端口。
- DNS-SD 的主服务为 `_ipp._tcp.local.`，两个子类型为 `_universal._sub._ipp._tcp.local.` 与 `_print._sub._ipp._tcp.local.`，指向同一个规范服务实例。TXT 含 txtvers、qtotal、rp、ty、adminurl、note、product、pdl、URF、Color、Duplex、kind、PaperMax、priority、UUID。仅广播 HTTP IPP，不写 TLS、_ipps 或 mopria-certified。
- 主机可能没有 Apple Bonjour 或 dnssd.dll，UDP 5353 也可能被其它 mDNS 进程（如 Dante 的 mDNSResponder）占用。安装脚本不安装 Bonjour。Windows 按 System32、Bonjour 安装目录、Audinate Shared Files 查找能加载的 dnssd.dll，也可显式指定 DLL 路径。可用时用 `DNSServiceRegister` 和指定接口的独立 A 记录。否则用 python-zeroconf，每个接口在 IPv4 上单独加入组播并指定发包接口，每条服务的 SRV 主机名只带该接口的 A 记录。
- python-zeroconf 在 Windows 和其他平台均在 bind 前设置 `SO_REUSEADDR`。同一接口加入同一组播组的可共享套接字可共同接收组播并发包，现有进程若用独占绑定，或不同账户的先绑定进程使用未启用共享的通配套接字，Winsock 可能拒绝复用。已在 Linux 回环验证共享 UDP 5353 后仍能查询和解析。Windows 上与其它 mDNS 进程共用 5353 的实际收发仍待现场验证。失败会记日志，手工 IPP URI 仍可用。见 [Winsock 端口复用规则](https://learn.microsoft.com/en-us/windows/win32/winsock/using-so-reuseaddr-and-so-exclusiveaddruse)。
- 未配置 `WINPRINT_MDNS_INTERFACES` 时，使用具体的 IPP 监听 IPv4 地址，或探测默认路由的出接口。多网卡主机可显式提供 IPv4 地址数组，空数组关闭广播。网卡地址不可用时跳过，不加入其它网卡。监听分别用 `WINPRINT_HOST`、`WINPRINT_IPP_ADDRESS`，通配地址可监听全部接口。用 `WINPRINT_ADVERTISE_HOST` 可覆盖 IPP URI 中的对外主机名或 IP。安装脚本在所有防火墙配置文件中放行 Web TCP、启用时的 IPP TCP 和 UDP 5353，远端默认 `LocalSubnet`，可用 `WINPRINT_FIREWALL_REMOTE_ADDRESS` 设为受信网段。

### 5.2 协议与属性

- 使用纯 Python 实现 RFC 8010 编解码（多值、collection 和组标签），按 RFC 8011 实现 Get-Printer-Attributes、Validate-Job、Print-Job、Create-Job、Send-Document、Get-Jobs、Get-Job-Attributes、Cancel-Job、Cancel-My-Jobs、Close-Job 和 Identify-Printer（无物理动作）。pyipp 面向客户端，通用 ippserver 示例仍需补齐 collection、作业生命周期及 Windows 接入，因此不作为运行时依赖。宣告 IPP 1.1/2.0，支持客户端指定 requested-attributes 与格式；IPP 状态封装在 application/ipp 内；gzip/deflate 文档按上传限制解压。
- 能力从后台查询。公布 URI、格式、URF 与 PWG 光栅类型及 DPI、纸张与边距、media-col 数据库/ready、纸盒、色彩、双面、份数、方向、分辨率、质量、缩放、作业属性。标准尺寸使用 PWG 自描述关键词；驱动专用表单保留原 ID 并用 `custom_<name>_<w>x<h>mm`。驱动返回有效的 DC_MINEXTENT/DC_MAXEXTENT 时通过 media-size-supported 上的范围公布自定义宽长；media-col 尺寸匹配已有表单时使用表单 ID，否则按范围校验并以 dmPaperWidth/dmPaperLength 合并 DEVMODE。
- Print-Job 提交单文档；Create-Job 建立等待文档的作业。此网关每个 IPP job 接受一份文档，公布 multiple-document-jobs-supported=false。Send-Document 可带文档直接标记 last-document=true，也可先用 false 暂存到磁盘，再用空的 last-document=true 或 Close-Job 正式提交。网关接收 none、gzip 与 deflate，解压后直送上游时明确声明 compression=none。提交异常记录 traceback，作业置为 aborted 并公开 job-state-message。IPP 作业与 Web 共用 spool 提交流程和记录。Web 列表通过现有 file_name 的 `[airprint/ipp]` 前缀展示来源。协议层作业编号与 Windows spool ID 独立，等待文档 240 秒后终止，记录最多保留 24 小时。可重试的 Send-Document 请求错误保留已暂存文档；暂存文件位于数据目录，含正在写入的全局预算为单个上传上限的四倍。

### 5.3 文档转换

- PDF/JPEG 使用 documents.py。Apple Raster (URF) 及 PWG Raster 使用逐页的纯 Python PackBits 解码，支持公布的 sGray 8 位、sRGB 24 位及 PWG black_1。对尺寸、页数、请求体及光栅解压量设置上限。光栅页以临时 PNG 保存，提交完毕立即清理。光栅数据已经是客户端排好的物理纸面，按物理原点放置并裁到设备可打印区，避免再次缩放；PDF/JPEG 使用正常排版。
- 将 media/media-col、media-source、sides、print-color-mode、copies、page-ranges、print-scaling、orientation-requested、printer-resolution 及可映射的 print-quality 转为既有排版设置。驱动报告的有效打印区域用于实际绘制，标签尺寸与卷纸长度由选中的表单或自定义宽长决定。多页间自动换卷或逐页选择不同纸盒目前不支持。
- 规范参考 [RFC 8010](https://www.rfc-editor.org/rfc/rfc8010)、[RFC 8011](https://www.rfc-editor.org/rfc/rfc8011)、[IPP Everywhere 1.1](https://ftp.pwg.org/pub/pwg/candidates/cs-ippeve11-20200515-5100.14.pdf)、[PWG Raster](https://ftp.pwg.org/pub/pwg/candidates/cs-ippraster10-20120420-5102.4.pdf) 和 [CUPS Raster 流实现](https://sources.debian.org/src/cups/2.3.3op2-3%2Bdeb11u8/cups/raster-stream.c)。

### 5.4 首选队列与原生 IPP 透传

- `WINPRINT_PREFERRED_PRINTER` 默认按名称子串匹配 `L15160`（再按驱动名、型号）；匹配队列在 Web 列表置首并标记为默认，发现时优先注册且以较低 TXT priority 广播。系统打印界面最终的排序由客户端决定。
- `WINPRINT_IPP_UPSTREAMS` 是队列名到 `ipp://host:port/path` 或 `ipps://host:port/path` 的 JSON 对象，例如 `{"文档打印机":"ipp://printer.example:631/ipp/print"}`。上游设备也可同时提供 Windows 端的 RAW 9100 队列（网关透传走原生 IPP，Windows 队列走 RAW）。组播不跨网段时，客户端用网关手工 URI。未配置上游的队列仍由 Windows 驱动输出。
- `WINPRINT_IPP_RELAY_MODE` 默认 `windows`，系统打印经已安装的 Windows 队列。设为 `upstream` 后，已配置且可用的上游接收系统作业；上游初始化失败时继续公布可用的本地队列。已接受的作业保持原提交路径，避免故障时重复出纸。该选项独立于 Web 的 ` (IPP)` 队列。网关从已配置上游查询属性，保留纸张、URF、分辨率及双面能力，改写地址、身份和操作集合以指向本地网关。上游支持时将 PDF、JPEG、URF、PWG Raster 文档字节及作业模板直接转发。上游缺少 PDF 时使用本地排版生成 PWG Raster，以条带方式写出光栅，横向内容旋转到物理进纸坐标，并将已应用的页码、缩放和方向从转发模板中移除。上游作业 ID 供共享记录轮询和取消；客户端提交的 URL 不用于建立上游连接。系统打印查询中省略仅供参考的 `printer-state-reasons` 的 `-report` 项，保留警告与错误原因；若过滤后无原因则返回 `none`。
- Web 打印机列表新增配置队列的 ` (IPP)` 选项，原 Windows 队列仍可选。Web IPP 选项的预览和打印使用本地共用排版和上游纸张几何；提交使用 PWG Raster 或已排版的 PDF。来自系统打印的原始光栅优先透传，保留设备的背面坐标和逐页纸张描述。

## 6. 高级驱动设置（PrintTicket 动态面板）

### 6.1 目标与分层架构

让 Web 端能修改打印机驱动对话框里的扩展与厂商私有设置（如喷墨文档机的无边距、质量/省墨、ICM、装订边、多合一、红眼修正，以及热敏标签机的暗度、打印速度、混色、镜像、负片、偏移等），无需为每种驱动写死界面。

- **Windows 队列**（`server/backends/printticket.py` + `win32.py`）：通过 `ctypes` 调用 `prntvpt.dll`（`PTOpenProvider` / `PTGetPrintCapabilities` / `PTMergeAndValidatePrintTicket` / `PTConvertDevModeToPrintTicket` / `PTConvertPrintTicketToDevMode` / `PTCloseProvider`，流使用 `ole32.CreateStreamOnHGlobal`）读取 `PrintCapabilities` XML 与默认 `PrintTicket` XML。
- **原生 IPP 队列**（`server/ipp/upstream.py`）：将上游 `Get-Printer-Attributes` 中的 `print-quality`、无边距（`media-*-margin-supported` 含 `0` 时将 `media-col` 边距置 `0`）、`media-type`、`media-source`、`print-content-optimize`、`print-rendering-intent` 映射为同一套高级设置描述格式。
- **能力缓存**：按打印机缓存解析结果（与现有 capabilities 缓存同策略，默认 60 秒 TTL）。

### 6.2 能力描述与过滤约定

`GET /api/printers/{name}/advanced` 返回 `{ "source": "printticket" | "ipp" | "mock" | "none", "features": [...], "parameters": [...] }`：

- **Feature**：保留所有具备 ≥2 个选项（或包含有效子 Feature）的 `psf:Feature`（含厂商私有 namespace），解析 `psk:DisplayName`、可选 `DisplayGroup`/`DisplayDescription`、嵌套子 `Feature`（`parent` 字段）及无 `name` 仅靠 `psf:ScoredProperty` 区分的选项（如 `JobNUpAllDocumentsContiguously`，合成稳定键 `scored:...`）。对仅含两项开/关语义的 Feature（如 `Off/On`、`None/Borderless`、`OptNo/OptYes`、`CheckBox`）标注 `kind: "boolean"` 与 `on_value`/`off_value`，其余标注 `kind: "select"`。默认值从 `DefaultPrintTicket` 读取。
- **ParameterDef**：解析 `psf:ParameterDef` 的 `DataType`（`integer` / `decimal` / `string`）、`MinValue`、`MaxValue`、`Multiple`（`step`）、`UnitType` 与 `DefaultValue`。
- **过滤项**：跳过驱动内部二进制快照（`PageDevmodeSnapshot`、`UnitType=base64`）、无显示名且无有效选项的内部元数据（如 `bpe:*`）、以及已由基础设置直接控制的重复标准项（`PageMediaSize*`、`PageOrientation`、`JobDuplex*`/`DocumentDuplex`、`PageOutputColor`、`JobCopiesAllDocuments`、`DocumentCollate`/`JobCollateAllDocuments`、`PageInputBin`/`JobInputBin`/`DocumentInputBin`、`PageMediaType`）。`PageResolution` 在包含质量型命名选项（如省墨/普通/优质）且选项数 >1 时保留。

### 6.3 DEVMODE 叠加顺序与冲突回显

预览和打印合成 DEVMODE 时必须严格按以下顺序叠加（与驱动预设功能共用）：

1. **基底**：若提供 `settings.preset_id`，以该预设对应的 DEVMODE 为基底；否则使用打印机当前默认 DEVMODE。
2. **叠加 PrintTicket 高级项**：仅当 `settings.advanced` 非空时，将基底 DEVMODE 经 `PTConvertDevModeToPrintTicket` 转为 base ticket，以 `settings.advanced` 中明确修改的项构造 delta ticket，调用 `PTMergeAndValidatePrintTicket` 得到合并校验后的 ticket，再经 `PTConvertPrintTicketToDevMode` 转回 DEVMODE。
3. **叠加基础字段**：最后将现有基础字段（纸张、方向、纸盒、介质、双面、彩色、份数、逐份、DPI）写入 DEVMODE 并经 `DocumentProperties` 合并校验；基础字段优先于高级项。

当 `settings.advanced` 省略或为 `null`/空对象时跳过第 2 步，行为与原有逻辑完全一致。

冲突回显：对比请求的 `settings.advanced` 与 `PTMergeAndValidatePrintTicket`（以及基础字段覆盖）后的实际生效值，若某项被驱动改回或调整，在 `POST /api/preview` 和 `POST /api/print` 响应的 `adjustments` 数组中返回：
```json
{
  "name": "psk:PageBorderless",
  "display_name": "无边距",
  "requested": "psk:Borderless",
  "requested_display": "开",
  "actual": "psk:None",
  "actual_display": "关",
  "reason": "驱动因约束自动调整"
}
```
前端收到非空 `adjustments` 时高亮对应控件并展示修正说明。

- 上游 `ipp://` 收到 HTTP 426 后对同一端点重试直接 TLS，必要时使用 HTTP OPTIONS 协商 RFC 2817 Upgrade。显式 `ipps://` 从第一连接就使用 TLS。默认支持局域网自签证书，可用 `WINPRINT_IPP_UPSTREAM_VERIFY=1` 强制验证。初始化失败时若同名 Windows 队列可用，立即用该队列的能力广播。后台每十秒尝试恢复，成功后沿用原 URI 和优先级重发 DNS-SD 公告，并让新作业走透传。已创建的作业继续使用创建时的后台。

## 7. 远程 Windows 驱动对话框与预设

- Windows 登录任务使用当前交互桌面。专用线程创建 owner 窗口并调用带 `DM_IN_PROMPT` 的 `DocumentPropertiesW`。按窗口 Z 序跟踪对话框线程、owner 链、同进程的新窗口、会话新建的子进程窗口和可识别的模态弹窗。用 Toolhelp 进程快照核对启动关系。独立 Epson 墨量窗口需要同时匹配新窗口、禁用的驱动窗口、前景、队列标题和进程名。输入和关闭请求重新核对窗口、线程与进程。服务全局同一时刻只打开一个会话。Web 口令可选。WebSocket 始终检查同源 Origin，配置口令时也检查会话 cookie。15 秒内未连上 WebSocket、断开连接或空闲五分钟时请求关闭。取消按可操作的顶层窗口逐层发送关闭或取消消息。驱动线程未响应时保留占用，直到线程退出。通过 HTTPS 反代时，可用 `WINPRINT_DRIVER_UI_ORIGIN` 配置精确的外部源。
- `POST /api/driver-ui` 接收 `{printer,name,base_preset_id?}`，返回 `{session_id,desktop_state}`（`unlocked`、`locked` 或 `unknown`）。浏览器连接 `/api/driver-ui/{session_id}/ws`，接收窗口列表与需更新的 JPEG 帧。输入为归一化窗口坐标和有限的点击、拖动、文字、常用按键、滚轮事件。服务端根据最新窗口清单计算坐标，丢弃越界、失效窗口和与会话无关的输入。跨进程只发可安全封送的标量消息。需要发送本地指针的操作使用鼠标或文字输入回退。优先按标准控件类别使用语义消息，覆盖按钮通知、下拉选择、编辑替换、选项卡和滚动。厂商控件需要真实输入时，先尝试激活目标窗口及临时连接线程输入队列，仅在解锁桌面、窗口确认为前景且鼠标命中仍属同一驱动会话后使用 SendInput。后台输入不可用时，WebSocket `notice` 消息向浏览器说明原因。抓图使用同一 DPI 坐标体系中的 PrintWindow，仅采集驱动会话窗口。
- 驱动确定后保存原始 DEVMODE（含私有字节），取消或超时不保存。预设按打印机名散列建目录，保存 JSON 与 .devmode，按打印机和驱动标识、版本核验；不接受客户端上传的 DEVMODE。接口 `GET /api/driver-presets?printer=...`、`PATCH /api/driver-presets/{id}?printer=...`（name 或 is_default）、`DELETE /api/driver-presets/{id}?printer=...`。打开时可选预设为基底，保存为一条新预设。
- Web 预览及打印的 `settings.preset_id` 为空时可使用有效的服务器默认预设。显式选择的预设失效时拒绝该请求。合并顺序为驱动默认或预设 → §6 PrintTicket 高级项 → 基础字段 → 驱动校验。预览与实际提交使用这条合并路径，几何缓存区分驱动预设内容。驱动预设仅作用于 Windows 队列及开发 mock。
- 可关联的外部程序按进程名过滤，只在窗口清单显示进程名和标题，不抓画面。WebSocket 的 `close_external` 只能关闭清单中对应的外部窗口。`close_popup` 用于关闭最上层可操作的相关弹窗。既有浏览器单独打开一个新标签页时没有可关联的新顶层窗口。锁屏能否绘制并响应消息取决于驱动和桌面状态，某些驱动需要解锁。无有效交互会话、需要前台键鼠或另进程窗口的驱动不保证可远程操作。

## 8. 标签编辑器与打印 API（约定，前后端按此实现）

目标：在网页里快速做一张标签（文字、条码、二维码、图片、线框），选标签机和标签尺寸后一键打印；同一套模板与渲染也通过稳定的 HTTP API 提供给脚本/其它系统调用。

### 8.1 标签模板 JSON（`label`）
```json
{
  "version": 1,
  "name": "货架标签",
  "width_mm": 50, "height_mm": 30,
  "dpi": 300,
  "background": "#ffffff",
  "elements": [
    {"id": "e1", "type": "text", "x_mm": 2, "y_mm": 2, "w_mm": 46, "h_mm": 8,
     "text": "{{name}}", "font_size_pt": 14, "bold": true, "italic": false,
     "align": "left|center|right", "valign": "top|middle|bottom", "color": "#000000",
     "font": "sans|serif|mono", "wrap": true, "shrink_to_fit": true, "rotate": 0},
    {"id": "e2", "type": "barcode", "x_mm": 2, "y_mm": 12, "w_mm": 46, "h_mm": 10,
     "symbology": "code128|ean13|ean8|upca|code39|itf", "data": "{{sku}}", "show_text": true, "rotate": 0},
    {"id": "e3", "type": "qrcode", "x_mm": 36, "y_mm": 16, "w_mm": 12, "h_mm": 12,
     "data": "https://example.com/{{sku}}", "ecc": "L|M|Q|H", "rotate": 0},
    {"id": "e4", "type": "image", "x_mm": 0, "y_mm": 0, "w_mm": 10, "h_mm": 10,
     "src": "data:image/png;base64,... 或 file_id（来自 POST /api/files）", "fit": "contain|cover|stretch", "rotate": 0},
    {"id": "e5", "type": "rect", "x_mm": 0.5, "y_mm": 0.5, "w_mm": 49, "h_mm": 29,
     "stroke_mm": 0.3, "stroke": "#000000", "fill": null, "radius_mm": 1, "rotate": 0},
    {"id": "e6", "type": "line", "x_mm": 2, "y_mm": 11, "x2_mm": 48, "y2_mm": 11, "stroke_mm": 0.3, "stroke": "#000000"}
  ]
}
```
- 坐标原点为标签左上角，单位毫米；`rotate` 只允许 0/90/180/270。
- 文本中的 `{{变量}}` 在渲染时用 `variables` 替换；未提供的变量保持原样并在响应 `warnings` 中列出。
- 花边元素 `{"id":"border","type":"frame","x_mm":3,"y_mm":3,"w_mm":44,"h_mm":24,"pattern":"scallop","size_mm":3,"stroke_mm":0.4,"radius_mm":0,"color":"#000000","rotate":0}`：`pattern` 为 `scallop`、`dots`、`stitch`、`wave`、`hearts`、`stars`、`flowers`、`ticket` 或 `double-round`；`size_mm` 为 2–8（默认 3），线宽默认 0.4 mm、圆角默认 0、颜色默认黑色。花纹程序绘制在框内，按边长均分并对称闭合；`radius_mm` 用于票券缺角及双圆角框，旋转和可打印区域检查与其他矩形元素一致。设备 DPI 下线宽至少一个像素。
- `frame` 另支持 `hazard`（45°警示斜纹）和 `chevron`（折线纹），`color2` 为间隔色，默认透明；带宽由 `size_mm` 指定，带宽达到短边一半时填满整个框。
- `icon` 元素：`{"id":"sign","type":"icon","name":"warning","x_mm":5,"y_mm":5,"w_mm":20,"h_mm":20,"color":"#000000","fill":null,"rotate":0}`。名称见 `server/labels/builtin/README.md`，包括一般警示、包装标志、GHS、危险品运输及锂电池图标。图形按实体比例居中，设备分辨率和旋转同其他元素；`color` 为前景色，`fill` 为可选底色。GHS 的 `color` 控制菱形边框，红色或黑色分别用于彩色或黑白输出，符号保留黑色。危险品位图的红色部分同样映射到 `color`。图标素材的来源和许可见 `server/labels/icons/README.md`；程序绘制的货机示意不是法规标签。实际使用须自行核对法规、尺寸、颜色与承运人要求，黑白输出不代表合规。
- 条码数据缺少变量时，原样显示占位文本而不生成不可用的条码，并在 `warnings` 中明确提示；提供了无效条码数据则返回错误。
- 渲染在**服务端**用 Pillow 完成（条码 python-barcode 或自写 Code128/EAN 编码，二维码 segno/qrcode），按 `dpi` 出 1-bit/灰度/彩色位图。字体：Windows 用 `C:\Windows\Fonts` 下的微软雅黑/宋体/等线（sans/serif/mono），Linux 回退 Noto Sans/Serif CJK、DejaVu Sans Mono；渲染器自带字体查找与回退，测试不依赖具体字体。
- 字体按字符覆盖回退，缺字或文本无法放入时返回警告；粗体不可用时合成粗体。条码和二维码按目标设备 DPI 的整数点阵生成，空间不足则拒绝打印，EAN/UPC 强制静区和最小条高；预览仅供布局参考，不能证明实际可扫。
- 网页编辑器的画布显示的是**服务端渲染的预览 PNG**（所见即所得），编辑交互（拖动/缩放/选中框）在前端叠加层完成。

### 8.2 打印方式
标签按页渲染为位图并进入现有打印管线：`settings` 中纸张取与标签尺寸匹配（±0.5 mm）的打印机纸张（含驱动自定义尺寸），否则用自定义尺寸；`fit=actual`、`margin_mm=0`、`align=top-left`，其它字段（份数、预设 `preset_id`、高级项 `advanced`、彩色/黑白）照常可传。Windows 自定义纸张按进纸宽度、长度设置 DEVMODE，以实际 DC 校验尺寸；注册纸张优先走表单 ID。LW-1000P 用色带表单 ID 选择离散宽度，仅进纸长度可自由指定。每批为一个多页作业。每轮按 `records` 顺序输出整批，再重复到指定的 `copies` 轮（例如 `A B C A B C`）。文档内展开份数，驱动份数设为 1。Windows 使用同一纸张设置，每页分别调用 `StartPage` / `EndPage`。

批次展开后的总页数最多 10000 页，超出时在分配页面列表和提交作业之前拒绝；实际渲染资源仍受像素及图片预算限制。

标签坐标相对于纸张物理左上角，不可打印区域会裁切；元素越界时返回警告，条码/二维码越界则拒绝打印。预检使用 Windows DC 或 IPP 所选 PWG 分辨率，打印使用设备实际横纵 DPI 生成点阵并直接裁切，不做插值；Windows 在最终 DC 上于 StartDoc 前复检，注册自定义表单 ID 被拒时统一回退显式宽高。原生 IPP 仅有 PDF 而无 PWG Raster 时拒绝标签打印；支持时请求相同的 printer-resolution 和 print-scaling=none，否则警告设备可能缩放。网关不插值不代表物理设备一定不缩放，须在目标打印机及扫描器上实际验证。

### 8.3 Web 内部接口（编辑器用）
- `POST /api/labels/render` `{label | template_id, variables?, scale?}` → `image/png`（预览，`scale` 默认按 ~8 px/mm），响应头 `X-Label-Warnings`（JSON 数组，URL 编码）；`label` 和 `template_id` 必须且只能提供一个。
- 渲染请求可选传 `printer` 和 `settings`，在警告头中报告该设备的可打印区域裁切；未指定打印机时无法检查硬件边距。
- `POST /api/labels/print` 参数及响应同 §8.4 的标签打印接口，使用 Web 会话鉴权；供编辑器在启用 API Token 时无需获知 Token 即可打印。
- `GET /api/labels/templates` → `[{id,name,width_mm,height_mm,updated_at,builtin,...}]`；`GET/PUT/DELETE /api/labels/templates/{id}`；`POST /api/labels/templates` 新建 → `{id}`。用户模板 `builtin:false`，存储在数据目录 `labels/<id>.json`；内置模板启动时从 `server/labels/builtin/*.json` 加载，ID 为 `builtin:<文件名（不含.json）>`，列表额外提供 `category`、`description`、`recommended_printers`、`sample_variables`。内置模板可读取及通过 `template_id` 渲染/打印，PUT/DELETE 返回 403「内置模板不可修改」；要修改请用其 Label 内容另行创建用户模板。
- `GET /api/printers/{name}/label-sizes` → 该打印机支持的纸张中适合做标签的尺寸列表（短边 ≤ 120 mm 的纸张 + 驱动自定义尺寸），供编辑器下拉。自定义尺寸项的 `widths_mm` 存在时，只支持列出的进纸宽度，长边仍按范围校验。

### 8.4 对外打印 API（稳定，`/api/v1/`）
- `GET /api/v1/printers` → 打印机列表（同 `/api/printers`，含 `kind: "label"|"document"` 推断）。
- `GET /api/v1/printers/{name}/capabilities` → 同 §3.3。
- `GET /api/v1/printers/{name}/label-sizes` → 同 §8.3 的标签纸张列表。
- `GET/POST /api/v1/labels/templates`、`GET/PUT/DELETE /api/v1/labels/templates/{id}` → 同 §8.3 的模板接口，使用 API Token 鉴权。
- `POST /api/v1/print`（multipart：`file`，`printer`，`settings` 为 JSON 字符串，可选）→ `{job_id, status}`。即“上传 + 打印”一步完成。
- `POST /api/v1/labels/print`（JSON）：`{printer, template_id? | label?, variables? | records?, copies?, settings?}` → `{batch_id, job_ids:[...], records, sheets, warnings, adjustments, job_availability}`；`adjustments` 为驱动实际调整项，`job_availability` 将每个作业 ID 映射为是否仍可通过作业查询接口获取，不能代表物理出纸状态。
- `template_id` 与 `label`、`variables` 与 `records` 分别互斥；响应中的 `records` 为记录数，`sheets` 是实际标签总张数，即记录数乘以每条的 `copies`。
- 标签 JSON 请求上限 8 MiB，单张嵌入图片或文件 ID 图片上限 4 MiB；单次渲染图片总计上限 8 MiB、3200 万像素，批量累计上限 64 MiB、1.28 亿图片像素及 1.28 亿输出像素。变量展开后每个元素最多 1 万字符、每张 20 万字符、每批 100 万字符；图层面积每张最多 6400 万像素、每批 1.28 亿像素。
- 可提供唯一的 `Idempotency-Key` 请求头（1–128 位可见 ASCII）；保留期内同一键和请求成功重放返回原结果，不重复打印；不同请求复用同一键返回 400。提交中断返回 502，保留 `batch_id`、`job_ids`、`failed_index`、`attempted_job_id`、`job_availability` 和 `items`。新批次的 `items` 仅含一个作业，尝试提交后其索引为 0；同键重试未完成或中断批次返回 409，不自动重复提交。预留作业失败且未开始提交可安全重试。
- 服务在数据目录 `label-batches/` 原子保存批次状态：成功的有键记录保留最多 7 天、无键记录最多 24 小时；达到 5000 条时提前回收最旧记录至约 4500 条，故高负载时保留期可能更短。**记录回收后同一键会被视为新请求，可能重复打印；超过保留期或高负载后不要盲目重试。**有提交结果不确定的批次转存 `label-batches/uncertain/` 供人工核查，同键仍拒绝自动重打；确认后由管理员清理。作业只在进程内保存，最多约 5000 条，重启或容量回收后 `job_availability` 为 false；没有幂等键时网络中断后不能安全重试。
- `POST /api/v1/labels/render`（JSON，同上参数）→ `image/png`（多条记录时返回第一张，或 `?index=n`）。
- `GET /api/v1/jobs/{job_id}`、`DELETE /api/v1/jobs/{job_id}`。
- 鉴权：默认局域网无鉴权；配置 `WINPRINT_API_TOKEN` 时 `/api/v1/*` 需 `Authorization: Bearer <token>`（Web 内部接口不受影响）。
- 两套鉴权独立：仅配置 API Token 时，未设 Web 口令的客户端仍可调用内部 `/api/*` 并打印；如需保护网页和内部接口，须配置 `WINPRINT_PASSWORD`。仅配置 Web 口令也不会保护 `/api/v1/*`。
- 错误：统一 `{ "detail": "中文可读信息" }` + 4xx/5xx。
- 文档：FastAPI 自动 `/openapi.json`（`/api/v1` 路由带完整 schema 与示例）；离线可读的 `web/api.html`（不依赖 CDN，含 curl / Python / PowerShell 示例）与 `API.md`。
