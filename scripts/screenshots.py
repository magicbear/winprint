#!/usr/bin/env python3
"""Generate README screenshots using an isolated local mock server.

Dependencies: project requirements.txt, playwright, and a Playwright Chromium
installation (python -m playwright install chromium). A CJK font is required.
Run from any directory: WINPRINT_BACKEND=mock python scripts/screenshots.py
"""

import argparse
import io
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

from PIL import Image, ImageDraw, ImageFilter, ImageFont
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "docs" / "images"
MAX_BYTES = 300 * 1024
PRINTER = "Mock Mono"
EXAMPLE_VALUES = {
    "builtin:return-address-50x40": {"sender": "示例", "phone": "示例电话", "address": "示例地址"},
    "builtin:kids-name-30x50": {"name": "示例", "class": "示例班级", "phone": "示例电话"},
    "builtin:name-sticker-lw-12x40": {"name": "示例", "class": "示例班级"},
    "builtin:wifi-qr-50x40": {"ssid": "EXAMPLE", "password": "示例密码",
                              "wifi_url": "WIFI:T:nopass;S:EXAMPLE;;"},
    "builtin:appliance-info-50x40": {"service": "示例电话"},
    "builtin:gift-food-100x100": {"maker": "手作示例"},
}


def fetch_json(url):
    with urllib.request.urlopen(url, timeout=20) as response:
        return json.load(response)


def optimized(image, path):
    image = image.convert("RGB")
    for colors in (256, 192, 128, 96, 64, 48, 32):
        palette = image.quantize(colors=colors, method=Image.Quantize.MEDIANCUT,
                                 dither=Image.Dither.NONE)
        buf = io.BytesIO()
        palette.save(buf, format="PNG", optimize=True)
        if buf.tell() <= MAX_BYTES:
            path.write_bytes(buf.getvalue())
            print(f"{path.name}: {buf.tell() / 1024:.1f} KiB", flush=True)
            return
    raise RuntimeError(f"{path.name} exceeds 300 KiB even at 32 colors")


def make_sample(path):
    # An original, neutral landscape illustration; no personal photograph.
    image = Image.new("RGB", (900, 600), "#bddfe9")
    draw = ImageDraw.Draw(image)
    for y in range(600):
        t = y / 600
        draw.line((0, y, 900, y), fill=(int(180 + 37*t), int(219 + 16*t), int(231 - 15*t)))
    draw.ellipse((645, 65, 765, 185), fill="#fff3c8")
    draw.polygon([(0, 390), (190, 160), (350, 370), (535, 190),
                  (900, 410), (900, 600), (0, 600)], fill="#91b8bd")
    draw.polygon([(0, 440), (220, 260), (360, 405), (585, 275),
                  (900, 430), (900, 600), (0, 600)], fill="#608c83")
    draw.polygon([(0, 480), (190, 390), (350, 465), (600, 360),
                  (900, 460), (900, 600), (0, 600)], fill="#426d62")
    draw.ellipse((-130, 460, 1030, 820), fill="#d2c49c")
    image.save(path, format="PNG")


def font(size):
    candidates = [
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/arphic/uming.ttc",
        "C:/Windows/Fonts/msyh.ttc",
        "/System/Library/Fonts/PingFang.ttc",
    ]
    for candidate in candidates:
        if Path(candidate).exists():
            return ImageFont.truetype(candidate, size)
    raise RuntimeError("需要安装中文字体（如 Noto Sans CJK）")


def templates_overview(base):
    entries = fetch_json(base + "/api/labels/templates")
    entries = [item for item in entries if item.get("builtin")]
    if len(entries) != 65:
        raise RuntimeError(f"预期 65 个内置模板，实际 {len(entries)} 个")
    groups = {}
    for item in entries:
        groups.setdefault(item["category"], []).append(item)
    width, columns, cell_w, cell_h, gap = 1440, 6, 220, 170, 15
    height = 88 + sum(45 + ((len(items) + columns - 1) // columns) * (cell_h + gap)
                      for items in groups.values())
    board = Image.new("RGB", (width, height), "#f2f5fa")
    draw = ImageDraw.Draw(board)
    draw.text((35, 20), "65 个内置标签模板", font=font(31), fill="#162844")
    y = 78
    for category, items in groups.items():
        draw.text((36, y), f"{category}  ·  {len(items)}", font=font(21), fill="#334d6b")
        y += 38
        for index, item in enumerate(items):
            x = 35 + (index % columns) * (cell_w + gap)
            top = y + (index // columns) * (cell_h + gap)
            draw.rounded_rectangle((x, top, x + cell_w, top + cell_h), radius=10,
                                   fill="white", outline="#d9e3ef", width=1)
            variables = dict(item.get("sample_variables", {}))
            variables.update(EXAMPLE_VALUES.get(item["id"], {}))
            body = json.dumps({"template_id": item["id"], "variables": variables}).encode()
            request = urllib.request.Request(base + "/api/labels/render", data=body,
                                             headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    thumb = Image.open(io.BytesIO(response.read())).convert("RGB")
            except urllib.error.HTTPError as error:
                raise RuntimeError(f"渲染 {item['id']} 失败: {error.read().decode()}") from error
            thumb.thumbnail((cell_w - 22, 126), Image.Resampling.LANCZOS)
            board.paste(thumb, (x + (cell_w - thumb.width) // 2,
                                top + 8 + (126 - thumb.height) // 2))
            label = item["name"]
            f = font(15)
            while label and draw.textlength(label, font=f) > cell_w - 20:
                label = label[:-1]
            if label != item["name"]:
                label = label[:-1] + "…"
            draw.text((x + 10, top + 140), label, font=f, fill="#22364f")
        y += ((len(items) + columns - 1) // columns) * (cell_h + gap) + 7
    optimized(board, OUTPUT / "templates-overview.png")


def mobile_overview():
    images = [Image.open(OUTPUT / name).convert("RGB") for name in (
        "mobile-print.png", "mobile-templates.png", "mobile-label-editor.png")]
    images = [im.resize((312, 675), Image.Resampling.LANCZOS) for im in images]
    board = Image.new("RGBA", (1032, 731), "#eef3fa")
    for i, image in enumerate(images):
        x, y = 30 + i * 340, 23
        shadow = Image.new("RGBA", board.size)
        ImageDraw.Draw(shadow).rounded_rectangle((x, y + 4, x + 312, y + 679),
                                                 radius=18, fill=(31, 57, 91, 65))
        board.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(8)))
        mask = Image.new("L", image.size)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, 311, 674), radius=15, fill=255)
        board.paste(image, (x, y), mask)
    optimized(board, OUTPUT / "mobile-overview.png")


def main():
    parser = argparse.ArgumentParser(description="使用本地 mock 服务生成截图")
    parser.add_argument("--desktop-label-editor-only", action="store_true",
                        help="只生成桌面标签编辑器截图")
    args = parser.parse_args()
    if os.environ.get("WINPRINT_BACKEND") != "mock":
        raise SystemExit("必须设置 WINPRINT_BACKEND=mock")
    OUTPUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="winprint-screenshots-") as temp:
        temp = Path(temp)
        sample = temp / "landscape-example.png"
        make_sample(sample)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        env = {key: value for key, value in os.environ.items()
               if not key.startswith("WINPRINT_")}
        env.update(WINPRINT_BACKEND="mock", WINPRINT_HOST="127.0.0.1",
                   WINPRINT_PORT=str(port), WINPRINT_UPLOAD_DIR=str(temp / "data"),
                   WINPRINT_IPP_ENABLED="0", WINPRINT_PASSWORD="", WINPRINT_API_TOKEN="")
        with (temp / "server.log").open("w+") as log:
            server = subprocess.Popen([sys.executable, "-m", "server.app"],
                                      cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                for _ in range(120):
                    if server.poll() is not None:
                        log.seek(0)
                        raise RuntimeError("mock 服务启动失败:\n" + log.read())
                    if "Uvicorn running on " not in (temp / "server.log").read_text():
                        time.sleep(0.25)
                        continue
                    try:
                        printers = fetch_json(base + "/api/printers")
                        if PRINTER not in [printer["name"] for printer in printers]:
                            raise RuntimeError("本地服务不是预期的 mock 后端")
                        break
                    except (OSError, urllib.error.URLError):
                        time.sleep(0.25)
                else:
                    raise RuntimeError("mock 服务启动超时")
                capture(base, sample, desktop_label_editor_only=args.desktop_label_editor_only)
                if not args.desktop_label_editor_only:
                    templates_overview(base)
                    mobile_overview()
            finally:
                server.terminate()
                try:
                    server.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait()


def capture(base, sample, *, desktop_label_editor_only=False):
    origin = urlparse(base)
    with sync_playwright() as pw:
        executable = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE")
        browser = pw.chromium.launch(executable_path=executable)

        def route_request(route):
            request = route.request
            url = urlparse(request.url)
            if url.scheme in ("http", "https") and (url.hostname, url.port) != (origin.hostname, origin.port):
                raise RuntimeError(f"拒绝非本地网络请求: {url.hostname}")
            allowed = ("/api/files", "/api/preview", "/api/labels/render")
            if request.method not in ("GET", "HEAD") and not (
                request.method == "POST" and url.path in allowed
            ):
                raise RuntimeError(f"拒绝不必要的写请求: {request.method} {url.path}")
            if request.method == "POST" and url.path == "/api/labels/render":
                # The generic mock backend has no label-stock margins. Render the
                # template without asserting physical-device printable bounds.
                data = request.post_data_json
                data.pop("printer", None)
                data.pop("settings", None)
                route.continue_(post_data=json.dumps(data, ensure_ascii=False))
                return
            if request.method == "GET" and url.path in ("/api/printers", "/api/labels/templates"):
                response = route.fetch()
                data = response.json()
                if url.path == "/api/printers":
                    for printer in data:
                        if printer["name"] == PRINTER:
                            printer["kind"] = "label"
                else:
                    for item in data:
                        if item.get("builtin") and sorted((item["width_mm"], item["height_mm"])) == [40, 50]:
                            item["recommended_printer_names"] = [PRINTER]
                route.fulfill(response=response, json=data)
            else:
                route.continue_()

        def page_for(width, height, *, mobile=False, dark=False):
            page = browser.new_page(viewport={"width": width, "height": height},
                                    is_mobile=mobile, has_touch=mobile,
                                    color_scheme="dark" if dark else "light")
            page.route("**/*", route_request)
            return page

        def clean_and_save(page, filename):
            page.add_style_tag(content="#mockBadge,#labelMockBadge,.toast-container { display:none !important }")
            page.evaluate("""() => {
                const replacements = [
                    [/Mock Color Duplex/g, '示例彩色打印机'],
                    [/Mock Mono/g, '示例标签打印机'],
                    [/客厅打印机|大标签打印机/g, '大标签打印机'],
                    [/书房标签打印机|桌游区打印机|阳台标签打印机|书房文件打印机|书房照片打印机/g, '示例标签打印机'],
                    [/书房|阳台|桌游区|客厅/g, '示例'],
                    [/模拟打印机/g, '示例打印机'],
                    [/模拟虚拟打印机/g, '示例打印机'],
                    [/\\b(?:192\\.168\\.\\d{1,3}\\.\\d{1,3}|127\\.0\\.0\\.1)(?::\\d+)?\\b/g, 'printer.local:8000'],
                    [/S[5]732|Magic[Bb]ear/gi, '示例'],
                ];
                const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
                let node;
                while ((node = walker.nextNode())) {
                    if (['SCRIPT','STYLE'].includes(node.parentElement?.tagName)) continue;
                    for (const [pattern, replacement] of replacements)
                        node.nodeValue = node.nodeValue.replace(pattern, replacement);
                }
            }""")
            page.wait_for_timeout(300)
            text = page.locator("body").inner_text()
            if re.search(r"192[.]168[.]|S[5]732|Magic[Bb]ear|客厅|书房|阳台|桌游区|"
                         r"[\w.+-]+@[\w.-]+[.][A-Za-z]{2,}", text, re.IGNORECASE):
                raise RuntimeError(f"{filename} 包含不应公开的文本")
            optimized(Image.open(io.BytesIO(page.screenshot())), OUTPUT / filename)

        def capture_desktop_label_editor():
            desktop = page_for(1440, 900, dark=True)
            desktop.goto(base + "/labels.html#templates")
            desktop.get_by_role("button", name="以此新建").first.wait_for(timeout=20000)
            desktop.locator("#templateShowAllPrinters").check()
            desktop.locator("#templateSearchInput").fill("冰箱食品")
            desktop.wait_for_timeout(1000)
            desktop.get_by_role("button", name="以此新建").first.click()
            desktop.wait_for_function("location.hash === '#editor'")
            desktop.locator('.app-nav-top [data-app-tab="labels"][aria-current="page"]').wait_for()
            desktop.wait_for_timeout(1400)
            clean_and_save(desktop, "desktop-label-editor.png")
            desktop.close()

        if desktop_label_editor_only:
            capture_desktop_label_editor()
            browser.close()
            return

        mobile = page_for(390, 844, mobile=True)
        mobile.goto(base + "/index.html")
        mobile.locator("#printerSelect option").first.wait_for(state="attached")
        mobile.locator("#fileInput").set_input_files(str(sample))
        mobile.locator("#previewPages img").first.wait_for(state="visible", timeout=30000)
        mobile.locator("#previewViewport").scroll_into_view_if_needed()
        mobile.evaluate("window.scrollBy(0, 100)")
        mobile.wait_for_timeout(700)
        clean_and_save(mobile, "mobile-print.png")
        mobile.close()

        mobile = page_for(390, 844, mobile=True)
        mobile.goto(base + "/labels.html#templates")
        mobile.locator(".tpl-printer-card-name").filter(has_text=PRINTER).wait_for(timeout=20000)
        clean_and_save(mobile, "mobile-templates-printers.png")
        # Text was changed for the screenshot only; use the stable data attribute.
        mobile.locator('.tpl-printer-card[data-printer-name="Mock Mono"]').click()
        mobile.get_by_role("button", name="以此新建").first.wait_for(timeout=20000)
        mobile.locator("img[src^='blob:']").first.wait_for(timeout=20000)
        mobile.wait_for_timeout(1200)
        clean_and_save(mobile, "mobile-templates.png")
        card = mobile.locator('.tpl-card[data-tpl-id="builtin:fridge-food-50x40"]')
        if not card.count():
            raise RuntimeError("未找到指定内置食品模板")
        card.get_by_role("button", name="以此新建").click()
        mobile.wait_for_function("location.hash === '#editor'")
        mobile.wait_for_timeout(1500)
        clean_and_save(mobile, "mobile-label-editor.png")
        mobile.close()

        desktop = page_for(1440, 900)
        desktop.goto(base + "/index.html")
        desktop.locator("#printerSelect option").first.wait_for(state="attached")
        desktop.locator("#fileInput").set_input_files(str(sample))
        desktop.locator("#previewPages img").first.wait_for(state="visible", timeout=30000)
        desktop.wait_for_timeout(700)
        clean_and_save(desktop, "desktop-print.png")
        desktop.locator("#driverAdvancedDetails summary").click()
        desktop.locator("#driverAdvancedBody").scroll_into_view_if_needed()
        desktop.wait_for_timeout(700)
        clean_and_save(desktop, "desktop-advanced.png")
        desktop.close()

        capture_desktop_label_editor()

        # 图标选择器（GHS 分组，多选 + 信号词）
        desktop = page_for(1440, 900, dark=True)
        desktop.goto(base + "/labels.html#templates")
        desktop.locator("#templateShowAllPrinters").check()
        desktop.locator("#templateSearchInput").fill("GHS 化学品")
        desktop.get_by_role("button", name="以此新建").first.click()
        desktop.wait_for_function("location.hash === '#editor'")
        desktop.locator('.palette-btn[data-add-type="icon"]').click()
        desktop.locator("#iconPickerTabs .icon-picker-tab").first.wait_for(timeout=20000)
        desktop.locator('#iconPickerTabs .icon-picker-tab[data-icon-group="ghs"]').click()
        for icon_name in ("ghs02", "ghs05", "ghs07"):
            desktop.locator(f'#iconPickerGrid .icon-picker-item[data-icon-name="{icon_name}"]').click()
        desktop.locator('#iconPickerGrid img[src^="blob:"]').first.wait_for(timeout=20000)
        desktop.locator('#iconPickerGrid img[class*="is-loading"]').first.wait_for(state="detached")
        desktop.wait_for_timeout(400)
        clean_and_save(desktop, "desktop-icon-picker.png")
        desktop.close()

        # 模板库：安全警示分类（含可爱花边 / 警示牌 / GHS 模板）
        desktop = page_for(1440, 900)
        # 预置筛选（打印机 / 分类 / 显示全部），刷新后直接进入模板浏览步骤
        desktop.goto(base + "/labels.html#templates")
        desktop.evaluate(
            "([p, f]) => { localStorage.setItem('winprint_label_tpl_printer_v1', p);"
            " localStorage.setItem('winprint_label_template_filters_v1', f); }",
            [PRINTER, json.dumps({"showAllPrinters": True, "category": "安全警示",
                                  "size": "all", "query": ""})])
        desktop.reload()
        desktop.locator("#templateShowAllPrinters").check()
        desktop.locator(".tpl-card").first.wait_for(timeout=20000)
        desktop.wait_for_timeout(2000)
        # 模板库列表滚动到末尾，露出安全警示里其余模板卡片
        desktop.evaluate("() => { const list = document.querySelector('#templateList');"
                         " const card = list && list.querySelectorAll('.tpl-card')[5];"
                         " if (card) card.scrollIntoView({block: 'end'});"
                         " else if (list) list.scrollIntoView({block: 'end'}); }")
        desktop.wait_for_timeout(1500)
        clean_and_save(desktop, "templates-safety.png")
        desktop.close()

        desktop = page_for(1440, 900)
        desktop.goto(base + "/api.html")
        desktop.wait_for_timeout(1000)
        clean_and_save(desktop, "api-docs.png")
        desktop.close()
        browser.close()


if __name__ == "__main__":
    main()
