import math
import re
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from threading import Lock

import pypdfium2 as pdfium
from PIL import Image, ImageOps
from pillow_heif import register_heif_opener

register_heif_opener()
PDFIUM_LOCK = Lock()

EXTENSIONS = {
    ".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".webp": "WEBP",
    ".heic": "HEIF", ".heif": "HEIF", ".tif": "TIFF", ".tiff": "TIFF",
    ".bmp": "BMP", ".gif": "GIF", ".pdf": "PDF",
}


class DocumentError(ValueError):
    pass


def _image_size_mm(image):
    dpi = image.info.get("dpi", (300, 300))
    dpi = tuple(value if math.isfinite(value) and value > 0 else 300 for value in dpi)
    return tuple(pixels * 25.4 / resolution for pixels, resolution in zip(image.size, dpi))


def _upright(image):
    swapped = image.getexif().get(274) in (5, 6, 7, 8)
    result = ImageOps.exif_transpose(image)
    if swapped and "dpi" in result.info:
        result.info["dpi"] = result.info["dpi"][::-1]
    return result


@dataclass(frozen=True)
class Document:
    path: Path
    kind: str
    sizes: list[tuple[float, float]]

    @classmethod
    def inspect(cls, path, expected):
        try:
            if expected == "PDF":
                with PDFIUM_LOCK, pdfium.PdfDocument(path) as pdf:
                    sizes = [tuple(points * 25.4 / 72 for points in pdf.get_page_size(i))
                             for i in range(len(pdf))]
                if not sizes:
                    raise DocumentError("PDF 没有页面")
                return cls(path, "pdf", sizes)
            with Image.open(path) as image:
                if image.format != expected and (expected, image.format) != ("JPEG", "MPO"):
                    raise DocumentError("文件内容与扩展名不符")
                with _upright(image) as upright:
                    return cls(path, "image", [_image_size_mm(upright)])
        except DocumentError:
            raise
        except (OSError, ValueError, SyntaxError, OverflowError,
                Image.DecompressionBombError, pdfium.PdfiumError) as exc:
            raise DocumentError("无法读取文件，文件可能损坏或受密码保护") from exc

    def render_page(self, page, dpi, max_pixels):
        try:
            if self.kind == "pdf":
                width, height = self.sizes[page - 1]
                scale = min(dpi / 72, max_pixels * 25.4 / (72 * max(width, height)))
                with PDFIUM_LOCK, pdfium.PdfDocument(self.path) as pdf:
                    with closing(pdf[page - 1]) as pdf_page, closing(pdf_page.render(scale=scale)) as bitmap:
                        return bitmap.to_pil().convert("RGB")
            with Image.open(self.path) as image, _upright(image) as upright:
                with upright.convert("RGBA") as rgba:
                    rgba.thumbnail((max_pixels, max_pixels), Image.Resampling.LANCZOS)
                    rgb = Image.new("RGB", rgba.size, "white")
                    rgb.paste(rgba, mask=rgba.getchannel("A"))
                    return rgb
        except (OSError, ValueError, Image.DecompressionBombError, pdfium.PdfiumError) as exc:
            raise DocumentError("无法渲染所选页面") from exc


def page_ranges(spec, count):
    if not spec.strip():
        return list(range(1, count + 1))
    selected = set()
    for part in spec.split(","):
        match = re.fullmatch(r"\s*([0-9]+)\s*(?:-\s*([0-9]+)\s*)?", part)
        if match is None:
            raise DocumentError("页码格式无效，请使用 1-3,5")
        try:
            start = int(match[1])
            end = int(match[2] or match[1])
        except ValueError as exc:
            raise DocumentError("页码超出文档范围") from exc
        if not 1 <= start <= end <= count:
            raise DocumentError("页码超出文档范围或起止顺序错误")
        selected.update(range(start, end + 1))
    return sorted(selected)
