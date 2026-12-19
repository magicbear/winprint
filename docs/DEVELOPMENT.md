# 开发

## 1. 技术栈

- 后端：Python 3.11+，FastAPI + uvicorn，**单进程**。
- Windows 打印：`pywin32`（`win32print` / `win32gui` / `win32ui`）、`ctypes` 调 `prntvpt.dll`（PrintTicket）、Pillow `ImageWin.Dib` 贴图到打印机 DC。
- 文档：`pypdfium2`（PDF → 位图）、`Pillow` + `pillow-heif`（JPG/PNG/WEBP/HEIC/TIFF）。
- 标签：Pillow 服务端渲染，`python-barcode` / `qrcode`，`regex` / `fonttools` 处理字体覆盖。
- IPP：纯 Python 的 RFC 8010 编解码 + RFC 8011 操作，`zeroconf` 做 DNS-SD（或用 Windows 的 `dnssd.dll`）。
- 前端：**无构建**的原生 HTML + ES modules + CSS，由 FastAPI 静态挂载在 `/`。

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## 2. 目录结构

```text
winprint-web/
  README.md, DESIGN.md, API.md, LICENSE
  docs/                     INSTALL / CONFIG / AIRPRINT / LABELS / USB-PRINT-SERVER / DEVELOPMENT
    images/                 截图（README 引用）
    local/                  本地部署记录（.gitignore，不上传）
  server/
    app.py                  FastAPI 路由、静态文件、鉴权、/api/v1、启动入口
    config.py               环境变量 → Config
    documents.py            上传识别、页数、按页渲染 PIL.Image
    layout.py               纯函数排版：页面 + 纸张几何 + 设置 → 放置矩形
    jobs.py                 作业记录 + 队列状态刷新（spooling/printing/done/error/cancelled/unknown）
    printer_filter.py       虚拟队列过滤、型号提取、模板推荐队列名匹配
    backends/
      base.py               PrinterBackend 抽象
      win32.py              Windows 实现（DEVMODE、CreateDC、ImageWin）
      mock.py               假打印机：每页 PNG 写 out/<job_id>/
      printticket.py        PrintCapabilities → 高级设置面板
      cache.py              按打印机缓存（默认 10 分钟）
    driver_ui/              远程驱动对话框（Win32 窗口跟踪、输入、预设）
    ipp/                    IPP 网关：codec / printer / service / discovery / upstream / raster / pwg
    labels/                 标签：models（Pydantic）、render、paper（纸张/边距）、store、batches
      builtin/*.json        内置模板（只读）
      builtin-retired/      旧零售/物流模板（不加载）
  web/                      前端静态文件（index.html 打印页、labels.html 标签页、api.html）
  tests/                    pytest（mock 后端，Linux 可跑）
  scripts/install.ps1       Windows 安装/升级（venv、任务、防火墙）
  scripts/uninstall.ps1     卸载（任务、防火墙）
  scripts/md2api.py         API.md → web/api.html
```

## 3. mock 后端

```bash
WINPRINT_BACKEND=mock .venv/bin/python -m server.app
```

- 两台假打印机：`Mock Color Duplex`（A4/Letter、彩色、双面）和 `Mock Mono`，`driver`/`model` 等于队列名，`kind` 都是 `document`。
- "打印"= 把每页按排版渲染成 PNG，写到 `WINPRINT_UPLOAD_DIR/out/<job_id>/`；作业状态快速走完 `spooling → printing → done`。
- 驱动对话框、PrintTicket 高级项、IPP 网关、标签渲染都有 mock 实现，可在 Linux/macOS 上完整走一遍 UI 和 API。
- mock 的纸张边距约 4.2 mm、纸张是 A4，**不要**用 mock 的"超出可打印区域"警告判断小标签模板是否正确（实机边距更小）。
- 默认 `_advertise` 等依赖 Windows 的部分不会真正发广播（除非测试里替换）。

## 4. 测试

```bash
# 全部（Linux/macOS，mock 后端）
WINPRINT_BACKEND=mock .venv/bin/python -m pytest tests -q

# 单个文件 / 单个用例
.venv/bin/python -m pytest tests/test_labels_builtin.py -q
.venv/bin/python -m pytest "tests/test_labels_builtin.py::test_builtin_library_contents" -q
```

| 文件 | 覆盖 |
|---|---|
| `test_api.py` | 打印/预览/作业/鉴权/虚拟队列过滤 |
| `test_ipp.py` | IPP 编解码、属性、作业生命周期、DNS-SD、上游透传 |
| `test_labels.py`、`test_labels_review*.py` | 标签渲染、校验、批量、幂等 |
| `test_labels_builtin.py` | `server/labels/builtin/*.json` 全部模板：格式、变量覆盖、边距、mock 渲染 |
| `test_driver_ui.py` | 远程驱动对话框会话、输入、预设 |
| `test_layout.py`、`test_printticket.py`、`test_backend_regressions.py` | 排版、PrintTicket 合并、回归 |

Windows 专有的部分（真实驱动、DEVMODE 往返、CreateDC 几何）在 Linux 上只跑 mock/单元测试；实机验证清单见 [DESIGN.md](../DESIGN.md) 与 README 的"已知限制"。

## 5. 前端约定（无构建）

- 全是静态文件，`server/app.py` 用 `StaticFiles(html=True)` 挂在 `/`；**改了文件刷新即可**，不需要打包、没有 npm。
- 只用原生 ES modules（`import` 相对路径，带 `.js`）、CSS 变量（`web/theme.css`）和 `fetch`；不要引入需要编译的框架或 CDN 资源（部署常在无外网的局域网）。
- 页面：`index.html`（文档打印，`app.js`）、`labels.html`（标签编辑器，`label-editor.js`）、`api.html`（生成的 API 文档）。
- 打印页的高级设置面板在 `advanced-ui.js`，远程驱动对话框在 `driver-ui.js`，标签编辑器与 mock 相关逻辑在 `label-api.js` / `label-mock.js`。
- 共享脚本：`api.js`（请求封装）、`utils.js`、`nav.js`（页面间导航）、`theme.css`（亮/暗主题）。
- 移动端：`manifest.webmanifest` + `apple-touch-icon.png` 支持"添加到主屏"；布局断点和 `env(safe-area-inset-*)` 已在各 CSS 里处理。
- mock 模式下 UI 会显示 `Mock 模式` 徽标（来自 `/api/...` 的能力字段）。
- 新脚本放进 `web/`，HTML 里用 `<script type="module" src="./xxx.js">` 引入；样式沿用 `theme.css` 的 token（`--surface`、`--text`、`--primary`…），不要在页面里写死颜色。

## 6. 修改 API 文档

1. 改 `API.md`（唯一定义来源）。
2. 生成离线文档：

   ```bash
   python scripts/md2api.py API.md web/api.html
   ```

   `api.html` 是自包含的（内联 CSS/JS，无 CDN），随 `web/` 一起由服务提供，部署后访问 `/api.html` 即可。脚本会把示例里的 `printer.local:8000` 在浏览器中替换成当前页面的 `location.host`，所以文档在任何主机上都能直接"复制即用"。
3. 接口实现以 `DESIGN.md` §3 / §8 为准；`/openapi.json` 由 FastAPI 自动生成（`/api/v1` 路由带 schema）。

## 7. 提交前自查

```bash
# 1. 全量测试
WINPRINT_BACKEND=mock .venv/bin/python -m pytest tests -q

# 2. 公开文件里不应出现真实私有网段 IP / 主机名 / 机器名
#    docs/local/、data/、REVIEW-*.md、已编译文件不算；本条命令自身命中可由文档描述忽略
grep -rIEn "192\.168\.|10\.[0-9]+\.[0-9]+\.|S5732|MagicBear" . \
  --exclude-dir=docs/local --exclude-dir=data --exclude-dir=.git \
  --exclude-dir=__pycache__ --exclude-dir=.pytest_cache --exclude-dir=.venv \
  | grep -vE 'REVIEW-'
```

- 文档示例统一用 `printer.local:8000` / `<server>` 和通用队列名（`文档打印机`、`标签打印机`）。
- 测试里的地址用文档专用网段 `192.0.2.0/24`（RFC 5737）。
- `web/api.html` 是生成物，改 `API.md` 后重新生成，不要手改。

## 8. 调试小工具

```bash
# 用独立数据目录和端口起一个实例
WINPRINT_BACKEND=mock WINPRINT_PORT=8080 WINPRINT_UPLOAD_DIR=/tmp/wp-data \
  .venv/bin/python -m server.app

# 看服务日志（Windows 任务下也是这个文件）
tail -f /tmp/wp-data/winprint.log        # Windows: Get-Content data\winprint.log -Wait -Encoding UTF8
```

- `WINPRINT_SHOW_VIRTUAL_PRINTERS=1` 能看到被过滤的虚拟队列，方便调 UI。
- `GET /api/printers/{name}/capabilities?refresh=1` 清能力缓存；`label-sizes?refresh=1` 同理。
- 作业状态按 `GET /api/v1/jobs/{job_id}` 查，`error` 里有原因。