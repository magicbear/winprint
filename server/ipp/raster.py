"""Decode the chunked PWG Raster and Apple Raster modes advertised by IPP."""
import struct
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps

from ..documents import DocumentError

MAX_PAGES = 1000
MAX_PAGE_PIXELS = 100_000_000
MAX_DECODED_BYTES = 512 * 1024 * 1024


def _read(stream, size):
    data = stream.read(size)
    if len(data) != size:
        raise DocumentError("光栅文档截断")
    return data


def _word(data, offset):
    return struct.unpack_from(">I", data, offset)[0]


@dataclass(frozen=True)
class Page:
    width: int
    height: int
    dpi_x: int
    dpi_y: int
    mode: str
    stride: int
    pixel_bytes: int
    invert: bool = False


def _pwg(header):
    if header[:9] != b"PwgRaster":
        raise DocumentError("PWG Raster 页标识无效")
    width, height, _, depth, bits, stride, order, color = struct.unpack_from(">8I", header, 372)
    x, y = struct.unpack_from(">II", header, 276)
    types = {(18, 8, 8): ("L", 1), (19, 8, 24): ("RGB", 3),
             (3, 1, 1): ("1", 1)}
    mode = types.get((color, depth, bits))
    if order != 0 or mode is None or stride != (width * bits + 7) // 8:
        raise DocumentError("不支持该 PWG Raster 像素格式")
    return Page(width, height, x, y, mode[0], stride, mode[1], invert=color == 3)


def _urf(header):
    bits, color = header[:2]
    width, height, dpi = struct.unpack_from(">III", header, 12)
    if (bits, color) not in ((8, 0), (24, 1)):
        raise DocumentError("不支持该 Apple Raster 像素格式")
    pixel = bits // 8
    return Page(width, height, dpi, dpi, "L" if pixel == 1 else "RGB", width * pixel, pixel)


def _rows(stream, page):
    stride = page.stride
    output = bytearray(stride * page.height)
    position = 0
    white = b"\0" if page.invert else b"\xff"
    while position < len(output):
        repeat = _read(stream, 1)[0] + 1
        line = bytearray()
        while len(line) < stride:
            run = _read(stream, 1)[0]
            if run == 128:
                line.extend(white * (stride - len(line)))
                break
            count = (run + 1 if run < 128 else 257 - run) * page.pixel_bytes
            if len(line) + count > stride:
                raise DocumentError("光栅像素行超出声明宽度")
            if run < 128:
                line.extend(_read(stream, page.pixel_bytes) * (run + 1))
            else:
                line.extend(_read(stream, count))
        end = position + repeat * stride
        if end > len(output):
            raise DocumentError("光栅重复行超出声明高度")
        output[position:end] = line * repeat
        position = end
    return output


@dataclass
class RasterDocument:
    paths: list[Path]
    sizes: list[tuple[float, float]]
    full_sheet = True

    def render_page(self, page, dpi, max_pixels):
        with Image.open(self.paths[page - 1]) as image:
            image.thumbnail((max_pixels, max_pixels), Image.Resampling.LANCZOS)
            return image.convert("RGB")


def decode_raster(stream, mime, directory):
    apple = mime == "image/urf"
    marker = b"UNIRAST\0" if apple else b"RaS2"
    if _read(stream, len(marker)) != marker:
        raise DocumentError("光栅文档标识无效")
    count = _word(_read(stream, 4), 0) if apple else 0
    if count == 0xffffffff:
        count = 0
    if count > MAX_PAGES:
        raise DocumentError("光栅页数超过上限")
    header_size = 32 if apple else 1796
    paths, sizes = [], []
    total = 0
    while header := stream.read(header_size):
        if len(header) != header_size or len(paths) >= MAX_PAGES or count and len(paths) >= count:
            raise DocumentError("光栅页头或页数无效")
        page = _urf(header) if apple else _pwg(header)
        total += page.stride * page.height
        if (min(page.width, page.height, page.dpi_x, page.dpi_y) <= 0
                or max(page.dpi_x, page.dpi_y) > 2400
                or page.width * page.height > MAX_PAGE_PIXELS or total > MAX_DECODED_BYTES):
            raise DocumentError("光栅文档超过解码尺寸限制")
        data = _rows(stream, page)
        path = directory / f"raster-{len(paths)}.png"
        with Image.frombytes(page.mode, (page.width, page.height), bytes(data)) as image:
            if page.invert:
                with ImageOps.invert(image.convert("L")) as grayscale:
                    grayscale.save(path)
            else:
                image.save(path)
        paths.append(path)
        sizes.append((page.width * 25.4 / page.dpi_x, page.height * 25.4 / page.dpi_y))
    if not paths or count and len(paths) != count:
        raise DocumentError("光栅实际页数不符")
    return RasterDocument(paths, sizes)
