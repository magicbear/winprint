import shutil

from .base import PrinterBackend, PrinterNotFound, software_runs
from .printticket import normalize_advanced_input
from ..layout import Rect, Sheet, landscape_for, paper_size, render_sheet


COLOR_NAME = "Mock Color Duplex"
MONO_NAME = "Mock Mono"
VIRTUAL_NAME = "Microsoft Print to PDF"

MOCK_ADVANCED = {
    COLOR_NAME: {
        "source": "mock",
        "features": [
            {
                "name": "psk:PageOutputQuality",
                "display_name": "打印质量",
                "kind": "select",
                "group": "画质与色彩",
                "description": "",
                "parent": None,
                "default": "ns0000:Standard",
                "options": [
                    {"name": "ns0000:Draft", "display_name": "经济（省墨）", "constrained": False},
                    {"name": "ns0000:Standard", "display_name": "标准", "constrained": False},
                    {"name": "ns0000:HighQuality", "display_name": "高质量", "constrained": False},
                ],
            },
            {
                "name": "psk:PageBorderless",
                "display_name": "无边距打印",
                "kind": "boolean",
                "group": "纸张与版面",
                "description": "开启后四周边距设为 0（不可与双面同时开启）",
                "parent": None,
                "default": "psk:None",
                "on_value": "psk:Borderless",
                "off_value": "psk:None",
                "options": [
                    {"name": "psk:None", "display_name": "关", "constrained": False},
                    {"name": "psk:Borderless", "display_name": "开", "constrained": False},
                ],
            },
            {
                "name": "ns0000:PageFixRedEye",
                "display_name": "修正红眼",
                "kind": "boolean",
                "group": "画质与色彩",
                "description": "",
                "parent": None,
                "default": "psk:Off",
                "on_value": "psk:On",
                "off_value": "psk:Off",
                "options": [
                    {"name": "psk:Off", "display_name": "关", "constrained": False},
                    {"name": "psk:On", "display_name": "开", "constrained": False},
                ],
            },
            {
                "name": "psk:PageICMRenderingIntent",
                "display_name": "色彩渲染意图",
                "kind": "select",
                "group": "画质与色彩",
                "description": "",
                "parent": None,
                "default": "psk:Photographs",
                "options": [
                    {"name": "psk:Photographs", "display_name": "可感知（照片）", "constrained": False},
                    {"name": "psk:BusinessGraphics", "display_name": "饱和度（图表）", "constrained": False},
                    {"name": "psk:RelativeColorimetric", "display_name": "相对色度", "constrained": False},
                ],
            },
        ],
        "parameters": [
            {
                "name": "psk:JobBindAllDocumentsGutter",
                "display_name": "双面装订边宽度",
                "kind": "integer",
                "group": "纸张与版面",
                "description": "",
                "min": 0,
                "max": 30000,
                "step": 1000,
                "unit": "microns",
                "default": 0,
            },
        ],
    },
    MONO_NAME: {
        "source": "mock",
        "features": [
            {
                "name": "seagull.driver.common:JobMirrorEffect",
                "display_name": "镜像打印",
                "kind": "boolean",
                "group": "标签选项",
                "description": "",
                "parent": None,
                "default": "seagull.driver.common:OptNo",
                "on_value": "seagull.driver.common:OptYes",
                "off_value": "seagull.driver.common:OptNo",
                "options": [
                    {"name": "seagull.driver.common:OptNo", "display_name": "已禁用", "constrained": False},
                    {"name": "seagull.driver.common:OptYes", "display_name": "已启用", "constrained": False},
                ],
            },
            {
                "name": "seagull.driver.printer.tsc:JobPrintSpeed",
                "display_name": "打印速度",
                "kind": "select",
                "group": "标签选项",
                "description": "",
                "parent": None,
                "default": "seagull.driver.printer.tsc:opt101600",
                "options": [
                    {"name": "seagull.driver.printer.tsc:opt50800", "display_name": "50.8 mm/s", "constrained": False},
                    {"name": "seagull.driver.printer.tsc:opt101600", "display_name": "101.6 mm/s", "constrained": False},
                    {"name": "seagull.driver.printer.tsc:opt152400", "display_name": "152.4 mm/s", "constrained": False},
                ],
            },
        ],
        "parameters": [
            {
                "name": "seagull.driver.printer.tsc:JobDarknessLevel",
                "display_name": "打印浓度（暗度）",
                "kind": "integer",
                "group": "标签选项",
                "description": "",
                "min": 0,
                "max": 15,
                "step": 1,
                "unit": "level",
                "default": 7,
            },
        ],
    },
}


class MockBackend(PrinterBackend):
    def __init__(self, output_dir, max_copies=10):
        self.output_dir = output_dir
        self.max_copies = max_copies

    def printers(self):
        return [
            dict(name=name, default=name == COLOR_NAME, status="ready",
                 location="", comment="模拟打印机", jobs=0, driver=name, model=name)
            for name in (COLOR_NAME, MONO_NAME)
        ] + [
            dict(name=VIRTUAL_NAME, default=False, status="ready", location="",
                 comment="模拟虚拟打印机", jobs=0, driver="Microsoft Print To PDF",
                 model="Microsoft Print To PDF", port="PORTPROMPT:")
        ]

    def capabilities(self, name):
        if name not in (COLOR_NAME, MONO_NAME):
            raise PrinterNotFound("打印机不存在")
        color = name == COLOR_NAME
        papers = [(9, "A4", 210.0, 297.0), (1, "Letter", 215.9, 279.4)]
        bins = [dict(id=7, name="自动选择")]
        media = [dict(id=1, name="普通纸")]
        if color:
            papers += [(8, "A3", 297.0, 420.0), (118, "4x6", 101.6, 152.4)]
            bins += [dict(id=1, name="主纸盒"), dict(id=4, name="手动进纸")]
            media.append(dict(id=3, name="光面相纸"))
        return dict(
            papers=[dict(id=i, name=n, width_mm=w, height_mm=h) for i, n, w, h in papers],
            bins=bins, duplex=color, color=color,
            resolutions=[[600, 600], [300, 300]] if color else [[300, 300]],
            max_copies=min(999, self.max_copies), media_types=media,
            defaults=dict(paper_id=9, bin_id=7, orientation="portrait", duplex="none",
                          color="color" if color else "mono", dpi=600 if color else 300,
                          media_type_id=None),
        )

    def ipp_capabilities(self, name):
        caps = self.capabilities(name)
        caps["custom_size_range_mm"] = ((10, 20), (297, 1000))
        return caps

    def advanced_capabilities(self, name):
        if name not in (COLOR_NAME, MONO_NAME):
            raise PrinterNotFound("打印机不存在")
        return MOCK_ADVANCED[name]

    def resolve_advanced(self, name, settings, *, orientations=None, copies=1):
        if name not in (COLOR_NAME, MONO_NAME):
            raise PrinterNotFound("打印机不存在")
        flat = normalize_advanced_input(getattr(settings, "advanced", None))
        if not flat:
            return []
        spec = MOCK_ADVANCED[name]
        fmap = {f["name"]: f for f in spec["features"]}
        pmap = {p["name"]: p for p in spec["parameters"]}
        adjustments = []

        for key, val in flat.items():
            if key in fmap:
                f = fmap[key]
                target = (
                    (f["on_value"] if val else f["off_value"])
                    if isinstance(val, bool) and f["kind"] == "boolean"
                    else str(val)
                )
                if not any(o["name"] == target for o in f["options"]):
                    raise ValueError(f"高级设置“{f['display_name']}”不支持选项“{target}”")
                if key == "psk:PageBorderless" and target == "psk:Borderless" and settings.duplex != "none":
                    adjustments.append({
                        "name": key,
                        "display_name": f["display_name"],
                        "requested": "psk:Borderless",
                        "requested_display": "开",
                        "actual": "psk:None",
                        "actual_display": "关",
                        "reason": "双面打印与无边距冲突，已由驱动自动关闭",
                    })
            elif key in pmap:
                p = pmap[key]
                try:
                    num = int(val) if p["kind"] == "integer" else float(val)
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"高级设置“{p['display_name']}”必须为数值") from exc
                if p["min"] is not None and num < p["min"]:
                    raise ValueError(f"高级设置“{p['display_name']}”不能小于 {p['min']}")
                if p["max"] is not None and num > p["max"]:
                    raise ValueError(f"高级设置“{p['display_name']}”不能大于 {p['max']}")
        return adjustments

    def sheet(self, name, settings, landscape):
        paper = next(p for p in self.capabilities(name)["papers"] if p["id"] == settings.paper_id)
        width, height = getattr(settings, "custom_size_mm", None) or (paper["width_mm"], paper["height_mm"])
        if landscape:
            width, height = height, width
        flat = normalize_advanced_input(getattr(settings, "advanced", None))
        borderless = (
            name == COLOR_NAME
            and settings.duplex == "none"
            and flat.get("psk:PageBorderless") in (True, "psk:Borderless")
        )
        if borderless:
            return Sheet(width, height, Rect(0.0, 0.0, width, height))
        x, y = min(4.2, width / 4), min(4.2, height / 4)
        return Sheet(width, height, Rect(x, y, width - 2*x, height - 2*y))

    def print_document(self, name, settings, document, pages, job_id, file_name):
        directory = self.output_dir / job_id
        directory.mkdir(parents=True)
        dpi = min(600, settings.dpi or self.capabilities(name)["defaults"]["dpi"])
        stock = paper_size(settings, self.capabilities(name))
        dpi_y = min(600, getattr(settings, "dpi_y", None) or dpi)
        try:
            order = (page for run in software_runs(pages, settings) for page in run)
            for index, page in enumerate(order, 1):
                sheet = self.sheet(name, settings, landscape_for(document.sizes[page - 1], settings, stock))
                with render_sheet(document, page, sheet, settings, dpi, dpi_y) as image:
                    image.save(directory / f"{index:06d}.png")
        except Exception:
            shutil.rmtree(directory, ignore_errors=True)
            raise
        return []

    def queue(self, name):
        return {}

    def cancel(self, name, spool_ids):
        return False
