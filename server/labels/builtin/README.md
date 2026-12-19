# 内置标签模板

本目录每个 `*.json` 是一个只读内置模板，服务启动时加载，出现在模板库中（`builtin: true`），不可修改/删除，可“以此新建”复制为用户模板。

## 文件格式

文件名 = `<id>.json`，`id` 只用小写字母、数字、`-`，以模板用途开头（如 `shelf-price-50x30`）。

```json
{
  "id": "shelf-price-50x30",
  "category": "零售",
  "description": "一句话说明用途",
  "recommended_printers": ["Deli DL-720C", "EPSON TM-C3520 Ver2"],
  "sample_variables": { "name": "光明纯牛奶 250ml", "price": "6.80", "sku": "A10023" },
  "label": { "version": 1, "name": "货架价签 50×30", "width_mm": 50, "height_mm": 30, "dpi": 300, "background": "#ffffff", "elements": [] }
}
```

- `label` 必须通过 `server/labels/models.py` 的 `Label` 校验，元素类型：text / barcode / qrcode / rect / line / image（内置模板不要用 image）。
- 变量用 `{{name}}`；`sample_variables` 必须覆盖模板里出现的全部变量，用真实感的中文示例。
- 定位：**家庭管理场景**。分类（category）只用：安全警示、食品、厨房、冰箱、药品、收纳、衣物、家电、线材、文件、绿植宠物、儿童、通用（顺序即模板库展示顺序，定义在 `models.py` 的 `BUILTIN_CATEGORIES`）。
- 零售/物流/仓储/活动类旧模板已移到 `../builtin-retired/`（不加载，需要时移回并改分类即可）。

## 版式约束（实测得出，必须遵守）

- 所有元素距标签边 ≥ 2 mm；条码/二维码距边 ≥ 3 mm（LW 色带的带宽方向按下面的实测下限）。
- 只用 Windows 中文字体里有的字符：`➜` 等装饰箭头会缺字，用 `→`。
- 条码模块下限：EAN/UPC 0.264 mm；其他码制 ≥ 0.169 mm 且 ≥ 2 设备点（203 dpi 时 0.25 mm）。按 203 dpi 计算宽度是否够；长数据用二维码。
- 文字最小 6 pt；长文本开 `shrink_to_fit`。
- **只用家里现有耗材**（2026-12-19 用户确认）：
  - Deli DL-720C：热敏黑白 203 dpi，**只有 50×40 mm 标签纸** → 模板 `width_mm=50, height_mm=40`（或 40×50 竖版），只用黑色。实测左右每边 ≥1.5 mm，统一按 ≥2 mm。
  - Deli DL-750W（USB 直连本机，或经树莓派 / CUPS 以 RAW 9100 共享给本机，Windows 队列名 `Deli DL-750W`）：热敏黑白 203 dpi，**只有 100×100 mm 标签纸**，主要用于食品 → 模板 100×100，只用黑色；实机边距未测，先按每边 ≥3 mm。
  - EPSON TM-C3520 Ver2：彩色喷墨 360 dpi，**30 mm 宽连续纸** → 一边固定 30 mm，另一边（长度）自由取 25–120 mm；可用颜色。
  - EPSON LW-1000P(Network)：色带 180 dpi，**只有 6/12/18/24 mm**（没有 36 mm），黑色；带宽方向每边实测下限 6 mm 带 0.75、12 mm 带 1、18 mm 带 1.5、24 mm 带 2 mm，长度方向 ≥2 mm。
- description 末尾写明耗材，例如“（耗材：DL-720C 50×40 标签纸）”。


## 花边元素 `frame`（可爱边框）

```json
{ "id": "border", "type": "frame", "x_mm": 3, "y_mm": 3, "w_mm": 94, "h_mm": 94,
  "pattern": "scallop", "size_mm": 3, "stroke_mm": 0.4, "color": "#000000", "radius_mm": 4 }
```

- `pattern`：`hazard`（警示斜纹带，`size_mm` 为条纹带宽度，条纹 45° 交替 `color`/`color2`）、`chevron`（箭头折线纹）、`scallop`（波浪花边/扇贝）、`dots`（圆点）、`stitch`（缝线虚线）、`wave`（波浪线）、`hearts`（爱心）、`stars`（星星）、`flowers`（小花）、`ticket`（票券缺角）、`double-round`（双圆角框）。
- `size_mm`：花纹单元大小（2–8 mm），沿四边均匀排布、四角对齐；`stroke_mm` 线宽；`radius_mm` 圆角（部分图案适用）；`color` 颜色（热敏/色带机只用黑色）；`color2` 第二色（hazard/chevron 的间隔色，默认透明=纸色）。
- 花纹画在元素框内侧，不超出 `x/y/w/h`；距标签边要求与其他元素相同。
- 由服务端按设备 DPI 程序绘制（不依赖字体），所以不会缺字。

## 图标元素 `icon`（警示标志）

```json
{ "id": "sign", "type": "icon", "x_mm": 5, "y_mm": 5, "w_mm": 20, "h_mm": 20,
  "name": "warning", "color": "#000000", "fill": "#ffd600" }
```

- `name`：`warning`（三角感叹号）、`exclamation`（圆形感叹号）、`electric`（三角闪电/有电危险）、`hot`（三角高温/小心烫手）、`prohibit`（禁止圈斜杠）、`no-touch`（禁止触摸）、`fragile`（易碎酒杯）、`this-way-up`（向上箭头）、`info`（圆形 i）、`fire`（火焰/易燃）。
- 按设备 DPI 程序绘制（不依赖字体）；保持宽高比居中于元素框；`color` 为线条/符号色，`fill` 为底色（可空）。热敏/色带机用黑色（`fill` 可为 null 或 #000000 做反白）。
- 禁止类图案（与 `prohibit` 叠放组成“禁止 XX”，`prohibit` 放在上层，圈与斜杠用红色或黑色）：`fish`（鱼+钩，禁止钓鱼）、`cigarette`（禁止吸烟）、`dog`（禁止宠物）、`food`（禁止饮食）、`camera`（禁止拍照）、`hand`（禁止触摸，可替代 no-touch）、`walk`（禁止通行）。
- 包装储运图示（参考 GB/T 191、ISO 780 的常见图形，程序绘制）：`fragile`（易碎酒杯）、`keep-dry`（雨伞）、`this-way-up`（向上双箭头）、`no-stack`（禁止堆码）、`no-trample`（禁止踩踏）、`handle-with-care`（小心轻放/手）。
- 整块斜纹条：frame `hazard` 当 `size_mm ≥ min(w,h)/2` 时整块填满斜纹，用作标签底部红白/黄黑警示条。
- GHS 象形图：`ghs01`（爆炸物）、`ghs02`（易燃）、`ghs03`（氧化性）、`ghs04`（压缩气体）、`ghs05`（腐蚀性）、`ghs06`（急性毒性/骷髅）、`ghs07`（感叹号/刺激性）、`ghs08`（健康危害）、`ghs09`（环境危害）。标准样式为白底红色菱形边框黑色符号；`color` 设为黑色时输出黑框版（热敏机用）。图形来自公有领域的 GHS 象形图 SVG，预先转成高分辨率位图放在 `server/labels/icons/`（来源与许可写在该目录 README），渲染时按设备 DPI 缩放并在热敏机上二值化。
- 危险品运输标志：`dg-2.1`（易燃气体）、`dg-3`（易燃液体）、`dg-6.1`（毒性，骷髅 POISON）、`dg-8`（腐蚀性 CORROSIVE）、`dg-9`（杂项，上半黑白斜纹）、`dg-9a`（锂电池 9A，斜纹 + 电池图）、`cargo-aircraft-only`（仅限货机），以及锂电池标记 `lithium-battery`（电池起火图形，与红色斜纹框 frame `hazard` + UN 编号文字组合成 UN3480/3481/3090/3091 标签）。同样只用公有领域 / CC0 图形，找不到合适来源的用程序绘制。
- 分类新增“安全警示”。GHS 标签模板含：产品名称、信号词（危险/警告）、象形图、危险说明（H 语句）、防范说明（P 语句）、供应商/联系方式。

## 验收

每个模板在 mock 后端上：`POST /api/labels/render`（带 `sample_variables`）返回 200 且 `X-Label-Warnings` 只有“条码仅为预览”类提示；`tests/test_labels_builtin.py` 会对本目录全部文件跑校验与渲染。


`recommended_printers` 描述推荐的打印机型号，模板文件中的值与 Windows 队列名称无关。
`GET /api/labels/templates` 用驱动名、型号或队列名匹配型号关键字，并在
`recommended_printer_names` 返回当前可见的实际队列名。没有匹配时返回空数组。
