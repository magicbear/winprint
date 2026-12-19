import math
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Any, Literal

from PIL import Image, ImageOps
from pydantic import BaseModel, Field, PrivateAttr


class Settings(BaseModel):
    paper_id: int
    preset_id: str | None = None
    _driver_preset: bytes | None = PrivateAttr(default=None)
    _resolved_adjustments: list[dict[str, Any]] | None = PrivateAttr(default=None)
    advanced: dict[str, Any] | None = None
    orientation: Literal["auto", "portrait", "landscape"] = "auto"
    bin_id: int | None = None
    media_type_id: int | None = None
    duplex: Literal["none", "long", "short"] = "none"
    color: Literal["color", "mono"] = "color"
    copies: int = Field(default=1, ge=1)
    collate: bool = True
    page_ranges: str = ""
    fit: Literal["fit", "fill", "actual"] = "fit"
    margin_mm: float = Field(default=0, ge=0, allow_inf_nan=False)
    align: Literal["center", "top-left"] = "center"
    dpi: int | None = Field(default=None, ge=1)

    def validate_copies(self, maximum: int):
        if self.copies > maximum:
            raise ValueError(f"份数最多 {maximum} 份")


class DeviceSettings(Settings):
    """Additional device parameters used by protocol adapters."""
    custom_size_mm: tuple[float, float] | None = None
    dpi_y: int | None = None
    reverse_orientation: bool = False


@dataclass(frozen=True)
class Rect:
    x_mm: float
    y_mm: float
    width_mm: float
    height_mm: float


@dataclass(frozen=True)
class Sheet:
    width_mm: float
    height_mm: float
    printable: Rect


def paper_size(settings, capabilities):
    if custom := getattr(settings, "custom_size_mm", None):
        return custom
    return next(((paper["width_mm"], paper["height_mm"]) for paper in capabilities["papers"]
                 if paper["id"] == settings.paper_id), None)


def landscape_for(size, settings, stock=None):
    if settings.orientation == "auto":
        return (size[0] > size[1]) != bool(stock and stock[0] > stock[1])
    return settings.orientation == "landscape"


def place(size, sheet, settings):
    area = sheet.printable
    margin = settings.margin_mm
    clip = Rect(area.x_mm + margin, area.y_mm + margin,
                area.width_mm - 2 * margin, area.height_mm - 2 * margin)
    if min(clip.width_mm, clip.height_mm) <= 0:
        raise ValueError("边距过大，已无可打印区域")
    width, height = size
    factors = clip.width_mm / width, clip.height_mm / height
    factor = {"fit": min(factors), "fill": max(factors), "actual": 1}[settings.fit]
    width *= factor
    height *= factor
    x, y = clip.x_mm, clip.y_mm
    if settings.align == "center":
        x += (clip.width_mm - width) / 2
        y += (clip.height_mm - height) / 2
    return Rect(x, y, width, height), clip


def rasterize(image, placement, scale_x, scale_y, band=None):
    """Return the clipped image and its pixel origin on the physical sheet."""
    rect, clip = placement
    x = max(rect.x_mm, clip.x_mm)
    y = max(rect.y_mm, clip.y_mm)
    right = min(rect.x_mm + rect.width_mm, clip.x_mm + clip.width_mm)
    bottom = min(rect.y_mm + rect.height_mm, clip.y_mm + clip.height_mm)
    if band is not None:
        y = max(y, band[0] / scale_y)
        bottom = min(bottom, band[1] / scale_y)
    left_px, top_px = round(x * scale_x), round(y * scale_y)
    width_px = round(right * scale_x) - left_px
    height_px = round(bottom * scale_y) - top_px
    if width_px <= 0 or height_px <= 0:
        return None
    box = (
        max(0, (x - rect.x_mm) / rect.width_mm * image.width),
        max(0, (y - rect.y_mm) / rect.height_mm * image.height),
        min(image.width, (right - rect.x_mm) / rect.width_mm * image.width),
        min(image.height, (bottom - rect.y_mm) / rect.height_mm * image.height),
    )
    raster = image.resize((width_px, height_px), Image.Resampling.LANCZOS, box)
    return raster, left_px, top_px


def _placement(document, page, sheet, settings):
    size = document.sizes[page - 1]
    if getattr(document, "full_sheet", False):
        return Rect(0, 0, *size), sheet.printable
    return place(size, sheet, settings)


def _reverse_rect(rect, sheet):
    return Rect(sheet.width_mm - rect.x_mm - rect.width_mm,
                sheet.height_mm - rect.y_mm - rect.height_mm, rect.width_mm, rect.height_mm)


def render_content(document, page, sheet, settings, dpi_x, dpi_y):
    if getattr(settings, "reverse_orientation", False):
        view = Sheet(sheet.width_mm, sheet.height_mm, _reverse_rect(sheet.printable, sheet))
        result = render_content(document, page, view, settings.model_copy(update={"reverse_orientation": False}),
                                dpi_x, dpi_y)
        if result:
            raster, x, y = result
            with raster:
                return (raster.transpose(Image.Transpose.ROTATE_180),
                        round(sheet.width_mm*dpi_x/25.4)-x-raster.width,
                        round(sheet.height_mm*dpi_y/25.4)-y-raster.height)
        return None
    if hasattr(document, "render_device_page"):
        document.validate_printable(sheet)
        with document.render_device_page(page, dpi_x, dpi_y) as image:
            area = sheet.printable
            left = max(0, round(area.x_mm * dpi_x / 25.4))
            top = max(0, round(area.y_mm * dpi_y / 25.4))
            right = min(image.width, round((area.x_mm + area.width_mm) * dpi_x / 25.4))
            bottom = min(image.height, round((area.y_mm + area.height_mm) * dpi_y / 25.4))
            if right <= left or bottom <= top:
                return None
            result = image.crop((left, top, right, bottom))
            if settings.color == "mono":
                converted = result.convert("L")
                result.close()
                result = converted
            return result, left, top
    placement = _placement(document, page, sheet, settings)
    longest = max(sheet.width_mm, sheet.height_mm)
    with document.render_page(page, min(600, max(dpi_x, dpi_y)),
                              max(1, round(longest * min(600, max(dpi_x, dpi_y)) / 25.4))) as image:
        if settings.color == "mono":
            with ImageOps.grayscale(image) as gray:
                return rasterize(gray, placement, dpi_x / 25.4, dpi_y / 25.4)
        return rasterize(image, placement, dpi_x / 25.4, dpi_y / 25.4)


def render_sheet(document, page, sheet, settings, dpi, dpi_y=None):
    if dpi_y is None:
        dpi_y = dpi
    image = Image.new("L" if settings.color == "mono" else "RGB",
                      (round(sheet.width_mm * dpi / 25.4),
                       round(sheet.height_mm * dpi_y / 25.4)), "white")
    content = render_content(document, page, sheet, settings, dpi, dpi_y)
    if content:
        raster, x, y = content
        with raster:
            image.paste(raster, (x, y))
    return image


def rotated_printable_sheet(sheet):
    """Virtual page geometry before rotating it 90° onto the physical sheet."""
    area = sheet.printable
    return Sheet(sheet.height_mm, sheet.width_mm,
                 Rect(sheet.height_mm - area.y_mm - area.height_mm, area.x_mm,
                      area.height_mm, area.width_mm))


def rotated_origin(x, y, width, physical_height):
    return y, physical_height - x - width



def render_bands(document, page, sheet, settings, dpi_x, dpi_y, *, reverse=False, rotate=False):
    """Render a full physical sheet in bounded strips, including blank margins."""
    width = round(sheet.width_mm * dpi_x / 25.4)
    height = round(sheet.height_mm * dpi_y / 25.4)
    if min(width, height) < 1:
        raise ValueError("输出纸张尺寸过小")
    band_height = max(1, min(256, 2_000_000 // width))
    bands = range(0, height, band_height)
    if reverse:
        bands = reversed(bands)
    mode = "L" if settings.color == "mono" else "RGB"
    if hasattr(document, "render_device_page"):
        view = rotated_printable_sheet(sheet) if rotate else sheet
        x_dpi, y_dpi = (dpi_y, dpi_x) if rotate else (dpi_x, dpi_y)
        content = render_content(document, page, view, settings, x_dpi, y_dpi)
        if content:
            image, x, y = content
            if rotate:
                x, y = y, height - x - image.width
                rotated_image = image.transpose(Image.Transpose.ROTATE_90)
                image.close()
                image = rotated_image
        try:
            for top in bands:
                bottom = min(top + band_height, height)
                with Image.new(mode, (width, bottom - top), "white") as band:
                    if content:
                        clip_top, clip_bottom = max(top, y), min(bottom, y + image.height)
                        if clip_bottom > clip_top:
                            with image.crop((0, clip_top - y, image.width, clip_bottom - y)) as strip:
                                band.paste(strip, (x, clip_top - top))
                    yield band
        finally:
            if content:
                image.close()
        return
    view = rotated_printable_sheet(sheet) if rotate else sheet
    flip = getattr(settings, "reverse_orientation", False)
    if flip:
        view = Sheet(view.width_mm, view.height_mm, _reverse_rect(view.printable, view))
    placement = _placement(document, page, view, settings)
    if flip:
        placement = tuple(_reverse_rect(rect, view) for rect in placement)
    if rotate:
        placement = tuple(Rect(rect.y_mm, sheet.height_mm - rect.x_mm - rect.width_mm,
                               rect.height_mm, rect.width_mm) for rect in placement)
    angle = (90 * rotate + 180 * flip) % 360
    w, h = document.sizes[page - 1]
    source_dpi = min(600, max(dpi_x, dpi_y))
    longest = round(max(sheet.width_mm, sheet.height_mm) * source_dpi / 25.4)
    source_limit = int(math.sqrt(32_000_000 * max(w, h) / min(w, h)))
    with document.render_page(page, source_dpi, max(1, min(longest, source_limit))) as original:
        with original.convert(mode) as converted, (
            converted.transpose({90: Image.Transpose.ROTATE_90, 180: Image.Transpose.ROTATE_180,
                                 270: Image.Transpose.ROTATE_270}[angle]) if angle else nullcontext(converted)
        ) as image:
            for top in bands:
                bottom = min(top + band_height, height)
                with Image.new(mode, (width, bottom - top), "white") as band:
                    content = rasterize(image, placement, dpi_x / 25.4, dpi_y / 25.4, (top, bottom))
                    if content:
                        raster, x, y = content
                        with raster:
                            band.paste(raster, (x, y - top))
                    yield band
