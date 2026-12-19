"""Static, operator-configured IPP relay and Web print backend."""
import http.client
import io
import logging
import re
import ssl
import tempfile
import time
from itertools import chain
from contextlib import closing
from threading import Lock
from urllib.parse import urlsplit

from . import codec as c
from .printer import FORMATS, MARGINS, SIDES, Printer, get
from .pwg import write_page
from ..backends.cache import TTL
from ..backends.base import PrinterBackend, PrinterError
from ..backends.printticket import (
    apply_ipp_advanced,
    ipp_advanced_capabilities,
    normalize_advanced_input,
    resolve_ipp_media_margins,
)
from ..layout import Rect, Sheet, landscape_for, paper_size, render_sheet

PWG = "image/pwg-raster"
PDF = "application/pdf"
SUFFIX = " (IPP)"
log = logging.getLogger(__name__)
RESPONSE_LIMIT = 2 * 1024 * 1024


class UpstreamError(PrinterError):
    def __init__(self, code, groups):
        super().__init__(f"上游 IPP 拒绝请求（0x{code:04x}）")
        self.code = code
        self.groups = groups


def validated_url(uri):
    parsed = urlsplit(uri)
    if (parsed.scheme not in ("ipp", "ipps") or not parsed.hostname or parsed.username is not None
            or not parsed.path.startswith("/") or parsed.query or parsed.fragment
            or parsed.port == 0 or any(ch.isspace() for ch in uri)):
        raise ValueError("上游打印机 URI 必须是无凭据的 ipp:// 或 ipps:// 地址")
    return parsed


def _items(attrs, name, tag):
    return [v.data for v in attrs.get(name, []) if v.tag in (tag if isinstance(tag, tuple) else (tag,))]


def _media_size(name, collection):
    size = get(collection, "media-size", c.COLLECTION, {})
    dim = tuple(next(iter(_items(size, key, c.INTEGER)), None) for key in ("x-dimension", "y-dimension"))
    if all(v is not None and v > 0 for v in dim):
        return tuple(v / 100 for v in dim)
    if match := re.search(r"_([0-9.]+)x([0-9.]+)(mm|in)$", name):
        multiplier = 25.4 if match[3] == "in" else 1
        return float(match[1]) * multiplier, float(match[2]) * multiplier
    return None


def _caps(attrs, max_copies=10):
    media = {}
    for collection in _items(attrs, "media-col-database", c.COLLECTION):
        key = get(collection, "media-size-name", (c.KEYWORD, c.NAME))
        if not key:
            key = next((name for name in _items(attrs, "media-supported", (c.KEYWORD, c.NAME))
                        if _media_size(name, {}) == _media_size("", collection)), None)
        if key:
            media.setdefault(key, collection)
    for key in _items(attrs, "media-supported", (c.KEYWORD, c.NAME)):
        media.setdefault(key, {})

    papers = []
    for key, collection in media.items():
        size = _media_size(key, collection)
        if size and min(size) > 0:
            papers.append(dict(id=len(papers) + 1, name=key, width_mm=size[0], height_mm=size[1]))
    if not papers:
        raise PrinterError("上游 IPP 打印机未报告兼容的纸张尺寸")

    def entries(name):
        return [dict(id=index, name=value)
                for index, value in enumerate(_items(attrs, name, (c.KEYWORD, c.NAME)), 1)]

    bins, types = entries("media-source-supported"), entries("media-type-supported")
    default = get(attrs, "media-default", (c.KEYWORD, c.NAME), papers[0]["name"])
    resolution = get(attrs, "printer-resolution-default", c.RESOLUTION, (300, 300, 3))
    dpis = _items(attrs, "printer-resolution-supported", c.RESOLUTION)
    dpis = [[x, y] for x, y, unit in dpis if unit == 3 and 0 < x <= 2400 and 0 < y <= 2400]
    if not dpis:
        dpis = [[resolution[0], resolution[1]]] if resolution[2] == 3 else [[300, 300]]
    sides = _items(attrs, "sides-supported", c.KEYWORD)
    duplex = any(side in sides for side in tuple(SIDES)[1:])
    color = get(attrs, "color-supported", c.BOOLEAN, False)
    copies = get(attrs, "copies-supported", c.RANGE, (1, 1))
    result = dict(
        papers=papers, bins=bins, duplex=duplex, color=color, resolutions=dpis, media_types=types,
        max_copies=min(max_copies, max(1, copies[1])),
        defaults=dict(
            paper_id=next((p["id"] for p in papers if p["name"] == default), papers[0]["id"]),
            bin_id=None, orientation="portrait",
            duplex=SIDES.get(get(attrs, "sides-default", c.KEYWORD), "none") if duplex else "none",
            color="color" if color and get(attrs, "print-color-mode-default", c.KEYWORD) != "monochrome" else "mono",
            dpi=resolution[0] if any(x == resolution[0] for x, _ in dpis) else dpis[0][0],
            media_type_id=None,
        ),
        media_collections=media,
        media_col_database=list(_items(attrs, "media-col-database", c.COLLECTION)),
    )
    for item in _items(attrs, "media-size-supported", c.COLLECTION):
        width = get(item, "x-dimension", (c.RANGE, c.INTEGER))
        height = get(item, "y-dimension", (c.RANGE, c.INTEGER))
        if isinstance(width, tuple) or isinstance(height, tuple):
            x = width if isinstance(width, tuple) else (width, width)
            y = height if isinstance(height, tuple) else (height, height)
            if all(a and b and 0 < a <= b for a, b in (x, y)):
                result["custom_size_range_mm"] = ((x[0]/100, y[0]/100), (x[1]/100, y[1]/100))
                break
    return result


class Upstream:
    def __init__(self, uri, verify=False, max_copies=10):
        self.uri = uri
        self.target = validated_url(uri)
        self.verify = verify
        self.max_copies = max_copies
        self._transport = "https" if self.target.scheme == "ipps" else "http"
        self._cap_lock = Lock()
        self._cached = None
        self._owners = {}
        self._status = None
        self.error = None
        self._retry_at = 0
        self._media_col_valid_cache = {}

    def _connect(self, transport, timeout):
        host, port = self.target.hostname, self.target.port or 631
        if transport == "http":
            return http.client.HTTPConnection(host, port, timeout=timeout)
        context = ssl.create_default_context()
        if not self.verify:
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
        if transport == "https":
            connection = http.client.HTTPSConnection(host, port, timeout=timeout, context=context)
        else:
            connection = http.client.HTTPConnection(host, port, timeout=timeout)
        try:
            connection.connect()
            if transport == "upgrade":
                connection.request("OPTIONS", "*", headers={
                    "Connection": "Upgrade", "Upgrade": "TLS/1.0, HTTP/1.1",
                })
                with connection.getresponse() as response:
                    protocols = response.getheader("Upgrade", "").lower()
                    if response.status != 101 or "tls/" not in protocols or connection.sock is None:
                        raise PrinterError(f"上游拒绝 TLS Upgrade（HTTP {response.status}）")
                connection.sock = context.wrap_socket(connection.sock, server_hostname=host)
            return connection
        except Exception:
            connection.close()
            raise

    def request(self, code, operation=None, template=None, document=None):
        offset = document.tell() if document is not None else None
        length = 0
        if document is not None:
            length = document.seek(0, io.SEEK_END) - offset
        transport = self._transport
        timeout = 60 if document is not None else 8
        try:
            while True:
                try:
                    connection = self._connect(transport, timeout)
                except ssl.SSLCertVerificationError:
                    raise
                except (OSError, http.client.HTTPException):
                    if transport != "https" or self.target.scheme == "ipps":
                        raise
                    transport = "upgrade"
                    connection = self._connect(transport, timeout)
                with closing(connection):
                    attrs = {"attributes-charset": c.values(c.CHARSET, "utf-8"),
                             "attributes-natural-language": c.values(c.LANGUAGE, "en"),
                             "printer-uri": c.values(c.URI, self.uri if transport != "https" else
                                                     self.target._replace(scheme="ipps").geturl())}
                    attrs.update(operation or {})
                    groups = [(c.OPERATION, attrs)]
                    if template:
                        groups.append((c.JOB, template))
                    header = c.Message((2, 0), code, 1, groups).encode()
                    body = header
                    if document is not None:
                        document.seek(offset)
                        body = chain((header,), iter(lambda: document.read(1024 * 1024), b""))
                    connection.request("POST", self.target.path, body, {
                        "Content-Type": "application/ipp", "Content-Length": str(len(header) + length),
                    })
                    with connection.getresponse() as response:
                        if response.status == 426 and transport == "http":
                            transport = self._transport = "https"
                            continue
                        if response.status != 200 or response.getheader("Content-Type", "").split(";")[0].strip().lower() != "application/ipp":
                            raise PrinterError(f"上游 IPP HTTP 返回 {response.status}")
                        reply = c.decode(io.BytesIO(response.read(RESPONSE_LIMIT)), max_header=RESPONSE_LIMIT)
                    if reply.request_id != 1:
                        raise PrinterError("上游 IPP 请求标识不匹配")
                    self._transport = transport
                    if reply.code >= 0x0400:
                        raise UpstreamError(reply.code, reply.groups)
                    return reply
        except (OSError, http.client.HTTPException, c.DecodeError) as exc:
            raise PrinterError(f"无法访问上游 IPP 打印机（{exc}）") from exc

    def refresh(self):
        with self._cap_lock:
            self._cached = None
            self._status = None
            self._retry_at = 0
            self._media_col_valid_cache.clear()

    def capabilities(self):
        with self._cap_lock:
            now = time.monotonic()
            if self._cached is not None and now - self._cached[0] < TTL:
                return self._cached[1:]
            if self.error and now < self._retry_at:
                raise PrinterError(self.error)
            try:
                reply = self.request(11, {"requested-attributes": c.values(c.KEYWORD, "all", "media-col-database")})
                attrs = next((group for tag, group in reply.groups if tag == c.PRINTER), None)
                if attrs is None:
                    raise PrinterError("上游 IPP 未返回打印机能力")
                caps = _caps(attrs, self.max_copies)
            except (PrinterError, ValueError) as exc:
                self.error = str(exc)
                self._retry_at = time.monotonic() + 10
                raise PrinterError(self.error) from exc
            self.error = None
            self._cached = now, attrs, caps
            return attrs, caps

    def status(self):
        keys = ("printer-state", "printer-state-reasons", "printer-is-accepting-jobs", "queued-job-count")
        with self._cap_lock:
            now = time.monotonic()
            if self._status and now - self._status[0] < 3:
                return self._status[1]
            try:
                reply = self.request(11, {"requested-attributes": c.values(c.KEYWORD, *keys)})
                status = {key: group[key] for tag, group in reply.groups if tag == c.PRINTER
                          for key in keys if key in group}
            except PrinterError:
                status = {"printer-state": c.values(c.ENUM, 5),
                          "printer-state-reasons": c.values(c.KEYWORD, "offline"),
                          "printer-is-accepting-jobs": c.values(c.BOOLEAN, False)}
            self._status = now, status
            return status

    @property
    def formats(self):
        return _items(self.capabilities()[0], "document-format-supported", c.MIME)

    def submit(self, stream, mime, operation, template):
        operation = operation | {"document-format": c.values(c.MIME, mime)}
        reply = self.request(2, operation, template, stream)
        attrs = next((group for tag, group in reply.groups if tag == c.JOB), {})
        spool_id = get(attrs, "job-id", c.INTEGER)
        if not spool_id or spool_id < 0:
            raise PrinterError("上游 IPP 未返回作业 ID")
        self._owners[spool_id] = operation.get("requesting-user-name", c.values(c.NAME, "anonymous"))
        if len(self._owners) > 1024:
            del self._owners[next(iter(self._owners))]
        return [spool_id]

    def _validate_media_col(self, media_col):
        def _freeze(obj):
            if isinstance(obj, dict):
                return tuple(sorted((k, _freeze(v)) for k, v in obj.items()))
            if isinstance(obj, (list, tuple)):
                return tuple(_freeze(v) for v in obj)
            return getattr(obj, "data", obj)

        key = _freeze(media_col)
        with self._cap_lock:
            if key in self._media_col_valid_cache:
                return self._media_col_valid_cache[key]
        try:
            reply = self.request(4, {}, {"media-col": c.values(c.COLLECTION, media_col)})
            unsupported = any(
                tag == c.UNSUPPORTED and ("media-col" in group or any(m in group for m in MARGINS))
                for tag, group in reply.groups
            )
            ok = reply.code < 0x0400 and not unsupported
        except PrinterError:
            ok = False
        with self._cap_lock:
            if len(self._media_col_valid_cache) >= 128:
                self._media_col_valid_cache.clear()
            self._media_col_valid_cache[key] = ok
        return ok

    def _resolve_job(self, settings, attrs, caps, *, passthrough=None, allow_validate=True):
        paper = next((p for p in caps["papers"] if p["id"] == settings.paper_id), None)
        custom_mm = getattr(settings, "custom_size_mm", None)
        stock = paper_size(settings, caps)
        if stock is None:
            raise ValueError("无法确定上游 IPP 纸张尺寸")

        is_custom_size = False
        effective_paper_name = paper["name"] if paper else None
        if custom_mm is not None:
            matches_selected = (
                paper is not None
                and abs(custom_mm[0] - paper["width_mm"]) <= 1.0
                and abs(custom_mm[1] - paper["height_mm"]) <= 1.0
            )
            if not matches_selected:
                matched_other = next(
                    (p for p in caps["papers"]
                     if abs(custom_mm[0] - p["width_mm"]) <= 1.0 and abs(custom_mm[1] - p["height_mm"]) <= 1.0),
                    None,
                )
                if matched_other is not None:
                    effective_paper_name = matched_other["name"]
                else:
                    bounds = caps.get("custom_size_range_mm")
                    if not bounds or not all(
                        lo <= mm <= hi for mm, (lo, hi) in zip(custom_mm, zip(*bounds))
                    ):
                        raise ValueError("上游 IPP 打印机不支持所选自定义纸张尺寸")
                    is_custom_size = True
                    effective_paper_name = None

        fallback_col = caps["media_collections"].get(effective_paper_name, {}) if effective_paper_name else {}
        template = dict(passthrough or {})
        for local in ("page-ranges", "orientation-requested", "print-scaling"):
            template.pop(local, None)
        adjustments = []
        if not ("media" in template or "media-col" in template):
            if is_custom_size:
                template["media-col"] = c.values(c.COLLECTION, {
                    "media-size": c.values(c.COLLECTION, {
                        "x-dimension": c.values(c.INTEGER, round(stock[0] * 100)),
                        "y-dimension": c.values(c.INTEGER, round(stock[1] * 100)),
                    }),
                })
            elif effective_paper_name:
                template["media"] = c.values(c.KEYWORD, effective_paper_name)
        if not passthrough:
            self._web_template(settings, caps, template)
            template, adjustments = apply_ipp_advanced(
                template,
                getattr(settings, "advanced", None),
                attrs,
                paper_name=effective_paper_name,
                paper_size_mm=stock,
                duplex=settings.duplex,
                is_custom_size=is_custom_size,
                fallback_collection=fallback_col,
                validate_media_col=self._validate_media_col if allow_validate else None,
            )

        col = template["media-col"][0].data if "media-col" in template and template["media-col"] else {}
        eff_media_type = (
            template["media-type"][0].data
            if "media-type" in template and template["media-type"]
            else (col["media-type"][0].data if "media-type" in col and col["media-type"] else None)
        )
        eff_media_source = (
            template["media-source"][0].data
            if "media-source" in template and template["media-source"]
            else (col["media-source"][0].data if "media-source" in col and col["media-source"] else None)
        )
        col_margins = [get(col, m, c.INTEGER, None) for m in MARGINS] if col else []
        borderless_active = bool(col_margins) and all(v == 0 for v in col_margins)
        if borderless_active:
            margins = (0.0, 0.0, 0.0, 0.0)
        else:
            margins, _, _ = resolve_ipp_media_margins(
                attrs,
                paper_name=effective_paper_name,
                paper_size_mm=stock,
                media_type=eff_media_type,
                media_source=eff_media_source,
                want_borderless=False,
                duplex=settings.duplex,
                fallback_collection=fallback_col,
                is_custom_size=is_custom_size,
            )
        width, height = stock
        left, top, right, bottom = margins
        if min(width - left - right, height - top - bottom) <= 0:
            raise ValueError("上游 IPP 可打印区域无效")
        sheet_portrait = Sheet(width, height, Rect(left, top, width - left - right, height - top - bottom))
        return template, sheet_portrait, adjustments, stock

    def advanced_capabilities(self):
        attrs, _ = self.capabilities()
        return ipp_advanced_capabilities(attrs)

    def resolve_advanced(self, settings, *, orientations=None, copies=1):
        if not normalize_advanced_input(getattr(settings, "advanced", None)):
            return []
        attrs, caps = self.capabilities()
        _, _, adjustments, _ = self._resolve_job(settings, attrs, caps)
        return adjustments

    def sheet(self, settings, landscape):
        attrs, caps = self.capabilities()
        _, sheet_portrait, _, _ = self._resolve_job(settings, attrs, caps)
        if not landscape:
            return sheet_portrait
        width, height = sheet_portrait.height_mm, sheet_portrait.width_mm
        area = sheet_portrait.printable
        margins = [
            area.x_mm,
            area.y_mm,
            sheet_portrait.width_mm - area.x_mm - area.width_mm,
            sheet_portrait.height_mm - area.y_mm - area.height_mm,
        ]
        margins = margins[3:] + margins[:3]
        left, top, right, bottom = margins
        if min(width - left - right, height - top - bottom) <= 0:
            raise ValueError("上游 IPP 可打印区域无效")
        return Sheet(width, height, Rect(left, top, width - left - right, height - top - bottom))

    def render_submit(self, document, pages, settings, name, passthrough=None):
        attrs, caps = self.capabilities()
        formats = self.formats
        if PWG not in formats and PDF not in formats:
            raise PrinterError("上游 IPP 未提供可从 Web 排版的输出格式")
        if hasattr(document, "render_device_page") and PWG not in formats:
            raise PrinterError("上游 IPP 不支持 PWG Raster，无法保证标签按设备点阵输出")
        dpi_x, dpi_y = self._render_resolution(attrs, settings, caps)
        template, sheet_portrait, adjustments, stock = self._resolve_job(
            settings, attrs, caps, passthrough=passthrough
        )
        if not passthrough:
            settings._resolved_adjustments = adjustments
        if ("print-scaling" in _items(attrs, "job-creation-attributes-supported", c.KEYWORD)
                and "none" in _items(attrs, "print-scaling-supported", c.KEYWORD)):
            template["print-scaling"] = c.values(c.KEYWORD, "none")
        if ("printer-resolution" in _items(attrs, "job-creation-attributes-supported", c.KEYWORD)
                and (dpi_x, dpi_y, 3) in _items(attrs, "printer-resolution-supported", c.RESOLUTION)):
            template["printer-resolution"] = c.values(c.RESOLUTION, (dpi_x, dpi_y, 3))
        sides = next(key for key, value in SIDES.items() if value == settings.duplex)
        if "sides" in template or settings.duplex != "none":
            template["sides"] = c.values(c.KEYWORD, sides)
        quality = get(template, "print-quality", c.ENUM, 4)
        operation = {"job-name": c.values(c.NAME, name.encode()[:127].decode(errors="ignore"))}
        with tempfile.TemporaryFile() as spool:
            if PWG in formats:
                raster_types = _items(attrs, "pwg-raster-document-type-supported", c.KEYWORD)
                rgb = settings.color == "mono" and "sgray_8" not in raster_types and "srgb_8" in raster_types
                spool.write(b"RaS2")
                sheet_back = get(attrs, "pwg-raster-document-sheet-back", c.KEYWORD, "normal")
                for index, page in enumerate(pages):
                    rotated = landscape_for(document.sizes[page - 1], settings, stock)
                    write_page(spool, document, page, sheet_portrait, settings, dpi_x, dpi_y, len(pages),
                               quality=quality, sheet_back=sheet_back, back=index % 2 == 1, rgb=rgb, rotate=rotated)
                mime = PWG
            else:
                # Package already laid-out images in a PDF with physical page sizes.
                self._render_pdf(spool, document, pages, settings, stock, min(dpi_x, dpi_y))
                mime = PDF
            spool.seek(0)
            return self.submit(spool, mime, operation, template)

    @staticmethod
    def _render_resolution(attrs, settings, caps):
        raster_dpis = [(x, y) for x, y, unit in _items(attrs, "pwg-raster-document-resolution-supported", c.RESOLUTION)
                       if unit == 3 and 0 < x <= 600 and 0 < y <= 600]
        choices = raster_dpis or [(x, y) for x, y in caps["resolutions"] if max(x, y) <= 600]
        target = settings.dpi or caps["defaults"]["dpi"]
        target = target or 300
        if "printer-resolution" in _items(attrs, "job-creation-attributes-supported", c.KEYWORD):
            supported = {(x, y) for x, y, unit in _items(attrs, "printer-resolution-supported", c.RESOLUTION)
                         if unit == 3}
            intersection = [dpi for dpi in choices if dpi in supported]
            if intersection:
                choices = intersection
        return min(choices or [(300, 300)], key=lambda dpi: abs(dpi[0] - target))

    def label_device_plan(self, settings, landscape):
        attrs, caps = self.capabilities()
        if PWG not in self.formats:
            raise PrinterError("上游 IPP 不支持 PWG Raster，无法保证标签按设备点阵输出")
        dpi_x, dpi_y = self._render_resolution(attrs, settings, caps)
        supported = _items(attrs, "job-creation-attributes-supported", c.KEYWORD)
        resolution_values = _items(attrs, "printer-resolution-supported", c.RESOLUTION)
        if "printer-resolution" in supported and resolution_values and (dpi_x, dpi_y, 3) not in resolution_values:
            raise PrinterError("上游 IPP 没有与 PWG 点阵匹配的打印分辨率")
        warnings = []
        if ("print-scaling" not in supported or
                "none" not in _items(attrs, "print-scaling-supported", c.KEYWORD)):
            warnings.append("上游 IPP 未确认支持禁止缩放；网关不插值，但设备可能缩放")
        x_dpi, y_dpi = (dpi_y, dpi_x) if landscape else (dpi_x, dpi_y)
        return self.sheet(settings, landscape), x_dpi, y_dpi, warnings

    @staticmethod
    def _check_bitmap(sheet, x, y):
        if round(sheet.width_mm*x/25.4) * round(sheet.height_mm*y/25.4) > 100_000_000:
            raise ValueError("上游光栅页面超过 1 亿像素限制")

    def _render_pdf(self, stream, document, pages, settings, stock, dpi):
        from contextlib import closing
        from ..documents import PDFIUM_LOCK
        import pypdfium2 as pdfium

        with PDFIUM_LOCK:
            target = pdfium.PdfDocument.new()
        try:
            for page in pages:
                sheet = self.sheet(settings, landscape_for(document.sizes[page-1], settings, stock))
                self._check_bitmap(sheet, dpi, dpi)
                buffer = io.BytesIO()
                with render_sheet(document, page, sheet, settings, dpi) as image:
                    image.save(buffer, "PDF", resolution=dpi)
                with PDFIUM_LOCK, closing(pdfium.PdfDocument(buffer.getvalue())) as single:
                    target.import_pages(single)
            with PDFIUM_LOCK:
                target.save(stream)
        finally:
            with PDFIUM_LOCK:
                target.close()

    @staticmethod
    def _web_template(settings, caps, template):
        template["copies"] = c.values(c.INTEGER, settings.copies)
        template["print-color-mode"] = c.values(c.KEYWORD, "monochrome" if settings.color == "mono" else "color")
        if settings.copies > 1:
            handling = "collated" if settings.collate else "uncollated"
            template["multiple-document-handling"] = c.values(c.KEYWORD, f"separate-documents-{handling}-copies")
        for key, field, entries in (("media-source", settings.bin_id, caps["bins"]),
                                    ("media-type", settings.media_type_id, caps["media_types"])):
            if field is not None:
                template[key] = c.values(c.KEYWORD, next(e["name"] for e in entries if e["id"] == field))


class NativePrinter(Printer):
    def __init__(self, backend, info, upstream):
        attrs, caps = upstream.capabilities()
        super().__init__(backend, info, caps)
        self.native_attrs = attrs
        self.upstream = upstream

    @property
    def papers(self):
        return {p["name"]: p for p in self.caps["papers"]}

    @property
    def sources(self):
        return {p["name"]: p["id"] for p in self.caps["bins"]} | {"auto": None}

    @property
    def media_types(self):
        return {p["name"]: p["id"] for p in self.caps["media_types"]} | {"auto": None}

    @property
    def urf(self):
        return _items(self.native_attrs, "urf-supported", c.KEYWORD)

    @property
    def media_collections(self):
        result = {}
        for name, paper in self.papers.items():
            collection = self.caps["media_collections"][name]
            size = {key: c.values(c.INTEGER, round(paper[axis] * 100))
                    for key, axis in (("x-dimension", "width_mm"), ("y-dimension", "height_mm"))}
            fallback = {key: c.values(c.INTEGER, 0) for key in MARGINS} | {
                "media-size": c.values(c.COLLECTION, size), "media-size-name": c.values(c.KEYWORD, name),
                "media-key": c.values(c.KEYWORD, name),
            }
            result[name] = fallback | collection
        return result

    @property
    def formats(self):
        formats = set(self.upstream.formats).intersection(FORMATS)
        if PWG in formats:
            formats.add(PDF)
        return [mime for mime in FORMATS if mime in formats]

    @property
    def max_copies(self):
        return self.caps["max_copies"]

    def attributes(self, uri, admin_url):
        native = {key: value for key, value in self.native_attrs.items()
                  if key.startswith(("media-", "print-", "pwg-raster-", "sides-", "copies-", "orientation-", "printer-resolution-"))
                  or key in {"color-supported", "urf-supported", "job-creation-attributes-supported"}}
        if not self.formats:
            raise PrinterError("上游 IPP 无匹配文档格式")
        return super().attributes(uri, admin_url) | native | self.upstream.status() | {
            "copies-supported": c.values(c.RANGE, (1, self.max_copies)),
            "copies-default": c.values(c.INTEGER, 1),
            "document-format-supported": c.values(c.MIME, *self.formats),
            "document-format-default": c.values(c.MIME, self.formats[0]),
            "document-format-preferred": c.values(c.MIME, self.formats[0]),
        }


class RelayBackend(PrinterBackend):
    def __init__(self, local, upstreams, verify=False, max_copies=10):
        self.local = local
        self.upstreams = {name: Upstream(uri, verify=verify, max_copies=max_copies)
                          for name, uri in upstreams.items()}
        self.aliases = {name + SUFFIX: upstream for name, upstream in self.upstreams.items()}
        self._missing_upstreams = set()

    def _installed_upstreams(self, printers):
        by_name = {printer["name"]: printer for printer in printers}
        missing = self.upstreams.keys() - by_name.keys()
        for name in sorted(missing - self._missing_upstreams):
            log.warning("原生 IPP 配置的本地队列 %s 不存在，跳过此上游映射", name)
        self._missing_upstreams = missing
        return by_name

    def printers(self):
        base = self.local.printers()
        installed = self._installed_upstreams(base)
        aliases = []
        for name, upstream in self.upstreams.items():
            printer = installed.get(name)
            if printer is None:
                continue
            aliases.append(dict(name=name + SUFFIX, default=False, status="error" if upstream.error else "unknown",
                                location="", comment=upstream.error or "原生 IPP", jobs=0,
                                driver=printer.get("driver", ""), model=printer.get("model", ""), native_ipp=True))
        return base + aliases

    def probe_upstreams(self):
        try:
            installed = self._installed_upstreams(self.local.printers())
        except PrinterError:
            log.warning("无法核对原生 IPP 的本地队列，稍后重试", exc_info=True)
            return
        for name, upstream in self.upstreams.items():
            if name not in installed:
                continue
            try:
                upstream.capabilities()
            except PrinterError:
                pass

    def driver_revision(self, name):
        if name in self.aliases:
            base = name.removesuffix(SUFFIX)
            if any(printer["name"] == base for printer in self.local.printers()):
                return "ipp", self.aliases[name].uri
            return None
        revision = getattr(self.local, "driver_revision", None)
        if revision:
            return revision(name)
        printer = next((item for item in self.local.printers() if item["name"] == name), None)
        return (printer.get("driver"), printer.get("port")) if printer is not None else None

    def refresh(self, name):
        upstream = self.aliases.get(name) or self.upstreams.get(name)
        if upstream:
            upstream.refresh()
        refresh = getattr(self.local, "refresh", None)
        if refresh and name not in self.aliases:
            refresh(name)

    def ipp_catalog(self):
        base = self.local.printers()
        self._installed_upstreams(base)
        return base

    def capabilities(self, name):
        if name in self.aliases:
            _, caps = self.aliases[name].capabilities()
            return {key: value for key, value in caps.items()
                    if key not in ("media_collections", "media_col_database", "custom_size_range_mm")}
        return self.local.capabilities(name)

    def ipp_capabilities(self, name):
        if name in self.aliases:
            return self.aliases[name].capabilities()[1]
        return self.local.ipp_capabilities(name)

    def advanced_capabilities(self, name):
        if name in self.aliases:
            return self.aliases[name].advanced_capabilities()
        return self.local.advanced_capabilities(name)

    def resolve_advanced(self, name, settings, *, orientations=None, copies=1):
        if name in self.aliases:
            return self.aliases[name].resolve_advanced(settings, orientations=orientations, copies=copies)
        return self.local.resolve_advanced(name, settings, orientations=orientations, copies=copies)

    def sheet(self, name, settings, landscape):
        if name in self.aliases:
            return self.aliases[name].sheet(settings, landscape)
        return self.local.sheet(name, settings, landscape)

    def label_device_plan(self, name, settings, landscape):
        if name in self.aliases:
            return self.aliases[name].label_device_plan(settings, landscape)
        return self.local.label_device_plan(name, settings, landscape)

    def media_sheets(self, name, papers, caps):
        batch = getattr(self.local, "media_sheets", None)
        return batch(name, papers, caps) if batch else None

    def preview_sheet(self, name, settings, landscape, first_landscape):
        if name in self.aliases:
            return self.aliases[name].sheet(settings, landscape)
        return self.local.preview_sheet(name, settings, landscape, first_landscape)

    def print_document(self, name, settings, document, pages, job_id, file_name):
        if name in self.aliases:
            settings.validate_copies(self.capabilities(name)["max_copies"])
            return self.aliases[name].render_submit(document, pages, settings, file_name)
        return self.local.print_document(name, settings, document, pages, job_id, file_name)

    def queue(self, name):
        if name not in self.aliases:
            return self.local.queue(name)
        upstream = self.aliases[name]
        active = get_jobs(upstream, "not-completed")
        try:
            history = get_jobs(upstream, "completed")
        except UpstreamError as exc:
            if exc.code not in (0x0400, 0x040B, 0x0501):
                raise
            history = {}
        return history | active

    def cancel(self, name, spool_ids):
        if name not in self.aliases:
            return self.local.cancel(name, spool_ids)
        changed = False
        for job_id in spool_ids:
            try:
                upstream = self.aliases[name]
                operation = {"job-id": c.values(c.INTEGER, job_id)}
                if job_id in upstream._owners:
                    operation["requesting-user-name"] = upstream._owners[job_id]
                upstream.request(8, operation)
                changed = True
            except UpstreamError as exc:
                if exc.code not in (0x0404, 0x0406):
                    raise
        return changed


def get_jobs(upstream, which):
    reply = upstream.request(10, {"which-jobs": c.values(c.KEYWORD, which),
                                  "requested-attributes": c.values(c.KEYWORD, "job-id", "job-state")})
    states = {3: "spooling", 4: "spooling", 5: "printing", 6: "error",
              7: "cancelled", 8: "error", 9: "done"}
    return {get(group, "job-id", c.INTEGER): states.get(get(group, "job-state", c.ENUM), "spooling")
            for tag, group in reply.groups if tag == c.JOB and "job-id" in group}
