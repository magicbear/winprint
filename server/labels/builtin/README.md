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
- 定位：**家庭管理场景**。分类（category）只用：食品、厨房、冰箱、药品、收纳、衣物、家电、线材、文件、绿植宠物、儿童、通用（顺序即模板库展示顺序，定义在 `models.py` 的 `BUILTIN_CATEGORIES`）。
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

## 验收

每个模板在 mock 后端上：`POST /api/labels/render`（带 `sample_variables`）返回 200 且 `X-Label-Warnings` 只有“条码仅为预览”类提示；`tests/test_labels_builtin.py` 会对本目录全部文件跑校验与渲染。


`recommended_printers` 描述推荐的打印机型号，模板文件中的值与 Windows 队列名称无关。
`GET /api/labels/templates` 用驱动名、型号或队列名匹配型号关键字，并在
`recommended_printer_names` 返回当前可见的实际队列名。没有匹配时返回空数组。
