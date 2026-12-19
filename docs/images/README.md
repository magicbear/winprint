# 重新生成截图

在仓库根目录准备 Python 环境（Linux 需安装 Noto Sans CJK 等中文字体）：

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt playwright
.venv/bin/python -m playwright install chromium
WINPRINT_BACKEND=mock .venv/bin/python scripts/screenshots.py
```

脚本绑定本地回环地址，用临时数据目录启动 mock 服务，生成中性示例图并渲染全部内置模板；结束后关闭服务并清理临时数据。浏览器只允许访问本地服务，禁止提交打印作业。可用 `PLAYWRIGHT_CHROMIUM_EXECUTABLE` 指定已有的 Chromium 可执行文件。

只重拍桌面标签编辑器时，在命令末尾添加 `--desktop-label-editor-only`。

mock 后端没有标签机：截图时仅在浏览器中把示例队列标记为标签机并配置示例模板匹配，预览按模板渲染，不验证物理设备可打印边距。这些展示数据不写回服务。API 页面中的地址替换为示例主机名；生成后仍应检查截图内容，再公开发布。

PNG 由 Pillow 量化优化，每张不超过 300 KiB；`templates-overview.png` 为分类拼图，`mobile-overview.png` 为手机三联图。
