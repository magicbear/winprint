# WinPrint Web 打印 API（对外稳定接口 `/api/v1/`）

本文档面向调用方（脚本、ERP/WMS、标签机和其它系统）。接口实现与字段以 `DESIGN.md` §3、§8 为准；机器可读的完整 schema 见运行中服务的 [`/openapi.json`](http://printer.local:8000/openapi.json)。离线网页版：`web/api.html`（部署后直接访问 `/api.html`，示例里的 `printer.local:8000` 在页面中显示为你的实际地址）。

---

## 1. 概述

| 项目 | 说明 |
|---|---|
| 服务地址 | `http://printer.local:8000`（`printer.local` 换成运行 WinPrint 的主机名或 IP；端口由 `WINPRINT_PORT` 决定） |
| API 前缀 | `/api/v1/`（对外稳定）；Web 页面自用的 `/api/...` 内部接口不保证兼容 |
| 文档格式 | JSON（`application/json`）、上传用 `multipart/form-data`、渲染预览返回 `image/png` |
| 鉴权 | 默认局域网无鉴权。配置 `WINPRINT_API_TOKEN` 后，所有 `/api/v1/*` 请求**严格校验** `Authorization: Bearer <token>`，缺失或错误返回 `401 {"detail": "API 令牌无效或缺失"}`（响应头 `WWW-Authenticate: Bearer`） |
| 两套鉴权独立 | Web 口令 `WINPRINT_PASSWORD` 保护网页与内部 `/api/*`；API 令牌 `WINPRINT_API_TOKEN` 只保护 `/api/v1/*`。只配令牌时，未设网页口令的客户端仍能通过网页/内部接口打印；只配网页口令时 `/api/v1/*` 仍开放。两者都要保护时需同时配置 |
| 错误格式 | 统一 `{ "detail": "中文可读信息" }` + 4xx/5xx；参数不合法为 `422 {"detail": "请求参数缺失或无效（字段路径）"}`。标签批量部分失败时 502/409 响应还会附带 `batch_id`、`job_ids`、`items` 等字段（见 4.4） |
| 幂等重试 | `POST /api/v1/labels/print` 支持 `Idempotency-Key` 请求头，网络中断后可安全重试（见 4.4） |
| 标签模板 | `GET/POST /api/v1/labels/templates`、`GET/PUT/DELETE /api/v1/labels/templates/{id}`；67 个家庭场景内置模板（`builtin:<文件名>`，只读）见 4A 节 |
| 打印机过滤 | 默认只列实体打印机；OneNote / XPS / Print to PDF / Fax 等虚拟队列不出现在列表，直接调用其名称返回 `404`（`WINPRINT_SHOW_VIRTUAL_PRINTERS=1` 可恢复） |

### 1.1 对外接口与网页内部接口

| 前缀 | 用途 | 鉴权 | 稳定性 |
|---|---|---|---|
| `/api/v1/*` | **对外接口**（本文档主体），供脚本 / 其它系统调用 | 配置 `WINPRINT_API_TOKEN` 时严格要求 `Authorization: Bearer <token>` | 稳定，字段向后兼容 |
| `/api/*` | Web 页面与标签编辑器使用的内部接口（如 `POST /api/labels/print`、模板 CRUD、`POST /api/files`） | 配置 `WINPRINT_PASSWORD` 时用网页登录会话 cookie；**不受 API Token 影响** | 不对外承诺，可能随 Web 版本调整；建议脚本只调用 `/api/v1/*` |

说明：`POST /api/labels/print` 是网页标签编辑器使用的内部打印接口，请求与响应（含 `records`/`sheets`/`warnings`）与 `/api/v1/labels/print` 相同，但走网页会话鉴权。脚本调用请用 `/api/v1/labels/print`。

### 1.2 一句话流程

1. `GET /api/v1/printers` 选打印机（队列名多为位置名，型号看 `driver`/`model`；`kind` 为 `label` 的适合标签机）。
2. 普通文档：`POST /api/v1/print`（multipart，一次完成上传 + 打印）。
3. 标签：`POST /api/v1/labels/print`（模板或内联定义 + 变量/批量记录）；模板管理见第 4A 节。
4. 用 `GET /api/v1/jobs/{job_id}` 轮询状态，必要时 `DELETE` 取消。

---

## 2. 打印机

### 2.1 `GET /api/v1/printers`

返回打印机列表（与 Web 的 `/api/printers` 相同，另加 `kind` 推断字段）。**队列名由用户自定义**（例如按位置命名“大标签打印机”“标签打印机”），打印机型号看 `driver` / `model`。下面的 `文档打印机` / `标签打印机` 是示例队列名，实际请用 `GET /api/v1/printers` 返回的 `name`：

```json
[
  { "name": "文档打印机", "driver": "Example Laser 4000", "model": "Laser 4000",
    "default": true, "status": "ready", "location": "办公室", "comment": "", "jobs": 0, "kind": "document" },
  { "name": "标签打印机", "driver": "Example Label 203", "model": "Label 203",
    "default": false, "status": "ready", "location": "", "comment": "", "jobs": 0, "kind": "label" },
  { "name": "大标签打印机", "driver": "Deli DL-750W", "model": "DL-750W",
    "default": false, "status": "ready", "location": "仓库", "comment": "", "jobs": 0, "kind": "label" }
]
```

| 字段 | 类型 | 说明 |
|---|---|---|
| `name` | string | 打印机队列名（用户自定义，可能是位置名），**后续接口的 `printer` 参数原样使用** |
| `driver` | string | Windows 驱动名（如 `Deli DL-750W`、`EPSON TM-C3520 Ver2`）；原生 IPP 队列为上游驱动名 |
| `model` | string | 从驱动名/队列名提取的型号（如 `DL-750W`、`TM-C3520`、`LW-1000P`、`Laser 4000`），无法识别时等于驱动名 |
| `default` | boolean | 是否首选队列（`WINPRINT_PREFERRED_PRINTER` 命中的一台） |
| `status` | string | `ready` / `paused` / `offline` / `error` / `busy` / `unknown` |
| `location` | string | Windows 队列位置，可为空串 |
| `comment` | string | 队列注释；原生 IPP 队列这里放上游错误原因 |
| `jobs` | number | 队列中待打印作业数 |
| `kind` | string | 服务端推断，`label` 或 `document`（规则见下）。仅供前端选择默认项，不限制实际打印 |

`kind` 推断顺序（`server/labels/paper.py`，**名称 + 驱动名一起匹配**，因此位置命名的队列也能识别）：

1. `名称 + 驱动名` 命中已知文档机型号（内置列表：`L15160`、`SC-P700` 等 Epson A3 系列）→ `document`；
2. 命中标签机型号（`label`、`标签`、`TM-C…/TM-L…`、`LW-…`、`DL-7…`、`ZD/ZT/GK…`、`TSC`、`Brother QL/TD`、`DYMO`、`Xprinter`、`Gprinter`、`HPRT`，不区分大小写）→ `label`；
3. 能读到纸张列表时：**全部**纸张短边 ≤ 120 mm → `label`；列表里含大纸（任一张短边 > 120 mm）→ `document`；
4. **只有拿不到纸张列表时**才看自定义纸张范围：自定义**最大宽度** ≤ 120 mm → `label`，否则 `document`。

**原生 IPP 别名**：为上游 IPP 注册的 `xxx (IPP)` 队列默认**不出现在列表**中（`WINPRINT_SHOW_IPP_ALIASES=0`）；按名称直接调用仍可用（除非被虚拟队列过滤）。设为 `1` 可恢复显示（条目带 `native_ipp: true`）。

（mock 两台打印机纸张为 A4/Letter、驱动名即队列名，因此 `kind` 均为 `document`。）

### 2.2 `GET /api/v1/printers/{name}/capabilities`

`name` 需要 URL 编码（如空格写成 `%20`）。返回该打印机纸张、纸盒、双面、彩色、分辨率、份数上限等能力；可选 `?refresh=1` 清除该队列的能力/几何/上游属性缓存后重新读取（返回格式相同）：

```json
{
  "papers": [{ "id": 9, "name": "A4", "width_mm": 210.0, "height_mm": 297.0 }],
  "bins": [{ "id": 7, "name": "自动选择" }],
  "duplex": true,
  "color": true,
  "resolutions": [[600, 600], [300, 300]],
  "max_copies": 999,
  "media_types": [{ "id": 1, "name": "普通纸" }],
  "defaults": {
    "paper_id": 9, "bin_id": 7, "orientation": "portrait", "duplex": "none",
    "color": "color", "dpi": 600, "media_type_id": null
  }
}
```

- `papers[].id` / `bins[].id` / `media_types[].id` 是驱动内部的数值 ID，打印时通过 `settings.paper_id` 等**原样回传**；不要自己编造 ID（除自定义尺寸外）。
- 能力按打印机缓存 10 分钟；可选 `?refresh=1` 强制刷新。
- 打印机不存在 → `404 {"detail": "打印机不存在"}`。

### 2.3 相关内部接口（标签编辑器用）

- `GET /api/printers/{name}/label-sizes`（可选 `?refresh=1` 先清缓存）：返回该打印机适合做标签的纸张**数组**（短边 ≤ 120 mm 的纸张，以及驱动自定义纸张 `id ≥ 256`），末尾可能附带一条 `custom: true` 的自定义尺寸项：

```json
[
  { "id": 118, "name": "4x6", "width_mm": 101.6, "height_mm": 152.4 },
  { "id": 0, "name": "自定义尺寸", "custom": true,
    "min_width_mm": 10, "min_height_mm": 20, "max_width_mm": 297, "max_height_mm": 1000 }
]
```

  `custom` 项只有打印机报告了自定义纸张范围时才出现；标签尺寸超出 `min/max` 时打印返回 `400`。
- 标签模板 CRUD：`GET/POST /api/labels/templates`、`GET/PUT/DELETE /api/labels/templates/{id}`，参数与响应详见 **4A 节**（`/api/v1/labels/templates` 同构，另带 API Token 鉴权）。内置模板 ID 形如 `builtin:fridge-food-50x40`，只读（PUT/DELETE → 403）。
- `POST /api/labels/render`（编辑器用）：请求体 `{ label | template_id, variables?, scale?, printer?, settings? }`（`label` 与 `template_id` 互斥），返回 PNG；传 `printer` 时会在 `X-Label-Warnings` 中报告该设备可打印区域的裁切（未传则无法检查硬件边距）。
- `POST /api/labels/print`（编辑器用）：参数与响应同 `/api/v1/labels/print`（含 `batch_id`、`records`、`sheets`、`warnings`、`adjustments`、`Idempotency-Key`），走网页会话鉴权。
- 模板创建/更新时会校验模板中的图片（`image.src` 的 data URI 或 `file_id` 必须能解码、不超限），失败返回 `400 {"detail": "无法读取标签图片"}`。
- `POST /api/files` 上传图片后可得到 `file_id`，供标签 `image` 元素的 `src` 使用。

---

## 3. 普通文档：上传 + 打印（一步完成）

### 3.1 `POST /api/v1/print`

`multipart/form-data`：

| 表单字段 | 必填 | 类型 | 说明 |
|---|---|---|---|
| `file` | 是 | 二进制 | 文档文件。支持 `pdf jpg jpeg png webp heic heif tif tiff bmp gif`；文件默认上限 100 MB（`WINPRINT_MAX_UPLOAD_MB`），整个 multipart 包络上限为「文件上限 + 128 KiB」 |
| `printer` | 是 | string | 打印机队列名（见 2.1） |
| `settings` | 否 | string（JSON） | 打印设置对象，见 3.2；省略或 `{}` 时用驱动默认（纸张取该打印机默认纸张） |

约束：必须 `multipart/form-data`（否则 `415 {"detail": "请用 multipart/form-data 上传文件"}`）；文件超过上限 `413 {"detail": "上传文件超过大小限制"}`；文件本身格式不受支持时 `415`；只允许 `file`、`printer`、`settings` 三个字段各出现一次，否则 `400 {"detail": "请提交一个 file、printer 和可选 settings"}`；`settings` 不是合法 JSON 对象 → `400 {"detail": "打印设置 JSON 无效"}`。

响应：

```json
{ "job_id": "j_a4615c750a010b3bac3a02916d4e0a2c", "status": "done" }
```

`job_id` 形如 `j_` + 32 位十六进制。`status` 为**提交后立即查询到的状态**（取值 `spooling | printing | done | error | cancelled`，小作业在 mock/快速打印机上可能直接是 `done`）；后续用 5.1 轮询。

### 3.2 `settings` 字段（与 §3.5 一致）

| 字段 | 类型 | 默认 | 取值 / 说明 |
|---|---|---|---|
| `paper_id` | integer \| null | 驱动默认 | `capabilities.papers[].id`；null 表示驱动默认纸张。标签打印可省略，由标签尺寸自动匹配 |
| `orientation` | string | `"auto"` | `auto`（按每页宽高比选）\| `portrait` \| `landscape` |
| `bin_id` | integer \| null | 驱动默认 | `capabilities.bins[].id` |
| `media_type_id` | integer \| null | null | `capabilities.media_types[].id`，null = 驱动默认 |
| `duplex` | string | `"none"` | `none` \| `long`（长边翻页）\| `short`（短边翻页）；打印机不支持时报错 |
| `color` | string | `"color"` | `color` \| `mono`；不支持彩色的打印机自动按黑白 |
| `copies` | integer | `1` | 1 … `capabilities.max_copies` |
| `collate` | boolean | `true` | 多份时是否逐份排序 |
| `page_ranges` | string | `""` | 空串 = 全部；`"1-3,5"` 形式；越界报 400 |
| `fit` | string | `"fit"` | `fit`（等比完整放入可打印区）\| `fill`（等比铺满并裁切）\| `actual`（原始尺寸，不缩放） |
| `margin_mm` | number | `0` | 在可打印区之外额外加的边距，0…100 |
| `align` | string | `"center"` | `center` \| `top-left`（`fit`/`actual` 时的放置对齐） |
| `dpi` | integer \| null | 驱动默认 | 打印分辨率并决定渲染分辨率（上限 600）；需在 `resolutions` 中，否则报错 |
| `preset_id` | string \| null | null | 驱动预设 ID（Web 编辑器中保存）；null 时用服务器默认预设（若有） |
| `advanced` | object \| null | null | 高级 PrintTicket 覆盖：`{ "<feature_or_param_name>": <option 或值> }`。被驱动修正的项在响应 `adjustments` 中列出 |

> 标签打印（第 4 节）会自动设置 `fit=actual`、`margin_mm=0`、`align=top-left`，并按标签尺寸匹配纸张；调用方仍可传 `copies`、`preset_id`、`advanced`、`color`。

---

## 4. 标签打印

标签由**服务端渲染**（Pillow + 条码/二维码库），按**目标打印机实际 DPI**（`settings.dpi` 或打印机默认 `dpi`，横向/纵向分别取）生成单页位图后进入打印管线，直接裁切、不做插值。坐标原点为标签**左上角**（相对纸张物理左上角），单位一律**毫米**（`font_size_pt` 除外，为磅）。条码/二维码按设备 DPI 生成整数点阵，空间不足则拒绝打印；EAN/UPC 强制静区和最小条高；预览只能用于布局参考，**可扫性需在实机和扫描器上验证**。原生 IPP 队列没有 PWG Raster 时拒绝标签打印，避免设备端不受控重采样。

### 4.1 `POST /api/v1/labels/print`（JSON）

```json
{
  "printer": "标签打印机",
  "template_id": "44b78cb97e68fb0c4906d9d90b2ac723",
  "variables": { "name": "冰箱食品 50×40", "stored": "12-19", "best_before": "12-22", "note": "开封" },
  "copies": 1,
  "settings": { "color": "mono" }
}
```

批量（每个 `records` 元素出**一张**标签，`copies` 作用于每张）：

```json
{
  "printer": "标签打印机",
  "template_id": "44b78cb97e68fb0c4906d9d90b2ac723",
  "records": [
    { "name": "冰箱食品 50×40", "stored": "12-19", "best_before": "12-22", "note": "开封" },
    { "name": "剩菜：红烧肉", "stored": "12-19", "best_before": "12-21", "note": "盒子 1" }
  ],
  "copies": 2
}
```

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `printer` | string | 是 | 标签打印机队列名（≥1 字符）；缺失/空串 → `400 {"detail": "请指定打印机"}` |
| `template_id` | string | 二选一 | 已保存的模板 ID：**服务端生成的 32 位小写十六进制随机字符串**（如 `44b78cb97e68fb0c4906d9d90b2ac723`），不是自定义名字。不存在 → `404 {"detail": "标签模板不存在"}` |
| `label` | object | 二选一 | 内联标签模板 JSON（完整字段见第 6 节） |
| `variables` | object | 否 | 单条记录的变量表：`{ "变量名": "值" }`，替换文本/条码/二维码中的 `{{变量名}}` |
| `records` | array | 否 | 批量：对象数组（1…1000 条），每个对象是一组 `variables` |
| `copies` | integer | 否，默认 `1` | 每张标签打印份数，1…999（并受打印机 `max_copies` 限制） |
| `settings` | object | 否 | §3.2 的部分字段（`copies` 以顶层字段为准）；纸张、`fit=actual`、`margin_mm=0`、`align=top-left` 由标签尺寸决定 |

**互斥规则（违反即 `422 {"detail": "请求参数缺失或无效（必须且只能提供 template_id 或 label）"}`，schema 中用 `allOf/oneOf` 声明）：**

- `template_id` 与 `label` **必须且只能提供其一**（两个都给、都不给都报 422）。
- `variables` 与 `records` **不能同时提供**（只给其一或都不给；都不给时按一条空记录渲染）。

**输出张数与作业：** 每条记录生成一个作业（`job_ids` 的长度 = 记录条数）；`copies` 对每条记录生效，因此 `sheets`（实际输出张数）= 记录条数 × `copies`；单条时 = `copies`。

**纸张处理：** 按标签 `width_mm × height_mm`（允许旋转）在打印机纸张中匹配 **±0.5 mm** 的尺寸；匹配不到则使用驱动自定义尺寸（超出打印机自定义范围 → `400 {"detail": "标签尺寸超出打印机自定义纸张范围"}`）。标签坐标按纸张物理左上角计算，**不可打印区域会裁切**，超出部分在 `warnings` 中给出 `元素“id”超出打印机可打印区域，将被裁切`；条码/二维码越界则直接拒绝：`400 {"detail": "元素“b”超出打印机可打印区域，将被裁切；请移动或缩小条码"}`。

### 4.2 成功响应

```json
{
  "batch_id": "b_969e2475f26220456a9831d75a9048e8",
  "job_ids": ["j_1235", "j_1236"],
  "records": 2,
  "sheets": 4,
  "warnings": ["未提供变量：sku"],
  "adjustments": [],
  "job_availability": { "j_1235": true, "j_1236": true }
}
```

| 字段 | 说明 |
|---|---|
| `batch_id` | 批次 ID（`b_` + 32 位十六进制）；无 `Idempotency-Key` 时每次随机生成 |
| `job_ids` | 每条记录一个作业 ID，可用 5.1 查询 |
| `records` | 记录条数（`records` 数组长度；单条时为 `1`） |
| `sheets` | 实际输出张数 = `records` × `copies` |
| `warnings` | 非致命提示（去重）：每个未提供的变量一条 `未提供变量：name`（二维码缺失时内容为空串，仍列出）；条码缺少变量时另加 `条码“元素id”缺少变量，未生成条码`（原样显示占位文本）；元素越界时为 `元素“id”超出打印机可打印区域，将被裁切` |
| `adjustments` | 驱动实际调整项（数组，通常为空）。结构与 `POST /api/print` 的 `adjustments` 相同，例如 `{"name","display_name","requested","requested_display","actual","actual_display","reason"}` |
| `job_availability` | 对象：`{ "job_id": true/false }`，表示该作业此刻是否仍能通过 `GET /api/v1/jobs/{job_id}` 查到（`false` 说明作业记录已被清理，可视为已结束，需以打印机/日志核对） |

### 4.3 大小限制

| 项目 | 上限 | 超出时 |
|---|---|---|
| 标签 JSON 请求体 | **8 MiB** | `413` |
| 单张图片（data URI 内嵌或 `file_id` 指向的文件） | **4 MiB** | `400`（`标签图片超过 4 MiB` / `无法读取标签图片`） |
| 单次渲染的图片总计 | **8 MiB**、**3200 万像素** | `400` |
| 渲染输出位图（单张） | **3200 万像素**（含 `render` 的 `scale` 和打印 DPI） | `400 {"detail": "标签渲染尺寸过大"}` |
| 批量累计 | **64 MiB** 图片、**1.28 亿**图片像素、**1.28 亿**输出像素 | 打印前预检：`400 {"detail": "批量标签渲染像素总数超过限制，请分批打印"}` |
| `records` 条数 | 1000 | `422` |
| 标签尺寸 / 元素 | 每条边 ≤ 3276.7 mm；单元素位图 ≤ 3200 万像素 | `422` / `400 {"detail": "标签元素“id”尺寸过大"}` |

### 4.4 幂等重试与批量部分失败

**`Idempotency-Key` 请求头（可选，推荐批量使用）：** 1…128 个可见 ASCII 字符（`\x21-\x7e`）。

| 情况 | 结果 |
|---|---|
| 首次请求 | 正常执行，返回 4.2 的成功响应 |
| 同键 + 相同请求体，批次已完成 | **200**，原样重放上次结果（相同 `batch_id`/`job_ids`），**不重复打印**；`job_availability` 按当前是否可查重新计算 |
| 同键 + 不同请求体 | `400 {"detail": "Idempotency-Key 已用于其他打印请求"}` |
| 键格式非法 | `400 {"detail": "Idempotency-Key 必须为 1 至 128 个可见 ASCII 字符"}` |
| 同键重试，批次仍 `in_progress` 或上次中断 | **`409`**（不会自动重复提交），响应体见下 |
| 不带键 | 每次都是新批次；网络中断后**无法安全重试** |

`409`（进行中/已中断批次）响应：

```json
{
  "detail": "该批次已提交或中断，请核对已提交及不确定的作业，不能自动重试",
  "batch_id": "b_...",
  "job_ids": ["j_..."],
  "items": [{ "job_id": "j_...", "state": "submitted" }, { "job_id": "j_...", "state": "uncertain" }],
  "attempted_index": 1,
  "attempted_job_id": "j_...",
  "job_availability": { "j_...": true, "j_...(attempted)": false }
}
```

**批量部分失败 → `502`**（已提交的作业不会回滚；未提交的作业标记为失败 `批次前序作业失败，未提交`）：

```json
{
  "detail": "批量打印中断，请核对已提交和当前作业，勿直接重试整批",
  "batch_id": "b_...",
  "job_ids": ["j_...(已提交)"],
  "failed_index": 1,
  "attempted_job_id": "j_...(失败或状态不确定的作业)",
  "items": [
    { "job_id": "j_...", "state": "submitted" },
    { "job_id": "j_...", "state": "uncertain" },
    { "job_id": "j_...", "state": "pending" }
  ],
  "job_availability": { "j_...(已提交)": true, "j_...(attempted)": true }
}
```

- `items[].state`：`pending`（未提交）→ `submitting`（提交中）→ `submitted`；提交时抛异常的第 `failed_index` 条为 `uncertain`（可能已送往打印机，需人工核对）。
- 打印已提交但批次状态写盘失败 → `502 {"detail": "打印已提交但批次状态保存失败，请核对作业，勿直接重试", "batch_id", "job_ids"}`。
- 批次状态原子保存在数据目录 `label-batches/`，**按时间 + 数量自动回收**（无需手工清理，也不会因写满报错）：
  - 带 `Idempotency-Key` 的批次保留 **7 天**，不带键的批次保留 **24 小时**；
  - 记录数达到 **5000** 条时清理到 **4500** 条（最旧的先删，进行中的批次不动），“未完成或中断”的批次移入 `label-batches/uncertain/` 归档；
  - **回收后同键重试会被当成新请求重新打印**——若在超过保留期后重试，`job_availability` 不再有记录可查，可能与打印机上的旧作业重复，请先核对。
- 标签作业在进程内保留至少 24 小时，重启后按持久批次记录核对。
- 建议流程：批量打印一律带唯一的 `Idempotency-Key`；收到 502/409 时先按 `job_ids`/`attempted_job_id` 查询作业（5.1），确认后才重建新键或调整数据重试。

### 4.5 `POST /api/v1/labels/render`（JSON → `image/png`）

参数与 4.1 相同（`printer` 可选、`template_id` / `label`、`variables` / `records`，互斥规则相同；`copies`、`settings` 不影响渲染，可省略）。查询参数：

| 参数 | 默认 | 说明 |
|---|---|---|
| `index` | `0` | 选择第几条记录（`records` 的 0 起下标）；超出范围 → `400 {"detail": "记录序号超出范围"}` |
| `scale` | `8` | 每毫米像素数（0 < scale ≤ 100），仅影响预览图大小；如 50×30 mm 标签在默认 scale 下输出 400×240 px |

- 传入 `printer` 时按该设备纸张计算，**可打印区域裁切**会写入 `X-Label-Warnings`（条码/二维码越界在预览中只警告，不报错）；不传 `printer` 时无法检查硬件边距。
- 响应头 **`X-Label-Warnings`**：`urllib.parse.quote` 编码的 JSON 数组（UTF-8），例如 `%5B%22%E6%9C%AA...%22%5D`，解码后为 `["未提供变量：sku", "条码“sku_bar”缺少变量，未生成条码"]`；无警告时仍返回 `[]`。

```bash
curl -s -X POST "http://printer.local:8000/api/v1/labels/render?index=0" \
  -H 'Content-Type: application/json' \
  -d '{"printer":"标签打印机","template_id":"44b78cb97e68fb0c4906d9d90b2ac723","variables":{"name":"冰箱食品 50×40","stored":"12-19","best_before":"12-22","note":"开封"}}' \
  -D - -o fridge.png
# 响应头中可见 X-Label-Warnings: %5B%5D
```

---

### 4.6 可打印区域与裁切

- 标签坐标相对**纸张物理左上角**；渲染/打印时按打印机 `GetDeviceCaps` 的实际可打印区（`sheet.printable`）检查每个元素。**落在可打印区外的内容会被物理裁切**，不会自动缩放。
- `POST /api/v1/labels/print` 的规则：
  - 文本/图片/线框/矩形越界 → 追加警告 `元素“id”超出打印机可打印区域，将被裁切`，继续打印；
  - **条码/二维码越界 → 直接拒绝**：`400 {"detail": "元素“b”超出打印机可打印区域，将被裁切；请移动或缩小条码"}`（条码还要满足静区和最小条高，空间不足同样拒绝）。
- `POST /api/v1/labels/render` 传 `printer` 时只返回同样的越界警告（不报错），便于先检查布局。
- 示例模板（第 9 节）刻意留边：边框、文字都距纸张边缘 ≥ 0.6 mm；打印机边距通常为 3–5 mm（mock 为 `min(4.2, 短边/4)`），因此**不要把条码放在距边 < 3 mm 的位置**。若复制示例到窄边距设备仍报越界，把条码整体内移或缩小即可。
- 预览可扫性不等于实机可扫：条码/二维码按设备 DPI 生成整数点阵，最终须在目标打印机和扫描器上验证。
- **mock 后端的边距较小**（A4 纸、约 4.2 mm）：50×40、100×100 这类紧贴小标签的模板在 mock 上 `POST /api/v1/labels/print` 会返回 `success`，但 `warnings` 里大量出现 `元素“id”超出打印机可打印区域，将被裁切`（DL-720C / DL-750W 实机边距只有 1.5–2 mm，正常）。实机验证时按对应打印机的真实边距看，mock 的警告可忽略。
- **原生 IPP 队列**（名称以 ` (IPP)` 结尾，默认不出现在打印机列表里，见 2.1）：处理器按设备 DPI 生成 PWG Raster 并输出，若上游未声明支持 `print-scaling=none`，会在 `warnings` 中给出 `上游 IPP 未确认支持禁止缩放；网关不插值，但设备可能缩放`（仍需在实机确认 1:1 输出）。上游不支持 PWG Raster 或没有匹配分辨率时直接 `502`（`上游 IPP 不支持 PWG Raster...` / `上游 IPP 没有与 PWG 点阵匹配的打印分辨率`）。

---

## 4A. 模板（`/api/v1/labels/templates`）

模板接口在 `/api/v1/` 下同受「配置 `WINPRINT_API_TOKEN` 时需 `Authorization: Bearer`」约束（见 1 节）；网页内部路径 `/api/labels/templates...` 参数与响应完全相同，走网页会话鉴权。

模板分两类：

| 类型 | `id` | `builtin` | 可写 | 存储 |
|---|---|---|---|---|
| 内置模板 | `builtin:<文件名>`（如 `builtin:fridge-food-50x40`） | `true` | **否**：`PUT` / `DELETE` 返回 `403 {"detail": "内置模板不可修改"}` | 服务包内 `server/labels/builtin/*.json`，启动时加载，只读 |
| 用户模板 | 32 位小写十六进制（如 `239b8060bf66ac8b95d77df5afd48928`） | `false` | 可改可删 | 数据目录 `labels/<id>.json` |

内置模板可直接用于 `template_id` 渲染/打印；要“改一个内置模板”，先 `GET` 它的 label，再 `POST` 一份新的用户模板。

### 4A.1 `GET /api/v1/labels/templates`（列表）

返回全部模板（用户模板在前，内置模板按分类、ID 排序）：

```json
[
  {
    "id": "builtin:fridge-food-50x40",
    "name": "冰箱食品 50×40",
    "width_mm": 50.0,
    "height_mm": 40.0,
    "updated_at": "2026-12-19T12:37:45.000000+00:00",
    "builtin": true,
    "category": "冰箱",
    "description": "冰箱食品标签：品名、放入日期、建议食用前与备注，贴保鲜盒或包装上备忘（耗材：DL-720C 50×40 标签纸）",
    "recommended_printers": ["Deli DL-720C"],
    "recommended_printer_names": ["标签打印机"],
    "sample_variables": { "name": "红烧排骨", "stored": "2026-12-19", "best_before": "2026-12-22", "note": "微波加热 2 分钟" }
  },
  { "id": "239b8060bf66ac8b95d77df5afd48928", "name": "我的标签", "width_mm": 50.0, "height_mm": 40.0,
    "updated_at": "2026-12-19T12:40:00+00:00", "builtin": false, "recommended_printer_names": [] }
]
```

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | string | 模板 ID（见上表；`builtin:` 前缀表示内置） |
| `name` / `width_mm` / `height_mm` | string / number | 取自模板 label |
| `updated_at` | string | 文件修改时间（内置为打包时间），ISO 8601 带时区 |
| `builtin` | boolean | 是否内置（不可改） |
| `category` | string | 仅内置（家庭场景）：`安全警示` / `食品` / `厨房` / `冰箱` / `药品` / `收纳` / `衣物` / `家电` / `线材` / `文件` / `绿植宠物` / `儿童` / `通用`（即 `BUILTIN_CATEGORIES` 顺序） |
| `description` | string | 仅内置：一句话用途 |
| `recommended_printers` | array | 仅内置：推荐打印机**型号**（型号标识，如 `Deli DL-720C`、`EPSON LW-1000P(Network)`） |
| `recommended_printer_names` | array | 所有模板（含用户模板）：把 `recommended_printers` 里的型号按当前队列的 `driver`/`model`/`name` 匹配出的**现有队列名**（如 `["标签打印机"]`）；匹配不到为空数组 `[]`，用户模板恒为 `[]` |
| `sample_variables` | object | 仅内置：示例变量，可直接作为 `variables` 渲染预览 |

用户模板条目**不含** `category` / `description` / `recommended_printers` / `sample_variables`（这些字段省略，不返回 `null`），但同样带 `recommended_printer_names: []`。

### 4A.2 `GET /api/v1/labels/templates/{id}`（获取）

返回模板的 label JSON（第 6 节的完整结构，不是包装对象）。内置与用户模板都可用；不存在（含 `builtin:` 前缀但文件名不对）→ `404 {"detail": "标签模板不存在"}`。

### 4A.3 `POST /api/v1/labels/templates`（创建）

请求体**直接是 label JSON**（`{ "version", "name", "width_mm", "height_mm", "dpi", "background", "elements" }`），响应：

```json
{ "id": "239b8060bf66ac8b95d77df5afd48928" }
```

- 新 ID 由服务端生成（32 位十六进制）；不能指定 `builtin:` 前缀。
- 创建时校验模板中的图片（`image.src` 的 data URI 或 `file_id` 必须可解码、≤4 MiB），失败 `400 {"detail": "无法读取标签图片"}`；label 结构不合法 `422`（字段路径见错误表）；请求体是数组等非对象 → `422`。

### 4A.4 `PUT /api/v1/labels/templates/{id}`（更新）

请求体同创建（完整 label JSON，整份替换）。成功 `{ "ok": true }`。

- 内置模板 → `403 {"detail": "内置模板不可修改"}`
- 用户模板不存在、或 ID 不是 32 位十六进制 → `404 {"detail": "标签模板不存在"}`

### 4A.5 `DELETE /api/v1/labels/templates/{id}`（删除）

成功 `{ "ok": true }`；内置模板 → `403`，不存在 → `404`（同上）。删除后 `GET` 同一 ID 返回 `404`。

### 4A.6 用模板渲染 / 打印

- `POST /api/v1/labels/render` 与 `POST /api/labels/render`：请求体 `{ template_id, variables?, index?, scale?, printer?, settings? }`，`template_id` 与 `label` **互斥**（都给或都不给 → `422`）。
- `POST /api/v1/labels/print`（及内部 `/api/labels/print`）：同样支持 `template_id`（与 `label` 互斥，并遵守 `variables` / `records` 互斥）。

示例（内置模板预览）：

```bash
curl -s -X POST http://printer.local:8000/api/v1/labels/render \
  -H 'Content-Type: application/json' \
  -d '{"template_id":"builtin:fridge-food-50x40","variables":{"name":"红烧排骨","stored":"2026-12-19","best_before":"2026-12-22","note":"微波加热 2 分钟"}}' \
  -o fridge-food.png
```

### 4A.7 内置模板清单

共 **67** 个家庭场景模板，`id` 即 `builtin:<文件名>`；尺寸为 label 的 `width_mm × height_mm`（以 JSON 为准），变量列即 `sample_variables` 的键；**推荐型号**列为型号标识，实际队列名请取列表接口的 `recommended_printer_names`（例如 `Deli DL-720C` → 队列 `标签打印机`）。按 `BUILTIN_CATEGORIES`（安全警示 → 食品 → 厨房 → 冰箱 → 药品 → 收纳 → 衣物 → 家电 → 线材 → 文件 → 绿植宠物 → 儿童 → 通用）分组；带「可爱版」的模板在原版基础上加了 `frame` 花边。

**内置模板对应的耗材**（尺寸与边距从内置模板的实测值整理）：

- Deli DL-720C：热敏黑白 203 dpi，仅 **50×40** 标签纸（横版 50×40 / 竖版 40×50）；每边 ≥2 mm。
- Deli DL-750W：热敏黑白 203 dpi，仅 **100×100** 标签纸（打印机可 USB 直连打印服务器，也可经 9100 RAW 共享给 Windows，见 [docs/USB-PRINT-SERVER.md](docs/USB-PRINT-SERVER.md)），主要用于食品；实测左右每边 ≥1.5 mm（模板统一按 ≥3 mm 设计）。
- EPSON TM-C3520 Ver2：彩色喷墨 360 dpi，**30 mm 宽连续纸**（长度 25–120 mm）。
- EPSON LW-1000P：色带 **6 / 12 / 18 / 24 mm**（黑色），带宽方向每边 0.75 / 1 / 1.5 / 2 mm。

条码/二维码距边 ≥3 mm；文字 ≥6 pt。边距实测方法与按自己的耗材新增模板见 [docs/LABELS.md](docs/LABELS.md)。

> 安全警示类中的 GHS 化学品、锂电池 UN 编号与第 9 类危险品模板**仅作家庭标识**（黑白打印），正式标签需按 GB 30000 / IATA 等规则核对；`frame` / `icon` 元素的写法见第 6.9、6.10 节。

| id（`builtin:` 后） | 名称 | 尺寸 (mm) | 分类 | 耗材 | 推荐型号 | 变量 |
|---|---|---|---|---|---|---|
| `caution-strip-30x80` | 黄黑警示条 30×80 | 30 × 80 | 安全警示 | TM-C3520 30 mm × 80 mm 连续纸 | EPSON TM-C3520 Ver2 | `message` |
| `dg-class9-100x100` | 第 9 类危险品 100×100 | 100 × 100 | 安全警示 | DL-750W 100×100 标签纸 | Deli DL-750W | — |
| `electric-panel-100x100` | 配电箱警示 100×100 | 100 × 100 | 安全警示 | DL-750W 100×100 标签纸 | Deli DL-750W | `owner` `phone` |
| `fragile-100x100` | 易碎件 100×100 | 100 × 100 | 安全警示 | DL-750W 100×100 标签纸 | Deli DL-750W | — |
| `fragile-50x40` | 易碎 50×40 | 50 × 40 | 安全警示 | DL-720C 50×40 标签纸 | Deli DL-720C | — |
| `fragile-red-30x80` | 红色易碎贴 30×80 | 30 × 80 | 安全警示 | TM-C3520 30 mm × 80 mm 连续纸 | EPSON TM-C3520 Ver2 | — |
| `ghs-chemical-100x100` | GHS 化学品标签 100×100 | 100 × 100 | 安全警示 | DL-750W 100×100 标签纸 | Deli DL-750W | `product` `hazard` `precaution` `contact` |
| `hot-50x40` | 小心烫手 50×40 | 50 × 40 | 安全警示 | DL-720C 50×40 标签纸 | Deli DL-720C | — |
| `kids-no-touch-50x40` | 儿童勿碰 50×40 | 50 × 40 | 安全警示 | DL-720C 50×40 标签纸 | Deli DL-720C | — |
| `lithium-un3481-100x100` | 锂电池 UN 编号 100×100 | 100 × 100 | 安全警示 | DL-750W 100×100 标签纸 | Deli DL-750W | `un_number` `phone` |
| `no-fishing-100x100` | 禁止钓鱼 100×100 | 100 × 100 | 安全警示 | DL-750W 100×100 标签纸 | Deli DL-750W | — |
| `no-mix-cleaner-50x40` | 清洁剂勿混用 50×40 | 50 × 40 | 安全警示 | DL-720C 50×40 标签纸 | Deli DL-720C | `message` |
| `warning-red-30x60` | 红色警告 30×60 | 30 × 60 | 安全警示 | TM-C3520 30 mm × 60 mm 连续纸 | EPSON TM-C3520 Ver2 | `message` |
| `warning-sign-100x100` | 警示牌 100×100 | 100 × 100 | 安全警示 | DL-750W 100×100 标签纸 | Deli DL-750W | `message` |
| `allergen-100x100` | 过敏原警示 100×100 | 100 × 100 | 食品 | DL-750W 100×100 标签纸 | Deli DL-750W | `contains` `who` |
| `baby-food-100x100` | 宝宝辅食 100×100 | 100 × 100 | 食品 | DL-750W 100×100 标签纸 | Deli DL-750W | `month` `ingredients` `allergens` `made` |
| `baby-food-100x100-cute` | 宝宝辅食（可爱版） | 100 × 100 | 食品 | DL-750W 100×100 标签纸 | Deli DL-750W | `month` `ingredients` `allergens` `made` |
| `food-label-100x100` | 自制食品 100×100 | 100 × 100 | 食品 | DL-750W 100×100 标签纸 | Deli DL-750W | `name` `ingredients` `net_weight` `made` `shelf_life` `storage` `maker` |
| `gift-food-100x100` | 手作送礼标签 100×100 | 100 × 100 | 食品 | DL-750W 100×100 标签纸 | Deli DL-750W | `name` `wish` `maker` `date` `shelf_days` |
| `gift-food-100x100-cute` | 手作送礼标签（可爱版） | 100 × 100 | 食品 | DL-750W 100×100 标签纸 | Deli DL-750W | `name` `wish` `maker` `date` `shelf_days` |
| `jam-sauce-100x100` | 自制果酱标签 100×100 | 100 × 100 | 食品 | DL-750W 100×100 标签纸 | Deli DL-750W | `name` `batch` `made` `days` |
| `jam-sauce-100x100-cute` | 自制果酱（可爱版） | 100 × 100 | 食品 | DL-750W 100×100 标签纸 | Deli DL-750W | `name` `batch` `made` `days` |
| `meal-prep-100x100` | 备餐便当 100×100 | 100 × 100 | 食品 | DL-750W 100×100 标签纸 | Deli DL-750W | `dish` `date` `heat` `calories` `protein` |
| `nutrition-100x100` | 营养成分表 100×100 | 100 × 100 | 食品 | DL-750W 100×100 标签纸 | Deli DL-750W | `name` `energy` `energy_nrv` `protein` `protein_nrv` `fat` `fat_nrv` `carbs` `carbs_nrv` `sodium` `sodium_nrv` |
| `pantry-bulk-100x100` | 米面干货标签 100×100 | 100 × 100 | 厨房 | DL-750W 100×100 标签纸 | Deli DL-750W | `name` `bought` `expiry` `location` `url` |
| `spice-jar-color-30x40` | 调料罐彩色标签 30×40 | 30 × 40 | 厨房 | TM-C3520 30 mm × 40 mm 连续纸 | EPSON TM-C3520 Ver2 | `category` `name` `opened` |
| `spice-jar-color-30x40-cute` | 调料罐彩色标签（可爱版） 30×40 | 30 × 40 | 厨房 | TM-C3520 30 mm × 40 mm 连续纸 | EPSON TM-C3520 Ver2 | `category` `name` `opened` |
| `spice-jar-lw-12x40` | 调料罐色带标签 12×40 | 40 × 12 | 厨房 | LW-1000P 12 mm 色带 | EPSON LW-1000P(Network) | `name` |
| `freezer-bag-lw-24x60` | 冷冻分装 24×60 | 60 × 24 | 冰箱 | LW-1000P 24 mm 色带 | EPSON LW-1000P(Network) | `name` `portion` `frozen` |
| `freezer-food-100x100` | 冷冻食材 100×100 | 100 × 100 | 冰箱 | DL-750W 100×100 标签纸 | Deli DL-750W | `name` `portion` `frozen` `best_before` `thaw` |
| `fridge-food-50x40` | 冰箱食品 50×40 | 50 × 40 | 冰箱 | DL-720C 50×40 标签纸 | Deli DL-720C | `name` `stored` `best_before` `note` |
| `fridge-food-50x40-cute` | 冰箱食品（可爱版） | 50 × 40 | 冰箱 | DL-720C 50×40 标签纸 | Deli DL-720C | `name` `stored` `best_before` `note` |
| `leftover-box-50x40` | 剩菜保鲜盒 50×40 | 50 × 40 | 冰箱 | DL-720C 50×40 标签纸 | Deli DL-720C | `content` `stored` `days` |
| `leftover-box-50x40-cute` | 剩菜保鲜盒（可爱版） | 50 × 40 | 冰箱 | DL-720C 50×40 标签纸 | Deli DL-720C | `content` `stored` `days` |
| `leftover-week-100x100` | 剩菜一周标签 100×100 | 100 × 100 | 冰箱 | DL-750W 100×100 标签纸 | Deli DL-750W | `name` `stored` `deadline` |
| `medicine-50x40` | 药品 50×40 | 50 × 40 | 药品 | DL-720C 50×40 标签纸 | Deli DL-720C | `name` `indication` `dosage` `opened` `expiry` |
| `medicine-color-30x60` | 药品彩色标签 30×60 | 30 × 60 | 药品 | TM-C3520 30 mm × 60 mm 连续纸 | EPSON TM-C3520 Ver2 | `name` `effect` `dose` `opened` `expiry` |
| `medicine-info-100x100` | 家庭药品信息 100×100 | 100 × 100 | 药品 | DL-750W 100×100 标签纸 | Deli DL-750W | `name` `effect` `dose` `caution` `opened` `expiry` `who` |
| `medicine-lw-18x50` | 药品色带标签 18×50 | 50 × 18 | 药品 | LW-1000P 18 mm 色带 | EPSON LW-1000P(Network) | `name` `opened` `expiry` |
| `medicine-schedule-100x100` | 服药时间表 100×100 | 100 × 100 | 药品 | DL-750W 100×100 标签纸 | Deli DL-750W | `medicine` `purpose` `dose` `opened` `expiry` |
| `drawer-lw-18x60` | 抽屉收纳格 18×60 | 60 × 18 | 收纳 | LW-1000P 18 mm 色带 | EPSON LW-1000P(Network) | `name` `location` |
| `moving-box-100x100` | 搬家整理箱 100×100 | 100 × 100 | 收纳 | DL-750W 100×100 标签纸 | Deli DL-750W | `room` `box_no` `contents` `owner` |
| `storage-box-50x40` | 收纳箱 50×40 | 50 × 40 | 收纳 | DL-720C 50×40 标签纸 | Deli DL-720C | `box_name` `items` `location` |
| `storage-color-60x30` | 收纳盒彩色标签 60×30 | 60 × 30 | 收纳 | TM-C3520 30 mm × 60 mm 连续纸 | EPSON TM-C3520 Ver2 | `category` `contents` `location` `date` |
| `storage-list-100x100` | 收纳箱清单 100×100 | 100 × 100 | 收纳 | DL-750W 100×100 标签纸 | Deli DL-750W | `box_name` `box_no` `location` `items` `sealed` `qr_data` |
| `storage-list-100x100-cute` | 收纳箱清单（可爱版） 100×100 | 100 × 100 | 收纳 | DL-750W 100×100 标签纸 | Deli DL-750W | `box_name` `box_no` `location` `items` `sealed` `qr_data` |
| `clothes-box-50x40` | 衣物换季收纳 50×40 | 50 × 40 | 衣物 | DL-720C 50×40 标签纸 | Deli DL-720C | `season` `member` `size` `items` |
| `appliance-info-50x40` | 家电信息 50×40 | 50 × 40 | 家电 | DL-720C 50×40 标签纸 | Deli DL-720C | `brand` `model` `bought` `warranty` `service` `manual_url` |
| `filter-reminder-50x40` | 滤芯更换提醒 50×40 | 50 × 40 | 家电 | DL-720C 50×40 标签纸 | Deli DL-720C | `device` `replaced` `next` |
| `replace-reminder-100x100` | 更换提醒 100×100 | 100 × 100 | 家电 | DL-750W 100×100 标签纸 | Deli DL-750W | `device` `last` `next` `cycle` `spec` |
| `switch-lw-12x40` | 开关标签 12×40 | 40 × 12 | 家电 | LW-1000P 12 mm 色带 | EPSON LW-1000P(Network) | `purpose` |
| `cable-flag-lw-12x60` | 线缆旗形标签 12×60 | 60 × 12 | 线材 | LW-1000P 12 mm 色带 | EPSON LW-1000P(Network) | `cable_id` |
| `cable-mini-lw-6x30` | 细线小标 6×30 | 30 × 6 | 线材 | LW-1000P 6 mm 色带 | EPSON LW-1000P(Network) | `tag` |
| `file-folder-50x40` | 文件袋 50×40 | 50 × 40 | 文件 | DL-720C 50×40 标签纸 | Deli DL-720C | `category` `content` `year` `location` |
| `file-spine-lw-24x150` | 档案盒脊标 24×150 | 150 × 24 | 文件 | LW-1000P 24 mm 色带 | EPSON LW-1000P(Network) | `year` `category` `archive_name` `location` |
| `pet-food-30x60` | 宠物粮罐标签 30×60 | 30 × 60 | 绿植宠物 | TM-C3520 30 mm × 60 mm 连续纸 | EPSON TM-C3520 Ver2 | `pet` `name` `opened` `expiry` `daily` |
| `pet-food-30x60-cute` | 宠物粮罐标签（可爱版） 30×60 | 30 × 60 | 绿植宠物 | TM-C3520 30 mm × 60 mm 连续纸 | EPSON TM-C3520 Ver2 | `pet` `name` `opened` `expiry` `daily` |
| `plant-30x50` | 绿植标签 30×50 | 30 × 50 | 绿植宠物 | TM-C3520 30 mm × 50 mm 连续纸 | EPSON TM-C3520 Ver2 | `name` `water` `light` `planted` |
| `plant-30x50-cute` | 绿植标签（可爱版） 30×50 | 30 × 50 | 绿植宠物 | TM-C3520 30 mm × 50 mm 连续纸 | EPSON TM-C3520 Ver2 | `name` `water` `light` `planted` |
| `kids-name-30x50` | 儿童名字贴 30×50 | 30 × 50 | 儿童 | TM-C3520 30 mm × 50 mm 连续纸 | EPSON TM-C3520 Ver2 | `name` `class` `phone` |
| `kids-name-30x50-cute` | 儿童名字贴（可爱版） 30×50 | 30 × 50 | 儿童 | TM-C3520 30 mm × 50 mm 连续纸 | EPSON TM-C3520 Ver2 | `name` `class` `phone` |
| `name-sticker-lw-12x40` | 文具名字贴 12×40 | 40 × 12 | 儿童 | LW-1000P 12 mm 色带 | EPSON LW-1000P(Network) | `name` `class` |
| `return-address-50x40` | 家庭寄件地址 50×40 | 50 × 40 | 通用 | DL-720C 50×40 标签纸 | Deli DL-720C | `sender` `phone` `address` |
| `send-parcel-100x100` | 寄件安排卡 100×100 | 100 × 100 | 通用 | DL-750W 100×100 标签纸 | Deli DL-750W | `recipient` `phone` `address` `pickup_code` `courier` `note` |
| `send-parcel-50x40` | 寄件安排卡 50×40 | 50 × 40 | 通用 | DL-720C 50×40 标签纸 | Deli DL-720C | `recipient` `phone` `address` `pickup_code` `courier` `note` |
| `shipping-100x100` | 寄快递面单 100×100 | 100 × 100 | 通用 | DL-750W 100×100 标签纸 | Deli DL-750W | `recipient` `phone` `address` `sender` `sender_phone` `sender_address` `item` `note` `tracking` |
| `wifi-qr-50x40` | 访客 Wi-Fi 50×40 | 50 × 40 | 通用 | DL-720C 50×40 标签纸 | Deli DL-720C | `ssid` `password` `wifi_url` |

> 需要手工填写变量时，取上面的 `sample_variables` 键名（如 `fridge-food-50x40` → `name` / `stored` / `best_before` / `note`）构造 `variables` 或 `records`，不要沿用旧价签模板的 `price` / `sku` 键。旧零售/物流/仓储/活动类模板（`shelf-price-50x30`、`shipping-100x150` 等）已移到 `server/labels/builtin-retired/`，**不再加载**；id 与尺寸以 `GET /api/v1/labels/templates` 返回与 JSON 为准（模板版式可能微调）。

具体每个模板的 `sample_variables` 示例值可直接 `GET /api/v1/labels/templates` 查看，或 `GET /api/v1/labels/templates/builtin:<id>` 取 label 原样复制。

---

## 5. 作业
### 5.1 `GET /api/v1/jobs/{job_id}`

```json
{
  "job_id": "j_2d5e5038b179a14913c2c223fd3c2235",
  "file_name": "冰箱食品 50×40",
  "printer": "标签打印机",
  "status": "done",
  "pages": 1,
  "submitted_at": "2026-12-18T22:27:59.145674+00:00",
  "error": null
}
```

| 字段 | 说明 |
|---|---|
| `file_name` | 文档作业为上传文件名；标签作业为标签的 `name` |
| `status` | `spooling`（已入队）→ `printing` → `done`；异常 `error`（`error` 字段为原因）；`cancelled`；`unknown`（打印机已改名或不存在，`error` = `打印机已改名或不存在`，作业记录保留、无法再刷新状态） |
| `pages` / `sheets` | `pages` 为本次作业的页（张）数；标签作业每条记录一个作业，`copies` 已计入 `pages` |
| `submitted_at` | 提交时间（ISO 8601，带时区偏移，如 `2026-12-18T22:27:59.145674+00:00`） |
| `error` | 失败原因；成功时为 `null`；`unknown` 时为 `打印机已改名或不存在` |
| `job_id` 不存在 | `404 {"detail": "打印作业不存在"}` |

轮询建议：`spooling`/`printing` 时每 1–2 秒查询一次，`done`/`error`/`cancelled`/`unknown` 停止。

> 队列被改名或删除后，凭 `printer` 名去找队列会失败：这类作业从 `spooling`/`printing` 变为 `unknown`；请在 `GET /api/v1/jobs/{job_id}` 里按 `job_id` 查历史，或改用新队列名重新提交。

### 5.2 `DELETE /api/v1/jobs/{job_id}`

取消作业：`{"ok": true}`。可能的错误：

| 状态码 | `detail` | 原因 |
|---|---|---|
| `404` | `打印作业不存在` | `job_id` 不存在 |
| `409` | `作业已结束或当前无法取消` | 已是 `done` / `error` / `cancelled` / `unknown`，或已提交给驱动无法撤回 |
| `409` | `打印机已改名或不存在，无法取消` | 作业的 `printer` 队列已改名或删除 |

---

## 6. 标签模板 JSON（`label`）完整字段

### 6.1 顶层

| 字段 | 类型 | 默认 | 取值范围 | 说明 |
|---|---|---|---|---|
| `version` | integer | `1` | 仅 `1` | 模板格式版本 |
| `name` | string | **必填** | 1…256 字符 | 模板名称（仅展示；打印作业的 `file_name` 取此值） |
| `width_mm` | number | **必填** | 0 < x ≤ 3276.7 | 标签宽度（毫米） |
| `height_mm` | number | **必填** | 0 < x ≤ 3276.7 | 标签高度（毫米） |
| `dpi` | integer | `300` | 1…2400 | 渲染分辨率（推荐 203 / 300 / 600）；打印作业的 `pages`/`sheets` 也与 `copies` 相关，与 `dpi` 无关 |
| `background` | string | `"#ffffff"` | `#rrggbb`（6 位十六进制，**不支持 null**） | 标签底色 |
| `elements` | array | `[]` | 0…1000 个元素，元素 `id` 不得重复 | 按数组顺序绘制（后面的覆盖前面的） |

**严格校验：** 顶层与元素对象都 **`extra="forbid"` 且严格类型**——出现未知字段、把数字写成字符串（`"40"`）、颜色写成 `white` 等都会返回 `422`，`detail` 含出错字段路径，例如 `请求参数缺失或无效（label.width_mm）`、`（label.elements.0.text.rotate）`。

### 6.2 元素公共字段

所有元素都支持：

| 字段 | 类型 | 默认 | 取值范围 | 说明 |
|---|---|---|---|---|
| `id` | string | **必填** | 1…128 字符，同一模板内不得重复 | 元素唯一 ID |
| `type` | string | **必填** | `text` \| `barcode` \| `qrcode` \| `image` \| `rect` \| `line` \| `frame` \| `icon` | 元素类型（`frame` 见 6.9，`icon` 见 6.10） |
| `x_mm` / `y_mm` | number | **必填** | -3276.7 … 3276.7 | 左上角坐标（毫米，原点为标签左上角） |
| `w_mm` / `h_mm` | number | **必填**（`line` 除外） | 0 < x ≤ 3276.7 | 元素宽高（毫米） |
| `rotate` | integer | `0` | 仅 `0` / `90` / `180` / `270` | 旋转（其他角度 422） |

`line` 只用 `x2_mm`、`y2_mm` 表示终点，没有 `rotate`。

### 6.3 `text`

| 字段 | 类型 | 默认 | 取值范围 | 说明 |
|---|---|---|---|---|
| `text` | string | **必填** | 0…10000 字符，可含 `{{变量}}` | 显示文本（`\n` 用于换行） |
| `font_size_pt` | number | `12` | 0 < x ≤ 1000 | 字号（磅） |
| `bold` | boolean | `false` | | 粗体 |
| `italic` | boolean | `false` | | 斜体 |
| `align` | string | `"left"` | `left` \| `center` \| `right` | 水平对齐（在元素框内） |
| `valign` | string | `"top"` | `top` \| `middle` \| `bottom` | 垂直对齐 |
| `color` | string | `"#000000"` | `#rrggbb` | 文字颜色 |
| `font` | string | `"sans"` | `sans` \| `serif` \| `mono` | 字体族（Windows：雅黑/宋体/等线；Linux：Noto/DejaVu 回退） |
| `wrap` | boolean | `true` | | 超出宽度自动换行 |
| `shrink_to_fit` | boolean | `false` | | 放不下时自动缩小字号直到放进元素框 |

### 6.4 `barcode`

| 字段 | 类型 | 默认 | 取值范围 | 说明 |
|---|---|---|---|---|
| `symbology` | string | **必填** | `code128` \| `ean13` \| `ean8` \| `upca` \| `code39` \| `itf` | 条码类型 |
| `data` | string | **必填** | 0…4096 字符，可含 `{{变量}}` | 条码数据。EAN-13 需 12 位（自动补校验位）或 13 位（校验位正确）；EAN-8 / UPC-A 同理；数据无效 → `400` |
| `show_text` | boolean | `true` | | 条码下方是否显示明文 |

### 6.5 `qrcode`

| 字段 | 类型 | 默认 | 取值范围 | 说明 |
|---|---|---|---|---|
| `data` | string | **必填** | 0…4096 字符，可含 `{{变量}}` | 二维码内容（文本 / URL） |
| `ecc` | string | `"M"` | `L` \| `M` \| `Q` \| `H` | 纠错等级（H 最耐损、容量最小） |

### 6.6 `image`

| 字段 | 类型 | 默认 | 取值范围 | 说明 |
|---|---|---|---|---|
| `src` | string | **必填** | `data:image/...;base64,...` 或 `file_id`（如 `f_89bd0b90...`，来自 `POST /api/files`） | 图片来源；两种写法都可直接渲染 |
| `fit` | string | `"contain"` | `contain` \| `cover` \| `stretch` | `contain` 完整显示（留白）、`cover` 铺满裁切、`stretch` 拉伸 |

### 6.7 `rect`

| 字段 | 类型 | 默认 | 取值范围 | 说明 |
|---|---|---|---|---|
| `stroke_mm` | number | `0.3` | 0 … 3276.7（0 = 无边框） | 线宽（毫米） |
| `stroke` | string | `"#000000"` | `#rrggbb` | 边框颜色 |
| `fill` | string \| null | `null` | `#rrggbb` 或 `null` | 填充颜色，null = 透明 |
| `radius_mm` | number | `0` | 0 … 3276.7 | 圆角半径（建议 ≤ 短边一半） |

### 6.8 `line`

| 字段 | 类型 | 默认 | 取值范围 | 说明 |
|---|---|---|---|---|
| `x2_mm` / `y2_mm` | number | **必填** | -3276.7 … 3276.7 | 终点坐标（毫米）；起点为 `x_mm` / `y_mm` |
| `stroke_mm` | number | `0.3` | 0 < x ≤ 3276.7 | 线宽（毫米） |
| `stroke` | string | `"#000000"` | `#rrggbb` | 线条颜色 |
### 6.9 `frame`（花边 / 警示纹）

`frame` 画在元素框**内侧**，不会超出 `x/y/w/h`，距标签边要求与其他元素相同。由服务端按设备 DPI 程序绘制，不依赖字体，不会缺字。

> **放到 `elements` 的最前面**（数组里越靠后越在上层），否则花纹会压在文字上。

| 字段 | 类型 | 默认 | 取值范围 | 说明 |
|---|---|---|---|---|
| `pattern` | string | **必填** | 见下 | 花纹样式 |
| `size_mm` | number | `3` | 2 … 8 | 花纹单元大小（mm）：沿四边按边长均分、四角对齐；`hazard` 的条纹宽度也由它决定 |
| `stroke_mm` | number | `0.4` | 0 … 3276.7 | 线宽（mm），设备 DPI 下至少 1 像素 |
| `radius_mm` | number | `0` | 0 … 3276.7 | 圆角，用于 `ticket`（缺角）与 `double-round`（双圆角框） |
| `color` | string | `"#000000"` | `#rrggbb` | 花纹颜色（热敏 / 色带机只用黑色） |
| `color2` | string \| null | `null` | `#rrggbb` 或 `null` | `hazard` / `chevron` 的间隔色；默认透明（与底色一致） |

| `pattern` | 效果 | 备注 |
|---|---|---|
| `scallop` | 扇贝 / 波浪花边（外凸圆齿） | |
| `wave` | 波浪细线 | |
| `dots` | 一串圆点 | 小标签建议 `size_mm` 2–2.5 |
| `stitch` | 缝线虚线 | |
| `hearts` | 爱心（程序绘制的多边形） | |
| `stars` | 五角星 | |
| `flowers` | 小花（六片花瓣 + 花心） | |
| `ticket` | 票券缺角框 | 用 `radius_mm` 控制缺角 |
| `double-round` | 双线圆角框 | `radius_mm` 控制圆角 |
| `hazard` | 45° 警示斜纹 | **整块斜纹**：当 `size_mm ≥ 短边/2` 时用 `color` 填满整个框，适合做标签顶 / 底部的黑白或双色警示条；小于短边一半时是带宽 `size_mm` 的斜纹框（中间透明） |
| `chevron` | 折线（人字）纹 | 与 `hazard` 相同的带宽规则，间隔色用 `color2` |

示例（底部整块警示条 + 外圈斜纹框）：

```json
{ "id": "strip",  "type": "frame", "pattern": "hazard", "x_mm": 8,  "y_mm": 83, "w_mm": 84, "h_mm": 11,
  "size_mm": 5.5, "stroke_mm": 0.4, "color": "#000000" },
{ "id": "border", "type": "frame", "pattern": "hazard", "x_mm": 4,  "y_mm": 4,  "w_mm": 92, "h_mm": 92,
  "size_mm": 3,   "stroke_mm": 0.4, "radius_mm": 0, "color": "#ffffff", "color2": "#000000" }
```

### 6.10 `icon`（警示 / 包装 / 危险品图形）

`icon` 是程序绘制或内嵌的位图图形，按设备 DPI 重新采样，保持宽高比居中于元素框；与 `text` 一样支持 `rotate`。

| 字段 | 类型 | 默认 | 取值范围 | 说明 |
|---|---|---|---|---|
| `name` | string | **必填** | 见下表 | 图形名称 |
| `color` | string | `"#000000"` | `#rrggbb` | 前景 / 线框颜色。GHS 与 `dg-*` 中原本为红色 / 深色的部分都映射成这个颜色（`#000000` 即黑框版，热敏机用） |
| `fill` | string \| null | `null` | `#rrggbb` 或 `null` | 底色。`null` = 透明；与 `color` 相同（如 `#000000`）时图形反白（黑底白图） |

| 分组 | `name` | 图形 |
|---|---|---|
| 一般警示 | `warning` | 三角感叹号（注意） |
| | `exclamation` | 圆形感叹号 |
| | `electric` | 三角闪电（有电危险） |
| | `hot` | 三角热气（小心烫手） |
| | `info` | 圆形 i |
| | `fire` | 火焰（易燃） |
| 禁止标志 | `prohibit` | 禁止圈 + 斜杠（空圈，叠在下面任何一个上面） |
| | `no-touch` | 禁止触摸（已含圈） |
| | `fish` | 鱼 + 钩（禁止钓鱼） |
| | `cigarette` | 香烟（禁止吸烟） |
| | `dog` | 狗（禁止宠物） |
| | `food` | 餐盘（禁止饮食） |
| | `camera` | 相机（禁止拍照） |
| | `hand` | 手掌（禁止入内 / 触摸） |
| | `walk` | 行人（禁止通行） |
| 包装储运 | `fragile` | 易碎酒杯 |
| | `keep-dry` | 雨伞（防潮） |
| | `this-way-up` | 向上箭头 |
| | `no-stack` | 禁止堆码 |
| | `no-trample` | 禁止踩踏 |
| | `handle-with-care` | 小心轻放（手托） |
| GHS 象形图 | `ghs01` | 爆炸物 |
| | `ghs02` | 易燃 |
| | `ghs03` | 氧化性 |
| | `ghs04` | 压缩气体 |
| | `ghs05` | 腐蚀性 |
| | `ghs06` | 急性毒性（骷髅） |
| | `ghs07` | 感叹号（刺激性） |
| | `ghs08` | 健康危害 |
| | `ghs09` | 环境危害 |
| 危险品运输 | `dg-2.1` | 易燃气体 |
| | `dg-3` | 易燃液体 |
| | `dg-6.1` | 毒性（POISON） |
| | `dg-8` | 腐蚀性（CORROSIVE） |
| | `dg-9` | 杂项 9 类 |
| | `dg-9a` | 锂电池 9A |
| | `cargo-aircraft-only` | 仅限货机 |
| | `lithium-battery` | 电池起火（锂电池标记） |

- 「禁止 xx」用**两层**：先放下层图形（`fish`、`cigarette` 等，`fill` 留空），再在上面叠同位置的 `prohibit`：

  ```json
  { "id": "sign_fish",    "type": "icon", "name": "fish",     "x_mm": 31, "y_mm": 22, "w_mm": 38, "h_mm": 38 },
  { "id": "sign_prohibit", "type": "icon", "name": "prohibit", "x_mm": 28, "y_mm": 19, "w_mm": 44, "h_mm": 44 }
  ```

- GHS 标准样式为白底菱形细边框 + 黑色符号（彩色打印时边框为红色，`color` 设为 `#000000` 即黑框版）。图形来自公有领域素材（GHS 象形图来自 UNECE 图形，`dg-*` 来自 Wikimedia Commons 的公有领域文件，`lithium-battery` 与一般警示图标由本项目程序绘制），来源与许可见 `server/labels/icons/README.md`。
- 黑白输出、自行缩放都**不代表**符合法规：化学品标签须按 GB 30000 核对，运输标签须按 IATA / 承运人要求核对。内置的 `ghs-chemical-100x100`、`lithium-un3481-100x100`、`dg-class9-100x100` 只作家庭标识。

### 6.11 变量替换

## 7. 错误与常见问题

| HTTP | `detail` 示例 | 原因 / 处理 |
|---|---|---|
| 400 | `请用 multipart/form-data 上传文件` | `/api/v1/print` 必须用 multipart（`Content-Type: application/json` 会得到此错误） |
| 400 | `请提交一个 file、printer 和可选 settings` | 缺 `printer` 字段，或出现 `file`/`printer`/`settings` 之外的字段、同一字段重复 |
| 400 | `上传格式无效` / `打印设置 JSON 无效` | multipart 解析失败；或 `settings` 不是合法 JSON 对象 |
| 400 | `打印机不支持所选纸张` / `打印机不支持双面打印` / `打印机不支持所选分辨率` | 按 3.2 的能力对象校验参数 |
| 400 | `请指定打印机` | 标签打印未给 `printer` 或为空串 |
| 400 | `条码“sku_bar”数据无效：校验位不正确` / `需要 12 位数据，或包含校验位的 13 位数字` | EAN/UPC 数据位数或校验位不符 |
| 400 | `标签尺寸超出打印机自定义纸张范围` | 标签宽高超出自定义纸张 `min/max` |
| 400 | `记录序号超出范围` | `render?index=` 超出 `records` 长度 |
| 401 | `API 令牌无效或缺失` | 配置了 `WINPRINT_API_TOKEN`：补 `Authorization: Bearer <token>`（响应头 `WWW-Authenticate: Bearer`） |
| 404 | `打印机不存在` | `printer` 名称拼错、队列已改名或删除，或被虚拟队列过滤（`kind` 见 2.1）；用 `GET /api/v1/printers` 的 `name` 原样核对 |
| 404 | `打印作业不存在` | `job_id` 不存在 |
| 404 | `标签模板不存在` | `template_id` 不存在，或不是 32 位十六进制 |
| 409 | `作业已结束或当前无法取消` | 取消时机太晚（已 `done`/`error`/`cancelled`/`unknown`） |
| 409 | `打印机已改名或不存在，无法取消` | 作业的 `printer` 队列已改名或删除（该作业状态通常为 `unknown`，见 5.1） |
| 409 | `该批次已提交或中断，请核对已提交及不确定的作业，不能自动重试` | 同 `Idempotency-Key` 重试仍在进行/已中断的批次（见 4.4），响应附 `batch_id`/`job_ids`/`items` |
| 500 | `服务器处理请求失败` | 未预期异常（标签图片读取失败等在标签接口为 `400 无法读取标签图片`） |
| 502 | `批量打印中断，请核对已提交和当前作业，勿直接重试整批` | 批量部分失败（见 4.4），附 `batch_id`/`job_ids`/`failed_index`/`attempted_job_id`/`items` |
| 502 | `打印已提交但批次状态保存失败，请核对作业，勿直接重试` | 批次状态写盘失败 |
| 403 | `内置模板不可修改` | 对内建模板执行 `PUT` / `DELETE`（见 4A） |
| 400 | `标签渲染尺寸过大` / `标签元素“id”尺寸过大` / `批量标签渲染像素总数超过限制，请分批打印` / `标签图片超过 4 MiB` | 大小限制（见 4.3） |
| 400 | `条码“id”过窄，请增加宽度或提高分辨率` / `条码“id”高度过小，请增加高度` / `二维码“id”尺寸过小，无法显示` | 该设备 DPI 下条码/二维码空间不足（见 4.6） |
| 400 | `元素“b”超出打印机可打印区域，将被裁切；请移动或缩小条码` | 标签打印时条码/二维码越出可打印区（见 4.6） |
| 413 | `上传文件超过大小限制` | 超过 `WINPRINT_MAX_UPLOAD_MB` |
| 422 | `请求参数缺失或无效（label.width_mm）` | JSON 校验失败：括号内是字段路径（如 `label.elements.0.text.rotate`）；`template_id` 与 `label` 同时/都未提供、`variables` 与 `records` 同时提供时括号为空 `（ ）` |
| 500 | `服务器处理请求失败` | 未预期异常，查看服务日志 |
| 502 | `无法查询打印机状态` / 上游 IPP 错误 | 打印机离线、驱动/网络异常；可先 `?refresh=1` 重读能力再重试 |

排查建议：先 `GET /api/v1/printers` 看 `status`（队列改名后看到的是新名字，作业记录里的旧 `printer` 会变 `unknown`），再 `POST /api/v1/labels/render` 单独验证标签，最后看 `GET /api/v1/jobs/{job_id}` 的 `error`。

---

## 8. 示例

以下示例中 `$BASE` 为 `http://printer.local:8000`；若配置了 Token，加上 `Authorization: Bearer <token>`。示例里的 `TPL_ID` 是服务端创建的模板 ID（32 位十六进制，创建时返回）。

### 8.1 curl

```bash
BASE=http://printer.local:8000
TOKEN=   # 配置了 WINPRINT_API_TOKEN 时填写
TPL_ID=44b78cb97e68fb0c4906d9d90b2ac723   # 由模板创建接口返回

# 1) 打印机列表
curl -s "$BASE/api/v1/printers" ${TOKEN:+-H "Authorization: Bearer $TOKEN"}

# 2) 上传并打印（multipart，settings 为 JSON 字符串）
curl -s -X POST "$BASE/api/v1/print" \
  ${TOKEN:+-H "Authorization: Bearer $TOKEN"} \
  -F "file=@./invoice.pdf" \
  -F "printer=文档打印机" \
  -F 'settings={"paper_id":9,"duplex":"long","color":"mono","copies":2}'
# => {"job_id":"j_a4615c750a010b3bac3a02916d4e0a2c","status":"done"}

# 3) 标签打印（单条；variables 与 records 只能给一个；批量建议带 Idempotency-Key）
curl -s -X POST "$BASE/api/v1/labels/print" \
  ${TOKEN:+-H "Authorization: Bearer $TOKEN"} \
  -H 'Idempotency-Key: shelf-2026-12-19-001' \
  -H 'Content-Type: application/json' \
  -d "{\"printer\":\"标签打印机\",\"template_id\":\"$TPL_ID\",
       \"variables\":{\"name\":\"冰箱食品 50×40\",\"stored\":\"12-19\",\"best_before\":\"12-22\",\"note\":\"开封\"}}"
# => {"batch_id":"b_...","job_ids":["j_..."],"records":1,"sheets":1,"warnings":[],"adjustments":[],
#     "job_availability":{"j_...":true}}

# 4) 标签渲染预览（第 1 条记录）
curl -s -X POST "$BASE/api/v1/labels/render?index=0" \
  ${TOKEN:+-H "Authorization: Bearer $TOKEN"} \
  -H 'Content-Type: application/json' \
  -d "{\"template_id\":\"$TPL_ID\",\"variables\":{\"name\":\"冰箱食品 50×40\",\"stored\":\"12-19\",\"best_before\":\"12-22\",\"note\":\"开封\"}}" \
  -o fridge.png

# 5) 查询 / 取消作业
curl -s "$BASE/api/v1/jobs/j_1234" ${TOKEN:+-H "Authorization: Bearer $TOKEN"}
curl -s -X DELETE "$BASE/api/v1/jobs/j_1234" ${TOKEN:+-H "Authorization: Bearer $TOKEN"}
```

### 8.2 Python（requests）

```python
import time

import requests

BASE = "http://printer.local:8000"
TOKEN = ""  # 配置了 WINPRINT_API_TOKEN 时填写
TPL_ID = "44b78cb97e68fb0c4906d9d90b2ac723"  # 由模板创建接口返回
HEADERS = {"Authorization": f"Bearer {TOKEN}"} if TOKEN else {}

# 打印机列表（队列名多为位置名，型号看 driver/model，kind 为 label 的是标签机）
printers = requests.get(f"{BASE}/api/v1/printers", headers=HEADERS, timeout=10).json()

# 上传并打印（settings 以 JSON 字符串放进表单）
with open("invoice.pdf", "rb") as fh:
    resp = requests.post(
        f"{BASE}/api/v1/print",
        headers=HEADERS,
        files={"file": ("invoice.pdf", fh, "application/pdf")},
        data={
            "printer": "文档打印机",
            "settings": '{"paper_id": 9, "duplex": "long", "color": "mono", "copies": 2}',
        },
        timeout=60,
    )
resp.raise_for_status()
job_id = resp.json()["job_id"]

# 标签批量打印（records 与 variables 二选一；copies 对每张标签生效）
label_resp = requests.post(
    f"{BASE}/api/v1/labels/print",
    headers={**HEADERS, "Idempotency-Key": f"shelf-{int(time.time())}"},
    json={
        "printer": "标签打印机",
        "template_id": TPL_ID,
        "records": [
            {"name": "冰箱食品 50×40", "stored": "12-19", "best_before": "12-22", "note": "开封"},
            {"name": "剩菜：红烧肉", "stored": "12-19", "best_before": "12-21", "note": "盒子 1"},
        ],
        "copies": 1,
    },
    timeout=60,
)
label_resp.raise_for_status()
print(label_resp.json())  # {"batch_id": "b_...", "job_ids": ["j_...", "j_..."], "records": 2, "sheets": 2,
                          #  "warnings": [], "adjustments": []}

# 渲染预览（records 第 index 条，默认 0）
png = requests.post(
    f"{BASE}/api/v1/labels/render",
    params={"index": 0},
    headers=HEADERS,
    json={"template_id": TPL_ID,
          "variables": {"name": "冰箱食品 50×40", "stored": "12-19", "best_before": "12-22", "note": "开封"}},
    timeout=30,
).content
with open("label.png", "wb") as out:
    out.write(png)

# 轮询作业
print(requests.get(f"{BASE}/api/v1/jobs/{job_id}", headers=HEADERS, timeout=10).json())
```

### 8.3 PowerShell（`Invoke-RestMethod`，Windows PowerShell 5.1）

Windows PowerShell 5.1 的 `-Form` 参数不存在，multipart 需要手工拼接；JSON 请求要显式 UTF-8 编码，否则中文会乱码。

```powershell
$Base  = 'http://printer.local:8000'
$Token = ''   # 配置了 WINPRINT_API_TOKEN 时填写
$TplId = '44b78cb97e68fb0c4906d9d90b2ac723'   # 由模板创建接口返回
$Headers = @{}
if ($Token) { $Headers['Authorization'] = "Bearer $Token" }

# 1) 打印机列表
Invoke-RestMethod -Uri "$Base/api/v1/printers" -Headers $Headers | Format-Table name, status, kind

# 2) 标签打印（JSON 用 UTF-8 字节发送；variables 与 records 只能给一个）
$body = @{
    printer     = '标签打印机'
    template_id = $TplId
    variables   = @{ name = '冰箱食品 50×40'; stored = '12-19'; best_before = '12-22'; note = '开封' }
    copies      = 1
} | ConvertTo-Json -Depth 6
$json = [System.Text.Encoding]::UTF8.GetBytes($body)
$Headers['Idempotency-Key'] = 'shelf-2026-12-19-001'   # 批量打印建议的幂等键
$jobs = Invoke-RestMethod -Uri "$Base/api/v1/labels/print" -Method Post -Headers $Headers `
          -ContentType 'application/json; charset=utf-8' -Body $json
$jobs | ConvertTo-Json -Depth 4   # batch_id / job_ids / records / sheets / warnings / adjustments

# 3) 上传并打印（PS 5.1 手工 multipart）
$file     = Get-Item 'C:\temp\invoice.pdf'
$settings = '{"paper_id":9,"duplex":"long","color":"mono","copies":2}'
$boundary = [guid]::NewGuid().ToString()
$nl = "`r`n"
$sb = New-Object System.Text.StringBuilder
[void]$sb.Append("--$boundary$nl")
[void]$sb.Append("Content-Disposition: form-data; name=`"file`"; filename=`"$($file.Name)`"$nl")
[void]$sb.Append("Content-Type: application/pdf$nl$nl")
[void]$sb.Append([System.IO.File]::ReadAllText($file.FullName, [System.Text.Encoding]::GetEncoding(28591)))
[void]$sb.Append($nl)
[void]$sb.Append("--$boundary$nl")
[void]$sb.Append("Content-Disposition: form-data; name=`"printer`"$nl$nl")
[void]$sb.Append('文档打印机').Append($nl)
[void]$sb.Append("--$boundary$nl")
[void]$sb.Append("Content-Disposition: form-data; name=`"settings`"$nl$nl")
[void]$sb.Append($settings).Append($nl)
[void]$sb.Append("--$boundary--$nl")
$bytes = [System.Text.Encoding]::GetEncoding(28591).GetBytes($sb.ToString())

$print = Invoke-RestMethod -Uri "$Base/api/v1/print" -Method Post -Headers $Headers `
           -ContentType "multipart/form-data; boundary=$boundary" -Body $bytes
$print.job_id

# 4) 查询 / 取消
Invoke-RestMethod -Uri "$Base/api/v1/jobs/$($print.job_id)" -Headers $Headers
Invoke-RestMethod -Uri "$Base/api/v1/jobs/$($print.job_id)" -Method Delete -Headers $Headers
```

> PowerShell 7+ 可改用 `Invoke-RestMethod -Form @{ file = $file; printer = '...'; settings = '...' }`，无需手工拼接。
> 大文件（> 数十 MB）在 PS 5.1 用方案 3 会占用较多内存，建议用 curl 或 Python。

### 8.4 JavaScript（fetch，浏览器 / Node 18+）

```js
const BASE = "http://printer.local:8000";
const TOKEN = ""; // 配置了 WINPRINT_API_TOKEN 时填写
const TPL_ID = "44b78cb97e68fb0c4906d9d90b2ac723"; // 由模板创建接口返回
const headers = TOKEN ? { Authorization: `Bearer ${TOKEN}` } : {};

// 打印机列表
const printers = await (await fetch(`${BASE}/api/v1/printers`, { headers })).json();

// 上传并打印：浏览器里可直接用 FormData（无需手动设置 Content-Type）
const form = new FormData();
form.append("file", fileInput.files[0]);          // <input type="file" id="fileInput">
form.append("printer", "文档打印机");
form.append("settings", JSON.stringify({ paper_id: 9, duplex: "long", color: "mono", copies: 2 }));
const printed = await (await fetch(`${BASE}/api/v1/print`, { method: "POST", headers, body: form })).json();

// 标签打印（批量）
const labelResp = await fetch(`${BASE}/api/v1/labels/print`, {
  method: "POST",
  headers: { ...headers, "Content-Type": "application/json", "Idempotency-Key": "shelf-2026-12-19-001" },
  body: JSON.stringify({
    printer: "标签打印机",
    template_id: TPL_ID,
    records: [
      { name: "冰箱食品 50×40", stored: "12-19", best_before: "12-22", note: "开封" },
      { name: "剩菜：红烧肉", stored: "12-19", best_before: "12-21", note: "盒子 1" },
    ],
  }),
});
const result = await labelResp.json();            // { batch_id, job_ids, records, sheets, warnings, adjustments }
console.log(result);

// 渲染预览 → Blob URL 显示
const png = await fetch(`${BASE}/api/v1/labels/render?index=0`, {
  method: "POST",
  headers: { ...headers, "Content-Type": "application/json" },
  body: JSON.stringify({ template_id: TPL_ID,
                         variables: { name: "冰箱食品 50×40", stored: "12-19", best_before: "12-22", note: "开封" } }),
}).then((r) => r.blob());

// 查询作业
const job = await (await fetch(`${BASE}/api/v1/jobs/${printed.job_id}`, { headers })).json();
```

> 注意：浏览器直接跨域调用需要服务端允许 CORS；同源部署（与本页同一地址）时无此问题。

---

{ "id": "frame", "type": "rect", "x_mm": 4.5, "y_mm": 4.5, "w_mm": 41, "h_mm": 21,
      "stroke_mm": 0.3, "stroke": "#000000", "fill": null, "radius_mm": 1.5 },
    { "id": "name", "type": "text", "x_mm": 6, "y_mm": 6, "w_mm": 38, "h_mm": 7,
      "text": "{{name}}", "font_size_pt": 11, "bold": true, "font": "sans",
      "align": "left", "valign": "middle", "wrap": true, "shrink_to_fit": true },
    { "id": "price", "type": "text", "x_mm": 6, "y_mm": 13.5, "w_mm": 38, "h_mm": 6,
      "text": "¥{{price}}", "font_size_pt": 16, "bold": true, "color": "#c00000",
      "align": "right", "valign": "middle", "shrink_to_fit": true },
    { "id": "sku_bar", "type": "barcode", "x_mm": 7.5, "y_mm": 11, "w_mm": 35, "h_mm": 14.5,
      "symbology": "code128", "data": "{{sku}}", "show_text": true }
  ]
}
```

> 条码使用 Code128 而不是 EAN-13：打印机按真实 DPI 生成条码时会强制 EAN 的最小模块与静区，5 cm 宽标签很难同时满足“距边 ≥4 mm + 条高 ≥ 约 2.3 cm”，Code128 更稳妥。要 EAN 时请给足宽度（≥ 39 mm）并接受 `400 条码“id”高度过小` 时加大高度。
## 9. 完整标签模板示例

以下三个模板都按“元素距纸张边缘 ≥ 4.5 mm”设计，可在 mock 后端直接 `POST /api/v1/labels/print` 得到 200（硬件边距更小的设备同样适用；实体机常见 3–5 mm）。

### 9.1 货架价签（50 × 30 mm，300 dpi）

所有元素距纸张边缘 ≥ 4.5 mm（mock 的硬件边距为 4.2 mm，实体机常见 3–5 mm）。

```json
{
  "version": 1,
  "name": "货架价签 50x30",
  "width_mm": 50, "height_mm": 30, "dpi": 300,
  "background": "#ffffff",
  "elements": [
    { "id": "frame", "type": "rect", "x_mm": 4.5, "y_mm": 4.5, "w_mm": 41, "h_mm": 21,
      "stroke_mm": 0.3, "stroke": "#000000", "fill": null, "radius_mm": 1.5 },
    { "id": "name", "type": "text", "x_mm": 6, "y_mm": 6, "w_mm": 38, "h_mm": 7,
      "text": "{{name}}", "font_size_pt": 11, "bold": true, "font": "sans",
      "align": "left", "valign": "middle", "wrap": true, "shrink_to_fit": true },
    { "id": "price", "type": "text", "x_mm": 6, "y_mm": 13.5, "w_mm": 38, "h_mm": 6,
      "text": "¥{{price}}", "font_size_pt": 16, "bold": true, "color": "#c00000",
      "align": "right", "valign": "middle", "shrink_to_fit": true },
    { "id": "sku_bar", "type": "barcode", "x_mm": 7.5, "y_mm": 11, "w_mm": 35, "h_mm": 14.5,
      "symbology": "code128", "data": "{{sku}}", "show_text": true }
  ]
}
```

> 条码用 Code128 而不是 EAN-13：打印机按真实 DPI 生成时 EAN 有最小模块宽与静区、条高要求，5 cm 宽标签很难同时满足“距边 ≥4 mm + 条高 ≥ 约 2.3 cm”，Code128 更稳妥。若必须 EAN-13，请给足宽度（≥ 39 mm），并按 `400 条码“id”高度过小` 的提示加高。

### 9.2 快递 / 物流面单（100 × 150 mm，300 dpi）

变量：`carrier`（快递公司）、`order_no`、`receiver` / `phone` / `address`（收件人）、`sender`、`weight`（kg）、`sort_code`（分拣码）、`tracking_no`（运单号）。所有元素距边 ≥ 4.5 mm。

```json
{
  "version": 1,
  "name": "快递面单 100x150",
  "width_mm": 100, "height_mm": 150, "dpi": 300,
  "background": "#ffffff",
  "elements": [
    { "id": "frame", "type": "rect", "x_mm": 4.5, "y_mm": 4.5, "w_mm": 91, "h_mm": 141,
      "stroke_mm": 0.4, "stroke": "#000000", "fill": null, "radius_mm": 0 },
    { "id": "carrier", "type": "text", "x_mm": 6.5, "y_mm": 6.5, "w_mm": 60, "h_mm": 10,
      "text": "{{carrier}}", "font_size_pt": 18, "bold": true, "valign": "middle" },
    { "id": "order_no", "type": "text", "x_mm": 6.5, "y_mm": 17.5, "w_mm": 87, "h_mm": 6,
      "text": "订单号：{{order_no}}", "font_size_pt": 10, "font": "mono", "valign": "middle" },
    { "id": "line1", "type": "line", "x_mm": 4.5, "y_mm": 25.5, "x2_mm": 95.5, "y2_mm": 25.5,
      "stroke_mm": 0.4, "stroke": "#000000" },
    { "id": "receiver", "type": "text", "x_mm": 6.5, "y_mm": 28.5, "w_mm": 87, "h_mm": 8,
      "text": "收件人：{{receiver}}  {{phone}}", "font_size_pt": 12, "bold": true, "valign": "middle" },
    { "id": "address", "type": "text", "x_mm": 6.5, "y_mm": 37.5, "w_mm": 87, "h_mm": 18,
      "text": "{{address}}", "font_size_pt": 11, "wrap": true, "valign": "top", "shrink_to_fit": true },
    { "id": "line2", "type": "line", "x_mm": 4.5, "y_mm": 58.5, "x2_mm": 95.5, "y2_mm": 58.5,
      "stroke_mm": 0.4, "stroke": "#000000" },
    { "id": "sender", "type": "text", "x_mm": 6.5, "y_mm": 61.5, "w_mm": 87, "h_mm": 8,
      "text": "寄件人：{{sender}}   重量：{{weight}} kg", "font_size_pt": 10,
      "color": "#333333", "valign": "middle" },
    { "id": "qr", "type": "qrcode", "x_mm": 6.5, "y_mm": 72.5, "w_mm": 34, "h_mm": 34,
      "data": "{{tracking_no}}", "ecc": "M" },
    { "id": "tracking", "type": "text", "x_mm": 44.5, "y_mm": 74.5, "w_mm": 48, "h_mm": 12,
      "text": "{{tracking_no}}", "font_size_pt": 13, "bold": true, "font": "mono", "wrap": true, "valign": "middle" },
    { "id": "sort_code", "type": "text", "x_mm": 44.5, "y_mm": 88.5, "w_mm": 48, "h_mm": 10,
      "text": "{{sort_code}}", "font_size_pt": 14, "bold": true, "align": "center", "valign": "middle" },
    { "id": "barcode", "type": "barcode", "x_mm": 6.5, "y_mm": 110.5, "w_mm": 87, "h_mm": 20,
      "symbology": "code128", "data": "{{tracking_no}}", "show_text": true }
  ]
}
```

### 9.3 资产二维码标签（40 × 30 mm，300 dpi）

所有元素距边 ≥ 3.5 mm（边框 4.5 mm，条码 6 mm 起）。

```json
{
  "version": 1,
  "name": "资产标签 40x30",
  "width_mm": 40, "height_mm": 30, "dpi": 300,
  "background": "#ffffff",
  "elements": [
    { "id": "frame", "type": "rect", "x_mm": 4.5, "y_mm": 4.5, "w_mm": 31, "h_mm": 21,
      "stroke_mm": 0.3, "stroke": "#000000", "fill": null, "radius_mm": 1 },
    { "id": "title", "type": "text", "x_mm": 5.5, "y_mm": 4.6, "w_mm": 8, "h_mm": 3.6,
      "text": "资产", "font_size_pt": 6.5, "bold": true, "valign": "middle" },
    { "id": "asset_no", "type": "text", "x_mm": 13.5, "y_mm": 4.6, "w_mm": 21, "h_mm": 3.6,
      "text": "{{asset_no}}", "font_size_pt": 6.5, "bold": true, "font": "mono",
      "align": "right", "valign": "middle", "shrink_to_fit": true },
    { "id": "barcode", "type": "barcode", "x_mm": 7.5, "y_mm": 8, "w_mm": 26, "h_mm": 6.5,
      "symbology": "code128", "data": "{{asset_no}}", "show_text": true },
    { "id": "qr", "type": "qrcode", "x_mm": 6, "y_mm": 14, "w_mm": 11, "h_mm": 11,
      "data": "{{asset_url}}", "ecc": "Q" },
    { "id": "owner", "type": "text", "x_mm": 18.5, "y_mm": 14, "w_mm": 15.5, "h_mm": 11,
      "text": "{{owner}}\n{{dept}}", "font_size_pt": 7, "color": "#333333",
      "wrap": true, "valign": "middle", "shrink_to_fit": true }
  ]
}
```

> 条码模块宽度下限：EAN/UPC 0.264 mm（GS1）；其他码制 0.169 mm 且至少 2 个设备点（300 dpi 下 2 点、203 dpi 下 2 点 = 0.25 mm）。40 mm 宽标签上 Code128 编号过长时可能报 `400 条码“barcode”过窄，请增加宽度或提高分辨率`，可缩短编号或改用二维码。

示例模板用 `POST /api/labels/templates` 保存后得到 `id`，再用它打印：

```bash
# 创建模板（请求体直接是标签模板 JSON；已保存为文件时可用 -d @shelf.json）
TPL_ID=$(curl -s -X POST http://printer.local:8000/api/labels/templates \
  -H 'Content-Type: application/json' -d @shelf.json \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')

# 用模板打印
curl -s -X POST http://printer.local:8000/api/v1/labels/print \
  -H 'Content-Type: application/json' \
  -d "{\"printer\":\"标签打印机\",\"template_id\":\"$TPL_ID\",\"variables\":{\"name\":\"冰箱食品 50×40\",\"stored\":\"12-19\",\"best_before\":\"12-22\",\"note\":\"开封\"}}"
```

也可以不建模板，直接把上面任意一个模板对象作为 `label` 内联传递（`POST /api/v1/labels/print` 或 `/api/v1/labels/render`）：

```bash
# 用 curl 的 -d @file 组合请求体，避免 shell 引号嵌套
python3 - <<'PY'
import json
label = json.load(open("shelf.json", encoding="utf-8"))
json.dump({"label": label, "variables": {"name": "冰箱食品 50×40", "stored": "12-19", "best_before": "12-22", "note": "开封"}},
          open("/tmp/render.json", "w", encoding="utf-8"), ensure_ascii=False)
PY
curl -s -X POST http://printer.local:8000/api/v1/labels/render \
  -H 'Content-Type: application/json' -d @/tmp/render.json -o fridge.png
```

> 若模板里 `sku` 使用 EAN-13，`data` 建议写 12 位数字（渲染/打印时自动补校验位）或写全 13 位且校验位正确；否则返回 `400` 条码数据无效。
> 不要在标签贴边（例如 x=1 mm）放置条码/二维码：打印时会按设备真实可打印区检查，越界直接 `400`；预览可先 `POST /api/v1/labels/render` 传 `printer` 查看 `X-Label-Warnings`。

---

## 10. 参考

- 设计约定：`DESIGN.md` §3（HTTP 接口）、§3.5（`settings`）、§8（标签与 `/api/v1`，含大小限制、幂等键与批量失败语义）
- 运行中服务的 `/openapi.json` 已声明各接口的 400/401/404/409/413/415/422/500/502 错误体（`ErrorResponse`）与 `X-Label-Warnings` 响应头
- 打开浏览器的 `/openapi.json` 可查看本服务实际的 schema、参数与示例（以运行中版本为准）