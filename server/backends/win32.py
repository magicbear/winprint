import sys

if sys.platform != "win32":
    raise ImportError("Windows 打印后端仅支持 Windows")

import logging
from contextlib import contextmanager, nullcontext, suppress
from itertools import groupby

import pywintypes
import win32con as con
import win32gui
import win32print as spool
from PIL import Image, ImageWin

from .base import PrinterBackend, PrinterError, PrinterNotFound, software_runs
from .printticket import (
    Win32PrintTicketClient,
    bytes_to_pydevmode,
    diff_print_ticket,
    merge_orientation_adjustments,
    normalize_advanced_input,
    parse_print_capabilities,
    pydevmode_to_bytes,
    reconcile_final_adjustments,
)
from .win32_values import (driver_devmode, geometry_matches, merge_devmode_with_output, merged_fields, paper_mode_candidates,
                           paper_sizes, printer_status, resolutions, supported_default)
from ..printer_filter import printer_model
from ..layout import (Rect, Settings, Sheet, landscape_for, paper_size, place, render_bands, render_content, rotated_origin,
                      rotated_printable_sheet)

log = logging.getLogger(__name__)

ORIENTATION = {False: con.DMORIENT_PORTRAIT, True: con.DMORIENT_LANDSCAPE}
DUPLEX = {"none": con.DMDUP_SIMPLEX, "long": con.DMDUP_VERTICAL, "short": con.DMDUP_HORIZONTAL}
JOB_ERRORS = (
    spool.JOB_STATUS_ERROR | spool.JOB_STATUS_OFFLINE | spool.JOB_STATUS_PAPEROUT
    | spool.JOB_STATUS_BLOCKED_DEVQ | spool.JOB_STATUS_USER_INTERVENTION
)


@contextmanager
def printer_handle(name):
    try:
        handle = spool.OpenPrinter(name)
    except pywintypes.error as exc:
        if exc.winerror in (1801, 3012):
            raise PrinterNotFound("打印机不存在") from exc
        raise PrinterError("无法打开 Windows 打印机") from exc
    try:
        yield handle
    except pywintypes.error as exc:
        log.exception("Windows 打印操作失败")
        raise PrinterError("Windows 打印操作失败，请检查驱动和打印队列") from exc
    finally:
        spool.ClosePrinter(handle)


def _capabilities(name, info, include_custom=False, max_copies=10):
    port = (info["pPortName"] or "").split(",")[0].strip()
    dm = info["pDevMode"]

    def capability(flag):
        try:
            return spool.DeviceCapabilities(name, port, flag)
        except pywintypes.error:
            return -1

    def sequence(flag):
        result = capability(flag)
        return result if isinstance(result, (tuple, list)) else ()

    def label(value):
        return value.split("\0", 1)[0].strip()

    def default(field, flag):
        return getattr(dm, field) if dm is not None and dm.Fields & flag else None

    papers = paper_sizes(sequence(con.DC_PAPERS), sequence(con.DC_PAPERNAMES),
                         sequence(con.DC_PAPERSIZE))
    bins = [dict(id=i, name=label(n)) for i, n in
            zip(sequence(con.DC_BINS), sequence(con.DC_BINNAMES))]
    media = [dict(id=i, name=label(n)) for i, n in
             zip(sequence(con.DC_MEDIATYPES), sequence(con.DC_MEDIATYPENAMES))]
    dpis = resolutions(sequence(con.DC_ENUMRESOLUTIONS))
    dpi = default("PrintQuality", con.DM_PRINTQUALITY)
    color = capability(con.DC_COLORDEVICE) == 1
    duplex_default = default("Duplex", con.DM_DUPLEX)
    duplex = capability(con.DC_DUPLEX) == 1
    driver_copies = capability(con.DC_COPIES)
    driver_copies = driver_copies if isinstance(driver_copies, int) and driver_copies > 0 else 999
    caps = dict(
        papers=papers, bins=bins, duplex=duplex,
        color=color, resolutions=dpis, max_copies=min(driver_copies, max_copies),
        media_types=media,
        defaults=dict(
            paper_id=supported_default(default("PaperSize", con.DM_PAPERSIZE), papers,
                                       papers[0]["id"] if papers else None),
            bin_id=supported_default(default("DefaultSource", con.DM_DEFAULTSOURCE), bins),
            orientation="landscape" if default("Orientation", con.DM_ORIENTATION) == ORIENTATION[True] else "portrait",
            duplex=next((key for key, value in DUPLEX.items() if value == duplex_default), "none")
                   if duplex else "none",
            color="color" if color and default("Color", con.DM_COLOR) != con.DMCOLOR_MONOCHROME else "mono",
            dpi=dpi if dpi and dpi > 0 and (not dpis or any(x == dpi for x, _ in dpis)) else None,
            media_type_id=supported_default(default("MediaType", con.DM_MEDIATYPE), media),
        ),
    )

    if include_custom:
        low, high = capability(con.DC_MINEXTENT), capability(con.DC_MAXEXTENT)
        if isinstance(low, dict) and isinstance(high, dict):
            bounds = tuple(tuple(extent[k] / 10 for k in ("Width", "Length"))
                           for extent in (low, high))
            if all(0 < bottom <= top <= 3276.7 for bottom, top in zip(*bounds)):
                caps["custom_size_range_mm"] = bounds
                # The LW driver reports min/max tape width as a range, but the
                # actual width is selected only by a registered tape form.
                if any("lw-1000p" in value.casefold() for value in (name, info["pDriverName"] or "")):
                    widths = sorted({paper["width_mm"] for paper in papers
                                     if bounds[0][0] <= paper["width_mm"] <= bounds[1][0]})
                    if widths:
                        caps["custom_size_widths_mm"] = widths
    return caps


def _mode(handle, name, settings, landscape, copies, capabilities,
          *, pt_client=None, parsed_advanced=None, adjustments_out=None, paper_mode=None):
    # GetPrinter returns a fresh PyDEVMODE containing the driver's private bytes.
    dm = spool.GetPrinter(handle, 2)["pDevMode"]
    size = spool.DocumentProperties(0, handle, name, None, None, 0)
    dm = driver_devmode(dm, size, pywintypes.DEVMODEType,
                        lambda out: spool.DocumentProperties(0, handle, name, out, None, con.DM_OUT_BUFFER))
    # DEVMODE layering order (§6.3): preset base (or default) -> PrintTicket advanced -> basic fields.
    from ..driver_ui.presets import merge_base_mode
    preset = None
    preset_blob = settings._driver_preset
    if preset_blob is not None:
        from ..driver_ui.win32 import from_bytes
        preset = from_bytes(preset_blob)
        if preset.Size + preset.DriverExtra < size:
            raise PrinterError("预设 DEVMODE 已与打印驱动不匹配")

    adv_flat = normalize_advanced_input(getattr(settings, "advanced", None))
    pt_adjustments = []

    def apply_advanced(base_mode):
        nonlocal pt_adjustments
        if not adv_flat or pt_client is None or parsed_advanced is None:
            return base_mode
        base_bytes = pydevmode_to_bytes(base_mode)
        merged_bytes, pt_adjustments = pt_client.apply_advanced_to_devmode(
            name, base_bytes, parsed_advanced, adv_flat
        )
        return bytes_to_pydevmode(merged_bytes, pywintypes.DEVMODEType)

    dm = merge_base_mode(dm, preset, apply_advanced)
    selected = [("Orientation", con.DM_ORIENTATION, ORIENTATION[landscape])]
    dm.Fields &= ~(con.DM_PAPERSIZE | con.DM_PAPERLENGTH | con.DM_PAPERWIDTH | con.DM_FORMNAME)
    if paper_mode is None:
        paper_mode = paper_mode_candidates(settings.paper_id, getattr(settings, "custom_size_mm", None),
                                           capabilities)[0]
    paper_id, explicit_size = paper_mode
    if explicit_size:
        width, length = (round(mm * 10) for mm in explicit_size)
        if not all(0 < value <= 32767 for value in (width, length)):
            raise ValueError("自定义纸张超出 DEVMODE 范围")
        dm.PaperSize = 0
        selected.extend([("PaperWidth", con.DM_PAPERWIDTH, width),
                         ("PaperLength", con.DM_PAPERLENGTH, length)])
    if paper_id is not None:
        signed_id = paper_id if paper_id <= 32767 else paper_id - 65536
        selected.append(("PaperSize", con.DM_PAPERSIZE, signed_id))
    for item in (
        ("DefaultSource", con.DM_DEFAULTSOURCE, settings.bin_id),
        ("MediaType", con.DM_MEDIATYPE, settings.media_type_id),
        ("Duplex", con.DM_DUPLEX, DUPLEX[settings.duplex] if capabilities["duplex"] else None),
        ("Color", con.DM_COLOR, (con.DMCOLOR_COLOR if settings.color == "color"
                                else con.DMCOLOR_MONOCHROME) if capabilities["color"] else None),
        ("Copies", con.DM_COPIES, copies if dm.Fields & con.DM_COPIES or copies > 1 else None),
        ("Collate", con.DM_COLLATE, int(settings.collate)
         if copies > 1 and (settings.collate or dm.Fields & con.DM_COLLATE) else None),
    ):
        if item[2] is not None:
            selected.append(item)
    if settings.dpi is not None:
        y = getattr(settings, "dpi_y", None) or next(
            (y for x, y in capabilities["resolutions"] if x == settings.dpi), settings.dpi,
        )
        if max(settings.dpi, y) > 32767:
            raise ValueError("所选分辨率超出 Windows 驱动字段范围")
        selected.extend([("PrintQuality", con.DM_PRINTQUALITY, settings.dpi),
                         ("YResolution", con.DM_YRESOLUTION, y)])
    for field, flag, value in selected:
        setattr(dm, field, value)
        dm.Fields |= flag
    dm = merge_devmode_with_output(
        dm, size, pywintypes.DEVMODEType,
        lambda out, inp: spool.DocumentProperties(0, handle, name, out, inp, con.DM_IN_BUFFER | con.DM_OUT_BUFFER),
    )
    for field, flag, value in merged_fields(dm, selected):
        if field in ("Copies", "Collate") and copies > 1:
            raise DriverCopiesRejected()
        if field == "Copies" and dm.Fields & flag and dm.Copies > 1:
            raise ValueError("打印驱动强制使用多份")
        if field == "Duplex" and (settings.duplex != "none" or
                                 dm.Fields & flag and dm.Duplex != con.DMDUP_SIMPLEX):
            raise ValueError("打印驱动未接受双面设置")
        if field in ("DefaultSource", "MediaType", "Color") and dm.Fields & flag:
            log.warning("Printer %s normalized %s from %s to %s", name, field, value, getattr(dm, field))
        # Paper and orientation correctness are checked against the resulting DC.
        # Some drivers encode DPI, bin and media choices in their private DEVMODE.
    if adv_flat and adjustments_out is not None and pt_client is not None and parsed_advanced is not None:
        try:
            with pt_client.provider(name) as hp:
                final_ticket = pt_client.devmode_to_ticket(hp, pydevmode_to_bytes(dm))
            final_diffs = diff_print_ticket(
                parsed_advanced, adv_flat, final_ticket, reason="与基础设置或驱动约束冲突，已由驱动自动调整"
            )
            final_adjs = reconcile_final_adjustments(pt_adjustments, final_diffs)
        except Exception:
            log.debug("Unable to diff post-basic PrintTicket for %s", name, exc_info=True)
            final_adjs = list(pt_adjustments)
        adjustments_out.extend(final_adjs)
    return dm


class DriverCopiesRejected(Exception):
    pass


@contextmanager
def _dc(name, mode):
    hdc = win32gui.CreateDC("WINSPOOL", name, mode)
    try:
        yield hdc
    finally:
        win32gui.DeleteDC(hdc)


def _geometry(hdc):
    width, height, x, y, printable_w, printable_h, dpi_x, dpi_y = (
        spool.GetDeviceCaps(hdc, cap) for cap in (
            con.PHYSICALWIDTH, con.PHYSICALHEIGHT, con.PHYSICALOFFSETX, con.PHYSICALOFFSETY,
            con.HORZRES, con.VERTRES, con.LOGPIXELSX, con.LOGPIXELSY,
        )
    )
    if min(width, height, printable_w, printable_h, dpi_x, dpi_y) <= 0 or min(x, y) < 0:
        raise PrinterError("打印驱动报告了无效的纸张几何")
    mm_x, mm_y = 25.4 / dpi_x, 25.4 / dpi_y
    sheet = Sheet(width * mm_x, height * mm_y,
                  Rect(x * mm_x, y * mm_y, printable_w * mm_x, printable_h * mm_y))
    return sheet, dpi_x, dpi_y, x, y


def _checked_geometry(hdc, caps, settings, landscape):
    geometry = _geometry(hdc)
    sheet = geometry[0]
    custom = getattr(settings, "custom_size_mm", None)
    paper = next((p for p in caps["papers"] if p["id"] == settings.paper_id), None)
    expected = custom or ((paper["width_mm"], paper["height_mm"]) if paper else None)
    if expected:
        if landscape:
            expected = expected[::-1]
        actual = sheet.width_mm, sheet.height_mm
        custom_dpi = geometry[1:3] if custom or caps.get("custom_size_widths_mm") else None
        if not geometry_matches(actual, expected, dpi=custom_dpi):
            raise ValueError(
                f"驱动报告的纸张尺寸或方向与所选设置不符（请求 {expected[0]:g}×{expected[1]:g} mm，"
                f"实际 {actual[0]:.2f}×{actual[1]:.2f} mm）"
            )
    return geometry


def _draw(hdc, image, x, y, offset_x, offset_y, physical_height, rotated):
    if rotated:
        x, y = rotated_origin(x, y, image.width, physical_height)
    with (image.transpose(Image.Transpose.ROTATE_90) if rotated else nullcontext(image)) as oriented:
        x -= offset_x
        y -= offset_y
        with oriented.convert("RGB") as rgb:
            ImageWin.Dib(rgb).draw(hdc, (x, y, x + rgb.width, y + rgb.height))


def _submit(hdc, geometry, settings, document, pages, title, landscape, direction):
    sheet, dpi_x, dpi_y, offset_x, offset_y = geometry
    rotated_sheet = rotated_printable_sheet(sheet)
    physical_height = round(sheet.height_mm * dpi_y / 25.4)
    large_sheet = round(sheet.width_mm * dpi_x / 25.4) * physical_height > 64_000_000
    pages = list(pages)
    if hasattr(document, "validate_device"):
        for page in pages:
            rotated = direction(page) != landscape
            view, xdpi, ydpi = (rotated_sheet, dpi_y, dpi_x) if rotated else (sheet, dpi_x, dpi_y)
            document.validate_device(page, view, settings, xdpi, ydpi)
    spool_id = spool.StartDoc(hdc, (title, None, None, 0))
    try:
        for page in pages:
            rotated = direction(page) != landscape
            view, x_dpi, y_dpi = (rotated_sheet, dpi_y, dpi_x) if rotated else (sheet, dpi_x, dpi_y)
            spool.StartPage(hdc)
            if large_sheet:
                top = 0
                for band in render_bands(document, page, view, settings, x_dpi, y_dpi):
                    _draw(hdc, band, 0, top, offset_x, offset_y, physical_height, rotated)
                    top += band.height
            elif content := render_content(document, page, view, settings, x_dpi, y_dpi):
                image, x, y = content
                with image:
                    _draw(hdc, image, x, y, offset_x, offset_y, physical_height, rotated)
            spool.EndPage(hdc)
        spool.EndDoc(hdc)
    except Exception:
        with suppress(pywintypes.error):
            spool.AbortDoc(hdc)
        raise
    return spool_id


class Win32Backend(PrinterBackend):
    def __init__(self, max_copies=10):
        from .cache import PrinterCache
        self._cache = PrinterCache()
        self._drivers = {}
        self._listing = None
        self._pt = None
        self.max_copies = max_copies

    def _printticket(self):
        if self._pt is None:
            self._pt = Win32PrintTicketClient()
        return self._pt

    def _parsed_advanced(self, name, handle=None, info=None):
        if handle is None or info is None:
            revision = self.driver_revision(name)
            if revision is None:
                raise PrinterNotFound("打印机不存在")
            def load():
                with printer_handle(name) as h:
                    dm = spool.GetPrinter(h, 2)["pDevMode"]
                    size = spool.DocumentProperties(0, h, name, None, None, 0)
                    dm = driver_devmode(dm, size, pywintypes.DEVMODEType,
                                        lambda out: spool.DocumentProperties(0, h, name, out, None, con.DM_OUT_BUFFER))
                    caps_xml, ticket_xml = self._printticket().get_capabilities_xml(name, pydevmode_to_bytes(dm))
                    return parse_print_capabilities(caps_xml, ticket_xml)
            return self._cache.get(name, ("pt-parsed", revision), load)

        revision = info["pDriverName"], info["pPortName"]
        def load_with_handle():
            dm = info["pDevMode"]
            size = spool.DocumentProperties(0, handle, name, None, None, 0)
            dm = driver_devmode(dm, size, pywintypes.DEVMODEType,
                                lambda out: spool.DocumentProperties(0, handle, name, out, None, con.DM_OUT_BUFFER))
            caps_xml, ticket_xml = self._printticket().get_capabilities_xml(name, pydevmode_to_bytes(dm))
            return parse_print_capabilities(caps_xml, ticket_xml)
        return self._cache.get(name, ("pt-parsed", revision), load_with_handle)

    def advanced_capabilities(self, name):
        return self._parsed_advanced(name).public_dict()

    def resolve_advanced(self, name, settings, *, orientations=None, copies=1):
        if not normalize_advanced_input(getattr(settings, "advanced", None)):
            return []
        with printer_handle(name) as handle:
            info = spool.GetPrinter(handle, 2)
            caps = self._cached_caps(name, info)
            parsed = self._parsed_advanced(name, handle, info)
            target_orientations = (
                list(dict.fromkeys(bool(o) for o in orientations))
                if orientations
                else [settings.orientation == "landscape"]
            )
            port = (info["pPortName"] or "").split(",")[0].strip()
            per_orientation = []
            for landscape in target_orientations:
                adjs = []
                used_native_copies = False
                if copies > 1 and len(target_orientations) == 1:
                    try:
                        driver_copies = spool.DeviceCapabilities(name, port, con.DC_COPIES)
                        driver_collate = not settings.collate or spool.DeviceCapabilities(name, port, con.DC_COLLATE) == 1
                        if copies <= driver_copies and driver_collate:
                            _, _, adjs = self._checked_mode(
                                handle, name, settings, landscape, caps, copies, self._printticket(), parsed)
                            used_native_copies = True
                    except (DriverCopiesRejected, pywintypes.error):
                        adjs = []
                if not used_native_copies:
                    _, _, adjs = self._checked_mode(
                        handle, name, settings, landscape, caps, 1, self._printticket(), parsed)
                per_orientation.append((landscape, adjs))
            return merge_orientation_adjustments(per_orientation)

    def driver_revision(self, name):
        self.printers()
        return self._drivers.get(name)

    def refresh(self, name):
        self._cache.clear(name)
        self._listing = None

    def printers(self):
        from time import monotonic
        now = monotonic()
        if self._listing and self._listing[0] > now:
            return self._listing[1]
        try:
            default = spool.GetDefaultPrinter()
        except pywintypes.error as exc:
            if exc.winerror not in (2, 1801):
                raise PrinterError("无法查询 Windows 默认打印机") from exc
            default = None
        try:
            printers = spool.EnumPrinters(spool.PRINTER_ENUM_LOCAL | spool.PRINTER_ENUM_CONNECTIONS, None, 2)
        except pywintypes.error as exc:
            raise PrinterError("无法枚举 Windows 打印机") from exc
        drivers = {p["pPrinterName"]: (p["pDriverName"], p["pPortName"]) for p in printers}
        previous = self._drivers
        self._drivers = drivers
        for old_name, revision in previous.items():
            if drivers.get(old_name) != revision:
                self._cache.clear(old_name)
        listing = [
            dict(name=p["pPrinterName"], default=p["pPrinterName"] == default,
                 status=printer_status(p["Status"], p["Attributes"]), location=p["pLocation"] or "",
                 comment=p["pComment"] or "", jobs=p["cJobs"],
                 driver=p["pDriverName"] or "", model=printer_model(p["pDriverName"] or ""),
                 port=p["pPortName"] or "")
            for p in printers
        ]
        self._listing = now + 3, listing
        return listing

    def capabilities(self, name):
        return {k: v for k, v in self.ipp_capabilities(name).items() if k != "custom_size_range_mm"}

    def _cached_caps(self, name, info):
        revision = info["pDriverName"], info["pPortName"]
        return self._cache.get(name, revision, lambda: _capabilities(
            name, info, include_custom=True, max_copies=self.max_copies))

    def ipp_capabilities(self, name):
        revision = self.driver_revision(name)
        if revision is None:
            raise PrinterNotFound("打印机不存在")
        def load():
            with printer_handle(name) as handle:
                return _capabilities(name, spool.GetPrinter(handle, 2), include_custom=True,
                                     max_copies=self.max_copies)
        return self._cache.get(name, revision, load)

    def _query_sheet(self, handle, name, settings, landscape, caps, info=None):
        return self._query_geometry(handle, name, settings, landscape, caps, info)[0]

    def _query_geometry(self, handle, name, settings, landscape, caps, info=None, copies=1):
        has_adv = bool(normalize_advanced_input(getattr(settings, "advanced", None)))
        pt_client = self._printticket() if has_adv else None
        parsed_adv = self._parsed_advanced(name, handle, info or spool.GetPrinter(handle, 2)) if has_adv else None
        return self._checked_mode(handle, name, settings, landscape, caps, copies, pt_client, parsed_adv)[1]

    def _checked_mode(self, handle, name, settings, landscape, caps, copies, pt_client, parsed_adv):
        candidates = paper_mode_candidates(settings.paper_id, getattr(settings, "custom_size_mm", None), caps)
        for index, candidate in enumerate(candidates):
            adjustments = []
            try:
                mode = _mode(handle, name, settings, landscape, copies, caps,
                             pt_client=pt_client, parsed_advanced=parsed_adv,
                             adjustments_out=adjustments, paper_mode=candidate)
                with _dc(name, mode) as hdc:
                    return mode, _checked_geometry(hdc, caps, settings, landscape), adjustments
            except (pywintypes.error, PrinterError, ValueError):
                if index == len(candidates) - 1:
                    raise
                log.debug("Printer %s rejected paper mode %s; trying another", name, candidate, exc_info=True)

    def label_device_plan(self, name, settings, landscape):
        with printer_handle(name) as handle:
            info = spool.GetPrinter(handle, 2)
            caps = self._cached_caps(name, info)
            geometry = None
            if settings.copies > 1:
                port = (info["pPortName"] or "").split(",")[0].strip()
                try:
                    driver_copies = spool.DeviceCapabilities(name, port, con.DC_COPIES)
                    driver_collate = not settings.collate or spool.DeviceCapabilities(name, port, con.DC_COLLATE) == 1
                    if settings.copies <= driver_copies and driver_collate:
                        geometry = self._query_geometry(handle, name, settings, landscape, caps, info,
                                                        copies=settings.copies)
                except (DriverCopiesRejected, pywintypes.error):
                    pass
            if geometry is None:
                geometry = self._query_geometry(handle, name, settings, landscape, caps, info)
            sheet, dpi_x, dpi_y, _, _ = geometry
            return sheet, dpi_x, dpi_y, []

    def sheet(self, name, settings, landscape):
        with printer_handle(name) as handle:
            info = spool.GetPrinter(handle, 2)
            caps = self._cached_caps(name, info)
            return self._query_sheet(handle, name, settings, landscape, caps, info=info)

    def media_sheets(self, name, papers, caps):
        result = {}
        with printer_handle(name) as handle:
            for paper in papers:
                try:
                    settings = Settings(paper_id=paper["id"], orientation="portrait")
                    result[paper["id"]] = self._query_sheet(handle, name, settings, False, caps)
                except (pywintypes.error, PrinterError, ValueError):
                    log.debug("Cannot query geometry for printer %s form %s", name, paper["id"])
        return result

    def preview_sheet(self, name, settings, landscape, first_landscape):
        if settings.duplex != "none" and landscape != first_landscape:
            return rotated_printable_sheet(self.sheet(name, settings, first_landscape))
        return self.sheet(name, settings, landscape)

    def print_document(self, name, settings, document, pages, job_id, file_name):
        def direction(page):
            return landscape_for(document.sizes[page - 1], settings, stock)

        with printer_handle(name) as handle:
            info = spool.GetPrinter(handle, 2)
            caps = self._cached_caps(name, info)
            has_adv = bool(normalize_advanced_input(getattr(settings, "advanced", None)))
            pt_client = self._printticket() if has_adv else None
            parsed_adv = self._parsed_advanced(name, handle, info) if has_adv else None
            stock = paper_size(settings, caps)
            port = (info["pPortName"] or "").split(",")[0].strip()
            duplex = settings.duplex != "none"
            copies = settings.copies
            first = direction(pages[0])
            ordered_orientations = [first] if duplex else list(dict.fromkeys(direction(page) for page in pages))
            orientations = set(ordered_orientations)
            modes = {}
            mode_adjustments = {}
            native = copies == 1
            if copies > 1 and len(orientations) == 1:
                try:
                    driver_copies = spool.DeviceCapabilities(name, port, con.DC_COPIES)
                    driver_collate = not settings.collate or spool.DeviceCapabilities(name, port, con.DC_COLLATE) == 1
                    if copies <= driver_copies and driver_collate:
                        modes[first], _, mode_adjustments[first] = self._checked_mode(
                            handle, name, settings, first, caps, copies, pt_client, parsed_adv)
                        native = True
                except (DriverCopiesRejected, pywintypes.error):
                    pass

            sequences = [pages] if native else software_runs(pages, settings)
            for landscape in ordered_orientations:
                if landscape in modes:
                    continue
                modes[landscape], _, mode_adjustments[landscape] = self._checked_mode(
                    handle, name, settings, landscape, caps, 1, pt_client, parsed_adv)
            if has_adv:
                settings._resolved_adjustments = merge_orientation_adjustments(
                    [(landscape, mode_adjustments.get(landscape, [])) for landscape in ordered_orientations]
                )
            else:
                settings._resolved_adjustments = []
            for landscape, mode in modes.items():
                with _dc(name, mode) as hdc:
                    sheet = _checked_geometry(hdc, caps, settings, landscape)[0]
                    if duplex and any(direction(page) != landscape for page in pages):
                        place(document.sizes[pages[0] - 1], rotated_printable_sheet(sheet), settings)
                    place(document.sizes[pages[0] - 1], sheet, settings)

            ids = []
            try:
                for sequence in sequences:
                    groups = [(first, sequence)] if duplex else groupby(sequence, direction)
                    for landscape, group in groups:
                        with _dc(name, modes[landscape]) as hdc:
                            geometry = _checked_geometry(hdc, caps, settings, landscape)
                            ids.append(_submit(hdc, geometry, settings, document, group,
                                               f"{job_id} {file_name}", landscape, direction))
            except Exception:
                for spool_id in ids:
                    with suppress(pywintypes.error):
                        spool.SetJob(handle, spool_id, 0, None, spool.JOB_CONTROL_DELETE)
                raise
            return ids

    def queue(self, name):
        with printer_handle(name) as handle:
            states = {}
            # MAXDWORD asks for the full queue snapshot without a separate cJobs query.
            for item in spool.EnumJobs(handle, 0, 0xffffffff, 1):
                status = item["Status"]
                if status & (spool.JOB_STATUS_DELETING | spool.JOB_STATUS_DELETED):
                    state = "cancelled"
                elif status & JOB_ERRORS:
                    state = "error"
                elif status & (spool.JOB_STATUS_PRINTED | 0x1000):  # JOB_STATUS_COMPLETE
                    state = "done"
                elif status & spool.JOB_STATUS_PRINTING:
                    state = "printing"
                else:
                    state = "spooling"
                states[item["JobId"]] = state
            return states

    def cancel(self, name, spool_ids):
        with printer_handle(name) as handle:
            cancelled = False
            for spool_id in spool_ids:
                try:
                    spool.SetJob(handle, spool_id, 0, None, spool.JOB_CONTROL_DELETE)
                    cancelled = True
                except pywintypes.error as exc:
                    if exc.winerror not in (87, 1168):
                        raise
            return cancelled
