import base64
import binascii
import io
import math
import os
import re
from functools import lru_cache
from pathlib import Path

import barcode
import qrcode
import regex
from barcode.errors import BarcodeError
from fontTools.ttLib import TTCollection, TTFont, TTLibError
from PIL import Image, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError
from PIL import features

from .frame import draw_frame
from .icon import draw_icon
from .models import Barcode, Frame, Icon, ImageElement, Line, QRCode, Rectangle, Text
from .paper import printable_warnings

VARIABLE = re.compile(r"{{\s*([^{}]+?)\s*}}")
MAX_PIXELS = 32_000_000
MAX_IMAGE_BYTES = 4 * 1024 * 1024
MAX_TOTAL_IMAGE_BYTES = 8 * 1024 * 1024
MAX_ELEMENT_TEXT = 10_000
MAX_LABEL_TEXT = 200_000
MAX_BATCH_TEXT = 1_000_000
MAX_LAYER_PIXELS = 64_000_000
MAX_BATCH_LAYER_PIXELS = 128_000_000
MAX_LABEL_BATCH_PAGES = 10_000


def substitute(value, variables, warnings, *, budget=None, batch_budget=None):
    parts, length, end = [], 0, 0
    for match in VARIABLE.finditer(value):
        key = match.group(1)
        if key not in variables:
            warning = f"未提供变量：{key}"
            if warning not in warnings:
                warnings.append(warning)
            replacement = match.group(0)
        else:
            replacement = str(variables[key])
        literal = value[end:match.start()]
        length += len(literal) + len(replacement)
        if length > MAX_ELEMENT_TEXT:
            raise ValueError("变量替换后的元素文本过长")
        parts.extend((literal, replacement))
        end = match.end()
    length += len(value) - end
    if length > MAX_ELEMENT_TEXT:
        raise ValueError("变量替换后的元素文本过长")
    if budget is not None:
        budget["text"] = budget.get("text", 0) + length
        if budget["text"] > MAX_LABEL_TEXT:
            raise ValueError("标签文本总长度超过限制")
    if batch_budget is not None:
        batch_budget["text"] = batch_budget.get("text", 0) + length
        if batch_budget["text"] > MAX_BATCH_TEXT:
            raise ValueError("批量标签文本总长度超过限制")
    parts.append(value[end:])
    return "".join(parts)


def _font_paths(family, bold):
    windows = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    win = {
        "sans": ["msyhbd.ttc" if bold else "msyh.ttc", "simhei.ttf", "simsun.ttc"],
        "serif": (["simsun.ttc", "msyhbd.ttc", "simhei.ttf"] if bold
                  else ["simsun.ttc", "msyh.ttc"]),
        "mono": ["Dengb.ttf" if bold else "Deng.ttf", "msyh.ttc"],
    }
    suffix = "-Bold" if bold else ""
    linux = {
        "sans": ["/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc" if bold
                 else "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
                 f"/usr/share/fonts/truetype/dejavu/DejaVuSans{suffix}.ttf"],
        "serif": ["/usr/share/fonts/opentype/noto/NotoSerifCJK-Bold.ttc" if bold
                  else "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc",
                  f"/usr/share/fonts/truetype/dejavu/DejaVuSerif{suffix}.ttf"],
        "mono": [f"/usr/share/fonts/truetype/dejavu/DejaVuSansMono{suffix}.ttf"],
    }
    return [*(windows / name for name in win[family]), *map(Path, linux[family])]


@lru_cache(maxsize=512)
def _load_font(path, size, index=0):
    return ImageFont.truetype(str(path), size=size, index=index)


@lru_cache(maxsize=128)
def _font_faces(path):
    try:
        if Path(path).suffix.lower() != ".ttc":
            return (0,)
        with TTCollection(path, lazy=True) as collection:
            count = len(collection.fonts)
        names = [(index, _load_font(path, 12, index).getname()[0].casefold())
                 for index in range(count)]
        return tuple(index for index, _ in sorted(
            names, key=lambda item: (" ui" in item[1], " sc" not in item[1], item[0])))
    except (OSError, TTLibError, ValueError):
        return (0,)


@lru_cache(maxsize=256)
def _font_coverage(path, index):
    try:
        with TTFont(path, fontNumber=index, lazy=True) as font:
            return frozenset((font.getBestCmap() or {}).keys())
    except (OSError, TTLibError, ValueError):
        return frozenset()


def font_for(family, bold, italic, size):
    for path in _font_paths(family, bold):
        if path.is_file():
            try:
                return _load_font(str(path), size, _font_faces(str(path))[0])
            except OSError:
                continue
    return ImageFont.load_default(size=size)


def _text(layer, element, value, scale, warnings):
    draw = ImageDraw.Draw(layer)
    width, height = layer.size
    available = max(1, width - (math.ceil(height * 0.2) if element.italic else 0))
    paths = list(dict.fromkeys(path for family in (element.font, "sans", "serif", "mono")
                               for path in _font_paths(family, element.bold) if path.is_file()))
    missing = set()
    bidirectional = bool(regex.search(r"[\p{Script=Arabic}\p{Bidi_Class=R}\p{Bidi_Class=AL}]", value))
    if not features.check_feature("raqm") and bidirectional:
        warnings.append(f"文本“{element.id}”需要 RAQM 才能正确塑形和排序")

    @lru_cache(maxsize=4096)
    def select(cluster, size, preferred=None):
        required = {ord(char) for char in cluster if ord(char) not in (0x200d, 0xfe0f, 0xfe0e)}
        if preferred is not None:
            return preferred
        for path in paths:
            for index in _font_faces(str(path)):
                if required <= _font_coverage(str(path), index):
                    try:
                        return _load_font(str(path), size, index)
                    except OSError:
                        continue
        missing.add(cluster)
        return font_for(element.font, element.bold, element.italic, size)

    def layout(size):
        default = font_for(element.font, element.bold, element.italic, size)
        lines = []

        def append(runs, cluster, font):
            if runs and runs[-1][1] == font:
                runs[-1] = (runs[-1][0] + cluster, font)
            else:
                runs.append((cluster, font))

        def width_of(runs):
            return sum(draw.textlength(text, font=font) for text, font in runs)

        for paragraph in value.split("\n"):
            current = []
            preferred = None
            if bidirectional:
                required = {ord(char) for char in paragraph if ord(char) not in (0x200d, 0xfe0f, 0xfe0e)}
                for path in paths:
                    for index in _font_faces(str(path)):
                        if required <= _font_coverage(str(path), index):
                            try:
                                preferred = _load_font(str(path), size, index)
                                break
                            except OSError:
                                continue
                    if preferred is not None:
                        break
                if preferred is None:
                    warning = f"文本“{element.id}”跨字体双向排版可能不正确"
                    if warning not in warnings:
                        warnings.append(warning)
            for token in regex.findall(r"\s+|[^\s]+", paragraph):
                clusters = [(cluster, select(cluster, size, preferred)) for cluster in regex.findall(r"\X", token)]
                token_runs = []
                for cluster, font in clusters:
                    append(token_runs, cluster, font)
                combined = list(current)
                for text, font in token_runs:
                    append(combined, text, font)
                if element.wrap and current and width_of(combined) > available:
                    lines.append(current)
                    current = []
                    if token.isspace():
                        continue
                if not element.wrap or width_of(token_runs) <= available:
                    for text, font in token_runs:
                        append(current, text, font)
                    continue
                start = 0
                while start < len(clusters):
                    low, high = start + 1, len(clusters)
                    while low < high:
                        mid = (low + high + 1) // 2
                        candidate = list(current)
                        for cluster, font in clusters[start:mid]:
                            append(candidate, cluster, font)
                        if width_of(candidate) <= available:
                            low = mid
                        else:
                            high = mid - 1
                    for cluster, font in clusters[start:low]:
                        append(current, cluster, font)
                    start = low
                    if start < len(clusters):
                        lines.append(current)
                        current = []
            lines.append(current)
        metrics = []
        for runs in lines:
            fonts = [font for _, font in runs] or [default]
            ascent = max(font.getmetrics()[0] for font in fonts)
            descent = max(font.getmetrics()[1] for font in fonts)
            x, left, right, top, bottom = 0, 0, 0, 0, ascent + descent
            for cluster, font in runs:
                length = draw.textlength(cluster, font=font)
                synth = int(element.bold and "bold" not in font.getname()[1].casefold())
                bounds = draw.textbbox((x, ascent), cluster, font=font, anchor="ls", stroke_width=synth)
                left, right = min(left, bounds[0]), max(right, bounds[2])
                top, bottom = min(top, bounds[1]), max(bottom, bounds[3])
                x += length
            metrics.append((ascent - top, max(1, bottom - top), left, max(right, x)))
        fits = sum(item[1] for item in metrics) <= height and all(
            right - left <= available for _, _, left, right in metrics)
        return lines, metrics, fits

    size = max(1, round(element.font_size_pt * scale * 25.4 / 72))
    lines, metrics, fits = layout(size)
    if element.shrink_to_fit and not fits:
        low, high = 1, size
        while low < high:
            mid = (low + high + 1) // 2
            if layout(mid)[2]:
                low = mid
            else:
                high = mid - 1
        lines, metrics, fits = layout(low)
    if not fits:
        warnings.append(f"文本“{element.id}”超出元素范围，可能被裁切")
    if missing:
        warnings.append(f"文本“{element.id}”含字体无法显示的字符：{''.join(sorted(missing))[:20]}")
    total = sum(metric[1] for metric in metrics)
    y = {"top": 0, "middle": (height - total) / 2, "bottom": height - total}[element.valign]
    for runs, (ascent, line_height, left, right) in zip(lines, metrics):
        line_width = right - left
        x = {"left": -left, "center": (available - line_width) / 2 - left,
             "right": available - right}[element.align]
        for cluster, font in runs:
            length = draw.textlength(cluster, font=font)
            synth = int(element.bold and "bold" not in font.getname()[1].casefold())
            draw.text((round(x), round(y + ascent)), cluster, font=font,
                      fill=element.color, stroke_width=synth, stroke_fill=element.color, anchor="ls")
            x += length
        y += line_height


def _barcode(element, value, width, height, scale_x, scale_y, *, strict=True):
    try:
        if not value:
            raise ValueError("条码数据不能为空")
        digits = {"ean13": 12, "ean8": 7, "upca": 11}
        if element.symbology in digits:
            length = digits[element.symbology]
            if not value.isascii() or not value.isdigit() or len(value) not in (length, length + 1):
                raise ValueError(f"需要 {length} 位数据，或包含校验位的 {length + 1} 位数字")
        if element.symbology == "itf" and (not value.isascii() or not value.isdigit() or len(value) % 2):
            raise ValueError("ITF 条码需要偶数位数字")
        options = {"add_checksum": False} if element.symbology == "code39" else {}
        code = barcode.get_barcode_class(element.symbology)(value, **options)
        if element.symbology in digits and len(value) == digits[element.symbology] + 1:
            if value != code.get_fullcode():
                raise ValueError("校验位不正确")
        bars = code.build()[0]
    except (BarcodeError, ValueError, IndexError) as exc:
        raise ValueError(f"条码“{element.id}”数据无效：{exc}") from exc
    quiet_left, quiet_right = {"ean13": (11, 7), "upca": (9, 9), "ean8": (7, 7)}.get(
        element.symbology, (10, 10))
    unit = width // (len(bars) + quiet_left + quiet_right)
    if strict and element.symbology in ("ean13", "ean8", "upca"):
        unit = min(unit, math.floor(0.66 * scale_x))
    # 零售码按 GS1 下限；其余码制允许 300dpi 下 2 点（≈0.17mm），热敏/喷墨标签机可稳定识读
    minimum = 0.264 if element.symbology in ("ean13", "ean8", "upca") else 0.169
    if unit < (max(2, math.ceil(minimum * scale_x)) if strict else 1):
        raise ValueError(f"条码“{element.id}”过窄，请增加宽度或提高分辨率")
    image = Image.new("RGBA", (width, height), "white")
    draw = ImageDraw.Draw(image)
    text_height = max(1, height // 5) if element.show_text else 0
    bar_height = height - text_height
    min_height = (22.85 * (unit / scale_x) / 0.33 if element.symbology in ("ean13", "upca") else
                  18.23 * (unit / scale_x) / 0.33 if element.symbology == "ean8" else 5)
    if bar_height < (math.ceil(min_height * scale_y) if strict else 1):
        raise ValueError(f"条码“{element.id}”高度过小，请增加高度")
    extra = width - (len(bars) + quiet_left + quiet_right) * unit
    left = quiet_left * unit + extra // 2
    for index, bit in enumerate(bars):
        if bit == "1":
            x = left + index * unit
            draw.rectangle((x, 0, x + unit - 1, bar_height - 1), fill="black")
    if element.show_text:
        value = code.get_fullcode()
        size = text_height
        font = font_for("mono", False, False, size)
        while size > 1 and draw.textlength(value, font=font) > width:
            size -= 1
            font = font_for("mono", False, False, size)
        x = (width - draw.textlength(value, font=font)) / 2
        draw.text((round(x), bar_height), value, font=font, fill="black", anchor="lt")
    return image


def _qrcode(element, value, width, height, scale_x, scale_y):
    try:
        code = qrcode.QRCode(error_correction=getattr(qrcode.constants, f"ERROR_CORRECT_{element.ecc}"),
                             border=4, box_size=1)
        code.add_data(value)
        code.make(fit=True)
        matrix = code.get_matrix()
    except (ValueError, qrcode.exceptions.DataOverflowError) as exc:
        raise ValueError(f"二维码“{element.id}”数据无效：{exc}") from exc
    n = len(matrix)
    min_x, min_y = max(2, math.ceil(0.25 * scale_x)), max(2, math.ceil(0.25 * scale_y))
    candidates = []
    for unit_x in range(min_x, width // n + 1):
        unit_y = round(unit_x * scale_y / scale_x)
        if min_y <= unit_y <= height // n and abs(unit_x / scale_x - unit_y / scale_y) <= (
                0.02 * max(unit_x / scale_x, unit_y / scale_y)):
            candidates.append((unit_x, unit_y))
    if not candidates:
        raise ValueError(f"二维码“{element.id}”尺寸过小，无法显示")
    unit_x, unit_y = candidates[-1]
    image = Image.new("RGBA", (width, height), "white")
    draw = ImageDraw.Draw(image)
    left, top = (width - n * unit_x) // 2, (height - n * unit_y) // 2
    for y, row in enumerate(matrix):
        for x, black in enumerate(row):
            if black:
                draw.rectangle((left + x * unit_x, top + y * unit_y,
                                left + (x + 1) * unit_x - 1, top + (y + 1) * unit_y - 1), fill="black")
    return image


def _image(element, width, height, image_loader, budget, batch_budget):
    if element.src.startswith("data:"):
        match = re.fullmatch(r"data:image/[a-zA-Z0-9.+-]+;base64,(.*)", element.src, re.DOTALL)
        if not match:
            raise ValueError("图片 data URI 格式无效")
        if len(match.group(1)) > 4 * math.ceil(MAX_IMAGE_BYTES / 3):
            raise ValueError("标签图片超过 4 MiB")
        try:
            data = base64.b64decode(match.group(1), validate=True)
        except (ValueError, binascii.Error) as exc:
            raise ValueError("图片 base64 数据无效") from exc
    else:
        data = image_loader(element.src)
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError("标签图片超过 4 MiB")
    budget["bytes"] += len(data)
    if budget["bytes"] > MAX_TOTAL_IMAGE_BYTES:
        raise ValueError("标签图片总大小超过 8 MiB")
    try:
        with Image.open(io.BytesIO(data)) as original:
            if original.format not in ("PNG", "JPEG", "WEBP", "GIF", "TIFF", "BMP", "HEIF"):
                raise ValueError("不支持该标签图片格式")
            budget["pixels"] += original.width * original.height
            if budget["pixels"] > MAX_PIXELS:
                raise ValueError("图片尺寸过大")
            if batch_budget is not None:
                batch_budget["bytes"] += len(data)
                batch_budget["pixels"] += original.width * original.height
                if batch_budget["bytes"] > 64 * 1024 * 1024 or batch_budget["pixels"] > 128_000_000:
                    raise ValueError("批量标签图片总量超过限制，请分批打印")
            with ImageOps.exif_transpose(original).convert("RGBA") as source:
                if element.fit == "stretch":
                    return source.resize((width, height), Image.Resampling.LANCZOS)
                if element.fit == "cover":
                    return ImageOps.fit(source, (width, height), Image.Resampling.LANCZOS)
                source.thumbnail((width, height), Image.Resampling.LANCZOS)
                result = Image.new("RGBA", (width, height))
                result.alpha_composite(source, ((width - source.width) // 2, (height - source.height) // 2))
                return result
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError("无法读取标签图片") from exc


def validate_label_images(label, image_loader):
    budget = {"bytes": 0, "pixels": 0}
    for element in label.elements:
        if isinstance(element, ImageElement):
            with _image(element, 1, 1, image_loader, budget, None):
                pass


def render_label(label, variables=None, *, scale=None, dpi=None, image_loader=None, batch_budget=None):
    variables = variables or {}
    image_loader = image_loader or (lambda _: (_ for _ in ()).throw(ValueError("未提供图片文件读取器")))
    scale_x, scale_y = (dpi[0] / 25.4, dpi[1] / 25.4) if dpi else (
        (scale or label.dpi / 25.4), (scale or label.dpi / 25.4))
    width, height = max(1, round(label.width_mm * scale_x)), max(1, round(label.height_mm * scale_y))
    if width * height > MAX_PIXELS:
        raise ValueError("标签渲染尺寸过大")
    output = Image.new("RGB", (width, height), label.background)
    warnings = []
    image_budget = {"bytes": 0, "pixels": 0}
    work_budget = {"text": 0, "layers": 0}
    for element in label.elements:
        if isinstance(element, Line):
            ImageDraw.Draw(output).line(
                (round(element.x_mm * scale_x), round(element.y_mm * scale_y),
                 round(element.x2_mm * scale_x), round(element.y2_mm * scale_y)),
                fill=element.stroke, width=max(1, round(element.stroke_mm * min(scale_x, scale_y))))
            continue
        rw, rh = ((element.h_mm, element.w_mm) if element.rotate in (90, 270)
                  else (element.w_mm, element.h_mm))
        left = element.x_mm + (element.w_mm - rw) / 2
        top = element.y_mm + (element.h_mm - rh) / 2
        if left >= label.width_mm or top >= label.height_mm or left + rw <= 0 or top + rh <= 0:
            continue
        sx, sy = (scale_y, scale_x) if element.rotate in (90, 270) else (scale_x, scale_y)
        w, h = max(1, round(element.w_mm * sx)), max(1, round(element.h_mm * sy))
        if w * h > MAX_PIXELS:
            raise ValueError(f"标签元素“{element.id}”尺寸过大")
        work_budget["layers"] += w * h
        if work_budget["layers"] > MAX_LAYER_PIXELS:
            raise ValueError("标签元素渲染像素总数超过限制")
        if batch_budget is not None:
            batch_budget["layers"] = batch_budget.get("layers", 0) + w * h
            if batch_budget["layers"] > MAX_BATCH_LAYER_PIXELS:
                raise ValueError("批量标签元素渲染像素总数超过限制")
        layer = Image.new("RGBA", (w, h))
        if isinstance(element, Text):
            _text(layer, element, substitute(element.text, variables, warnings, budget=work_budget,
                                              batch_budget=batch_budget), min(sx, sy), warnings)
            if element.italic:
                layer = layer.transform(layer.size, Image.Transform.AFFINE,
                                        (1, 0.2, -0.2 * h, 0, 1, 0),
                                        Image.Resampling.BICUBIC)
        elif isinstance(element, Barcode):
            missing = any(match.group(1) not in variables for match in VARIABLE.finditer(element.data))
            value = substitute(element.data, variables, warnings, budget=work_budget, batch_budget=batch_budget)
            if missing:
                warnings.append(f"条码“{element.id}”缺少变量，未生成条码")
                placeholder = Text(id=element.id, type="text", x_mm=element.x_mm, y_mm=element.y_mm,
                                   w_mm=element.w_mm, h_mm=element.h_mm, text=value,
                                   font_size_pt=10, align="center", valign="middle", shrink_to_fit=True)
                _text(layer, placeholder, value, min(sx, sy), warnings)
            else:
                layer = _barcode(element, value, w, h, sx, sy, strict=dpi is not None)
                if dpi is None:
                    warnings.append(f"条码“{element.id}”仅为预览，实际可扫性需按打印机分辨率验证")
        elif isinstance(element, QRCode):
            layer = _qrcode(element, substitute(element.data, variables, warnings, budget=work_budget,
                                                 batch_budget=batch_budget), w, h, sx, sy)
        elif isinstance(element, ImageElement):
            layer = _image(element, w, h, image_loader, image_budget, batch_budget)
        elif isinstance(element, Rectangle):
            stroke = round(element.stroke_mm * min(sx, sy))
            ImageDraw.Draw(layer).rounded_rectangle(
                (0, 0, w - 1, h - 1), radius=round(element.radius_mm * min(sx, sy)),
                fill=element.fill, outline=element.stroke if stroke else None, width=stroke)
        elif isinstance(element, Frame):
            draw_frame(layer, element, sx, sy)
        elif isinstance(element, Icon):
            draw_icon(layer, element, sx, sy)
        if element.rotate:
            layer = layer.rotate(-element.rotate, expand=True)
        x = round((element.x_mm + element.w_mm / 2) * scale_x - layer.width / 2)
        y = round((element.y_mm + element.h_mm / 2) * scale_y - layer.height / 2)
        output.paste(layer, (x, y), layer)
    return output, warnings


class LabelDocument:
    full_sheet = True
    validation_budget = None

    def __init__(self, label, variables, image_loader, batch_budget=None, allowed_clips=()):
        self.label = label
        self.variables = variables
        self.image_loader = image_loader
        self.batch_budget = batch_budget
        self.allowed_clips = set(allowed_clips)
        self.sizes = [(label.width_mm, label.height_mm)]

    def _variables_for_page(self, page):
        return self.variables

    def validate_printable(self, sheet):
        for kind, warning in printable_warnings(self.label, sheet):
            if kind in ("barcode", "qrcode") or warning not in self.allowed_clips:
                raise ValueError(f"{warning}；实际纸张可打印区域与预检不符")

    def validate_device(self, page, sheet, settings, dpi_x, dpi_y):
        if settings.reverse_orientation:
            from ..layout import _reverse_rect, Sheet
            sheet = Sheet(sheet.width_mm, sheet.height_mm, _reverse_rect(sheet.printable, sheet))
        self.validate_printable(sheet)
        image, _ = self.render_label_page(page, dpi_x, dpi_y, self.validation_budget)
        image.close()

    def render_label_page(self, page, dpi_x, dpi_y, batch_budget=None):
        if batch_budget is not None:
            pixels = (max(1, round(self.label.width_mm * dpi_x / 25.4)) *
                      max(1, round(self.label.height_mm * dpi_y / 25.4)))
            batch_budget["output_pixels"] += pixels
            if batch_budget["output_pixels"] > 128_000_000:
                raise ValueError("批量标签实际渲染像素总数超过限制")
        return render_label(self.label, self._variables_for_page(page), dpi=(dpi_x, dpi_y),
                            image_loader=self.image_loader, batch_budget=batch_budget)

    def render_device_page(self, page, dpi_x, dpi_y):
        return self.render_label_page(page, dpi_x, dpi_y, self.batch_budget)[0]

    def render_page(self, page, dpi, max_pixels):
        return self.render_device_page(page, dpi, dpi)


class LabelBatchDocument(LabelDocument):
    def __init__(self, label, records, copies, image_loader, batch_budget):
        super().__init__(label, {}, image_loader, batch_budget)
        if not records or copies < 1:
            raise ValueError("批量标签必须包含记录且份数至少为 1")
        self.pages_per_record = len(self.sizes)
        if self.pages_per_record * len(records) * copies > MAX_LABEL_BATCH_PAGES:
            raise ValueError(f"批量标签最多 {MAX_LABEL_BATCH_PAGES} 页，请分批打印")
        self.records = records
        self.sizes *= len(records) * copies
        self.validation_budget = {"bytes": 0, "pixels": 0, "output_pixels": 0}

    def _variables_for_page(self, page):
        return self.records[((page - 1) // self.pages_per_record) % len(self.records)]
