# 标签编辑器与标签模板

WinPrint 的「标签」页（`/labels.html`）是一个按毫米排版的标签编辑器；标签由**服务端**渲染成位图再走正常打印管线，所以网页、API、脚本看到的版式完全一致。

## 1. 编辑器用法

打开 `http://<主机>:8000/labels.html`（主页右上角「标签」）。

1. **选打印机**：模板库顶部先选一台标签机（`kind: label` 的队列会排在前面，「其他打印机」折叠在下面）。选好打印机后，模板库默认只显示**这台机器能打印的尺寸**（可用「显示全部」切换）。
2. **用模板**：从模板库挑一个内置模板，点「以此新建」（内置模板只读，保存时会生成一份用户模板）。分类栏按 食品 / 厨房 / 冰箱 / 药品 / 收纳 / 衣物 / 家电 / 线材 / 文件 / 绿植宠物 / 儿童 / 通用 过滤，也能按关键字搜索。
3. **添加元素**：左侧「添加元素」里点 **文字 / 条码 / 二维码 / 图片 / 矩形 / 直线**，在画布上拖动、缩放；右侧是选中元素的属性（文字内容、字号、粗斜体、对齐、颜色、字体、换行、自动缩小、旋转 0/90/180/270）。条码可选 Code128 / EAN-13 / EAN-8 / UPC-A / Code39 / ITF；二维码可选纠错等级 L/M/H/Q。
4. **变量**：在文字/条码/二维码内容里写 `{{name}}` 这类占位符，打印时用 `variables` 或批量的 `records` 填入；没填的变量保留原样并在警告里列出。
5. **图层 / 网格**：「图层」列表调整前后顺序；画布可按网格吸附、缩放、适应。
6. **保存 / 打印**：`保存`（Ctrl/Cmd+S）保存为用户模板；`打印`（Ctrl/Cmd+P）按当前打印机打印。编辑器顶部显示 `Mock 模式` 徽标时说明后端是 mock（"打印"= 生成 PNG 到 `out/`）。
7. **批量**：编辑器与 API 将整批提交为一个作业。每轮按 `records` 顺序各打一张，共打 `copies` 轮，例如三条记录打印两份的顺序为 `A B C A B C`。

> 画布显示的是**服务端渲染的 PNG**，编辑器只在上面叠加选中框和拖拽手柄，所以所见即所得。

## 2. 模板 JSON

字段与校验（`extra="forbid"` + 严格类型）见 [API.md 第 6 节](../API.md#6-标签模板-jsonlabel-完整字段)。一个最小例子：

```json
{
  "version": 1,
  "name": "冰箱食品 50×40",
  "width_mm": 50, "height_mm": 40, "dpi": 203,
  "background": "#ffffff",
  "elements": [
    {"id": "frame", "type": "rect", "x_mm": 2, "y_mm": 2, "w_mm": 46, "h_mm": 36,
     "stroke_mm": 0.4, "radius_mm": 1.5},
    {"id": "name", "type": "text", "x_mm": 3.5, "y_mm": 3.5, "w_mm": 43, "h_mm": 8,
     "text": "{{name}}", "font_size_pt": 11, "bold": true, "align": "center",
     "valign": "middle", "wrap": true, "shrink_to_fit": true},
    {"id": "stored", "type": "text", "x_mm": 3.5, "y_mm": 13, "w_mm": 43, "h_mm": 6,
     "text": "放入：{{stored}}", "font_size_pt": 8, "valign": "middle"}
  ]
}
```

- 坐标原点为标签**左上角**，单位毫米；字号用磅（pt）。
- 元素数组按顺序绘制，后面的覆盖前面的；`id` 在同一模板内唯一。
- 模板的 `dpi` 只决定**预览**分辨率；实际打印按设备 DPI 生成点阵。

模板 API（创建 / 获取 / 更新 / 删除 / 渲染 / 打印）：

| 方法 | 路径 | 用途 |
|---|---|---|
| `GET` | `/api/v1/labels/templates` | 列表（内置 + 用户；内置带 `category`、`recommended_printers`、`recommended_printer_names`、`sample_variables`） |
| `GET` | `/api/v1/labels/templates/{id}` | 取 label JSON（内置 ID 形如 `builtin:fridge-food-50x40`） |
| `POST` | `/api/v1/labels/templates` | 以 label JSON 新建用户模板 → `{"id": "..."}` |
| `PUT` / `DELETE` | `/api/v1/labels/templates/{id}` | 更新 / 删除（内置模板 `403`） |
| `POST` | `/api/v1/labels/render` | 渲染预览 PNG（`?index=` 选批量中的第几张，`?scale=` 每毫米像素） |
| `POST` | `/api/v1/labels/print` | 打印（`template_id` 或 `label`；`variables` 或 `records`），支持 `Idempotency-Key` |

把内置模板改一改：`GET` 它的 label → 改元素 → `POST` 一份新模板（ID 由服务端生成）。

## 3. 花边 `frame`、图标 `icon` 与「安全警示」分类

除了文字、条码、二维码、图片、矩形和直线，`label.elements` 里还可以放两类装饰 / 图形元素（完整字段表见 [API.md 第 6.9、6.10 节](../API.md#6-标签模板-jsonlabel-完整字段)）。

### 花边 / 警示纹 `frame`

```json
{ "id": "strip", "type": "frame", "pattern": "hazard", "x_mm": 8, "y_mm": 83, "w_mm": 84, "h_mm": 11,
  "size_mm": 5.5, "stroke_mm": 0.4, "radius_mm": 0, "color": "#000000" }
```

- 花纹画在元素框**内侧**，不会超出 `x/y/w/h`，距标签边要求与其他元素相同；由服务端按设备 DPI 绘制，不依赖字体。
- **必须放在 `elements` 最前面**，否则会压在文字上。
- `size_mm`（2–8）是花纹单元大小：沿四边按边长均分、四角对齐，小标签用 2–2.5 mm，100×100 用 4–6 mm；文字与花朵之间再留 ≥1 mm。
- `stroke_mm` 线宽、`radius_mm` 圆角（`ticket` / `double-round`）、`color` 主色、`color2` 间隔色（`hazard` / `chevron`，默认透明）。

| `pattern` | 用途 |
|---|---|
| `scallop` / `wave` / `dots` / `stitch` | 可爱边框、缝线、虚线框 |
| `hearts` / `stars` / `flowers` | 儿童、送礼、宝宝类模板的可爱花边 |
| `ticket` / `double-round` | 票券缺角、双线圆角框 |
| `hazard` | 45° 警示斜纹：`size_mm ≥ 短边/2` 时**整块填满**（顶部 / 底部警示条），否则是带宽 `size_mm` 的斜纹框 |
| `chevron` | 折线（人字）纹，带宽规则同上 |

> 踩坑：想做「实心斜纹条」时 `size_mm` 必须 ≥ 条高的一半，否则只会得到中间透明的上下两道光框。

### 图标 `icon`

```json
{ "id": "sign_prohibit", "type": "icon", "name": "prohibit",
  "x_mm": 28, "y_mm": 19, "w_mm": 44, "h_mm": 44, "color": "#000000", "fill": null }
```

- `name` 可选：一般警示（`warning`、`exclamation`、`electric`、`hot`、`info`、`fire`）；禁止类（`prohibit` 空圈斜杠、`no-touch`、`fish`、`cigarette`、`dog`、`food`、`camera`、`hand`、`walk`）；包装储运（`fragile`、`keep-dry`、`this-way-up`、`no-stack`、`no-trample`、`handle-with-care`）；GHS（`ghs01`–`ghs09`）；危险品运输（`dg-2.1`、`dg-3`、`dg-6.1`、`dg-8`、`dg-9`、`dg-9a`、`cargo-aircraft-only`、`lithium-battery`）。逐个含义见 API.md 的 6.10 表。
- 「禁止吸烟 / 禁止钓鱼」用两层：下层放 `cigarette` / `fish`（`fill` 留空），上层同位置叠 `prohibit`。
- `color` 是前景色：GHS 和 `dg-*` 里原来的红色 / 深色部分都映射成它，所以 `#000000` 就是黑框版（热敏机用）；`fill` 是底色，留空为透明，等于 `color` 时图形反白（黑底白图，适合做警示条上的图标）。
- 图形按设备 DPI 重新采样，保持比例居中；GHS 象形图与 `dg-*` 来自公有领域素材，`lithium-battery` 和一般警示图标由程序绘制（来源见 `server/labels/icons/README.md`）。

### 「安全警示」分类

`BUILTIN_CATEGORIES` 的第一项就是 `安全警示`，内置模板里占比最大（警示牌、禁止钓鱼、配电箱、易碎 / 烫手 / 儿童勿碰、GHS 化学品、锂电池 UN 编号、第 9 类危险品等）。

- 黑白 / 单色设备只用黑色：GHS 用 `color: "#000000"` 的黑框版，警示条用 `hazard` 整块斜纹。
- 便携警示牌：`hazard` 斜纹条 + 黑底反白胶囊标题 + 大号 `icon` + 大字说明，是最通用的版式。
- **GHS 化学品与锂电池 / 第 9 类危险品模板仅作家庭标识**：`ghs-chemical-100x100`、`lithium-un3481-100x100`、`dg-class9-100x100` 都是示意，黑白输出和自行缩放不代表合规；正式化学品标签须按 **GB 30000** 核对，运输标记须按 **IATA** 危险品规则和承运人要求核对。
- 全部内置模板（含分类、尺寸、耗材、变量）见 [API.md 4A.7](../API.md#4a7-内置模板清单)，也可以直接 `GET /api/v1/labels/templates`。

## 4. 按自己的耗材添加内置模板

内置模板在 `server/labels/builtin/*.json`，服务启动时加载，**只读**；改文件后重启服务。格式与版式约束见 [server/labels/builtin/README.md](../server/labels/builtin/README.md)，要点：

```json
{
  "id": "fridge-food-50x40",
  "category": "冰箱",
  "description": "冰箱食品标签：品名、放入日期、建议食用前与备注（耗材：DL-720C 50×40 标签纸）",
  "recommended_printers": ["Deli DL-720C"],
  "sample_variables": {"name": "红烧排骨", "stored": "2026-12-19", "best_before": "2026-12-22", "note": "微波加热 2 分钟"},
  "label": {"version": 1, "name": "冰箱食品 50×40", "width_mm": 50, "height_mm": 40, "dpi": 203, "background": "#ffffff", "elements": []}
}
```

- **文件名 = id**（小写字母、数字、`-`）；`category` 只能取 `BUILTIN_CATEGORIES` 里的值（安全警示、食品、厨房、冰箱、药品、收纳、衣物、家电、线材、文件、绿植宠物、儿童、通用）。
- `recommended_printers` 写 **型号**（`Deli DL-720C`、`EPSON TM-C3520 Ver2`、`EPSON LW-1000P(Network)` 这种），不是 Windows 队列名；列表接口会用驱动名/型号/队列名把它映射成 `recommended_printer_names`（你实际的队列名）。
- `sample_variables` 必须覆盖模板里出现的**全部**变量，用贴近真实的示例值。
- `description` 末尾写耗材，例如「（耗材：DL-750W 100×100 标签纸）」。
- 内置模板**不要用 `image` 元素**（体积、可移植性）。
- 验收：`tests/test_labels_builtin.py` 会对目录里每个文件做校验、边距检查和 mock 渲染。

**加自己的打印机/耗材**：先量好边距（见第 6 节），再写模板。新机型需要放宽 `tests/test_labels_builtin.py` 里的耗材断言（它当前只认识上面三种标签机），或把测试改成按你的型号校验。

## 5. 条码可扫性与 DPI

- 条码/二维码按**目标设备 DPI** 生成整数点阵：203 dpi 一个点约 0.125 mm，300 dpi 约 0.085 mm，180 dpi（LW 色带）约 0.141 mm。
- 模块下限：其他码制 ≥ 0.169 mm 且 ≥ 2 设备点（203 dpi 时 0.25 mm）；EAN/UPC 强制静区和最小模块 0.264 mm、最小条高。空间不够时打印会报 `400 条码“id”过窄…` / `高度过小` / `二维码“id”尺寸过小`。
- 经验：长数据用**二维码**；10 位以内数字用 Code128 更省宽度；EAN-13 至少给 39 mm 宽、条高 ≥ 22 mm。
- 预览里的条码只是**布局参考**，渲染时会提示"仅为预览"；能否扫出来必须在目标打印机 + 扫码器/手机上实测（热敏纸黑度、色带对比度、覆膜都会影响）。

## 6. 可打印边距实测方法

标签坐标相对**纸张物理左上角**，打印机边距之外的内容会被裁切。不同驱动的边距差异很大，建议按下面的办法实测你自己的设备：

1. **打一张标尺图**：做一个和各耗材同尺寸的模板，放一圈 1 mm 间隔的刻度线（用多个 1 mm 宽的 `rect`/`line` 拼在四边外侧），中间放一个十字和"上/下/左/右"字样，打印。
2. **读边距**：看刻度线从哪一条开始完整出现。左边第一条看得见的线 ≈ 左边距，上边同理，用标签总宽/高减去右边/下边第一条可见线，就是右边/下边。
3. **多处取样**：同一尺寸打 3–5 张，取**最坏值**，再留 0.5 mm 余量作为模板设计下限。
4. **登进模板**：所有元素距边 ≥ 实测下限（条码/二维码再 +1 mm，因为静区也要在可打印区里）。色带机要分**带宽方向**和**长度方向**分别量。
5. **用 API 复核**：`POST /api/v1/labels/render` 带 `printer` 时，越界元素会出现在 `X-Label-Warnings`（URL 编码 JSON），不传 `printer` 则只检查标签本身。

参考（实测得到、内置模板按此设计）：热敏 203 dpi 小标签左右约 1.5 mm；LW-1000P 色带带宽方向 6/12/18/24 mm 分别 0.75/1/1.5/2 mm；TM-C3520 30 mm 连续纸按驱动能力。mock 后端是 A4 纸、约 4.2 mm 边距，所以小标签在 mock 上会报大量"超出可打印区域"警告，实机没有。

## 7. 常见问题

| 现象 | 处理 |
|---|---|
| 打印出来文字被切 | 元素越界；按第 6 节重测边距，或缩小字号/开 `shrink_to_fit` |
| Windows 上报"自定义纸张范围" | 驱动不支持这个宽高；`GET /api/v1/printers/{name}/label-sizes` 看支持列表（色带机只支持固定带宽） |
| 条码扫不出来 | 先提高设备 DPI 或加大宽度；预览可扫 ≠ 实机可扫 |
| 中文变方块 | 缺字体：Windows 用微软雅黑/宋体/等线，Linux 需装 Noto CJK；换掉字体里没有的符号（如 `➜` → `→`） |
| 批量打了一部分失败 | 看响应的 `items` 与 `label-batches/uncertain/`，核对已打印张数再决定是否重试（带 `Idempotency-Key` 时同键重试不会重复） |
| 模板里 `{{变量}}` 没被替换 | 变量名区分大小写、必须和 `variables`/`records` 的键完全一致 |