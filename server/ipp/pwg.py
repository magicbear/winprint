"""Write the PWG Raster subset used when the gateway performs layout."""
import struct

from PIL import Image

from ..layout import render_bands

MAX_OUTPUT_BYTES = 512 * 1024 * 1024


def _rows(image, channels):
    width, height = image.size
    data = memoryview(image.tobytes())
    stride = width * channels
    pos = 0
    while pos < height:
        row = data[pos * stride:(pos + 1) * stride]
        repeat = 1
        while pos + repeat < height and repeat < 256:
            next_row = data[(pos + repeat) * stride:(pos + repeat + 1) * stride]
            if row != next_row:
                break
            repeat += 1
        yield bytes([repeat - 1])
        for offset in range(0, width, 128):
            pixels = min(128, width - offset)
            start = offset * channels
            chunk = bytes(row[start:start + pixels * channels])
            pixel = chunk[:channels]
            if chunk == pixel * pixels:
                yield bytes([pixels - 1]) + pixel
            else:
                yield bytes([257 - pixels]) + chunk
        pos += repeat


def write_page(output, document, page, sheet, settings, dpi_x, dpi_y, pages, *,
               quality=4, sheet_back="normal", back=False, rgb=False, rotate=False):
    """Write a network-order PWG page. The caller writes the RaS2 sync word."""
    width = round(sheet.width_mm * dpi_x / 25.4)
    height = round(sheet.height_mm * dpi_y / 25.4)
    if min(width, height) < 1 or width * height > 512_000_000:
        raise ValueError("上游 PWG 页面超过光栅尺寸限制")
    duplex = settings.duplex
    # Backside transformations are from PWG 5102.4, Table 9.
    x_flip = back and ((duplex == "long" and sheet_back == "rotated") or
                       (duplex == "short" and sheet_back in ("flipped", "manual-tumble")))
    y_flip = back and ((duplex == "long" and sheet_back in ("flipped", "rotated")) or
                       (duplex == "short" and sheet_back == "manual-tumble"))
    channels = 1 if settings.color == "mono" and not rgb else 3
    _write_header(output, width, height, channels, dpi_x, dpi_y, pages, duplex, quality, x_flip, y_flip)
    for band in render_bands(document, page, sheet, settings, dpi_x, dpi_y, reverse=y_flip, rotate=rotate):
        if x_flip or y_flip:
            operation = (Image.Transpose.ROTATE_180 if x_flip and y_flip else
                         Image.Transpose.FLIP_LEFT_RIGHT if x_flip else Image.Transpose.FLIP_TOP_BOTTOM)
            with band.transpose(operation) as transformed:
                _write_band(output, transformed, channels)
        else:
            _write_band(output, band, channels)
        if output.tell() > MAX_OUTPUT_BYTES:
            raise ValueError("生成的 PWG 文档超过 512 MiB")


def _write_band(output, band, channels):
    if channels == 3 and band.mode == "L":
        with band.convert("RGB") as rgb:
            output.writelines(_rows(rgb, channels))
    else:
        output.writelines(_rows(band, channels))


def _write_header(output, width, height, channels, dpi_x, dpi_y, pages, duplex, quality, x_flip, y_flip):
    header = bytearray(1796)
    header[:9] = b"PwgRaster"
    struct.pack_into(">III", header, 272, int(duplex != "none"), dpi_x, dpi_y)
    struct.pack_into(">II", header, 352, round(width * 72 / dpi_x), round(height * 72 / dpi_y))
    struct.pack_into(">I", header, 368, int(duplex == "short"))
    struct.pack_into(">8I", header, 372, width, height, 0, 8, channels * 8,
                     width * channels, 0, 18 if channels == 1 else 19)
    struct.pack_into(">I", header, 420, channels)
    struct.pack_into(">Iii6I", header, 452, pages, -1 if x_flip else 1, -1 if y_flip else 1,
                     0, 0, width, height, 0xffffff, quality)
    output.write(header)
