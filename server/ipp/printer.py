import hashlib
import logging
import re
import socket
import unicodedata
import uuid
from dataclasses import dataclass
from functools import cached_property

from . import codec as c
from ..backends.base import PrinterError
from ..config import prioritize_printers
from ..printer_filter import is_virtual_printer
from ..layout import DeviceSettings, Settings

log = logging.getLogger(__name__)
FORMATS = ("application/pdf", "image/jpeg", "image/urf", "image/pwg-raster")
OPERATIONS = (2, 4, 5, 6, 8, 9, 10, 11, 0x39, 0x3B, 0x3C)
TEMPLATE = (
    "copies", "media", "media-col", "media-source", "media-type", "sides", "print-color-mode",
    "page-ranges", "print-scaling", "orientation-requested", "printer-resolution",
    "print-quality", "multiple-document-handling", "finishings", "job-priority", "job-sheets",
    "print-content-optimize", "print-rendering-intent",
)
SIDES = {"one-sided": "none", "two-sided-long-edge": "long", "two-sided-short-edge": "short"}
ORIENTATION = {3: "portrait", 4: "landscape", 5: "landscape", 6: "portrait", 7: "auto"}
SCALING = {"auto": "fit", "auto-fit": "fit", "fit": "fit", "fill": "fill", "none": "actual"}
HANDLING = {"separate-documents-collated-copies": True, "separate-documents-uncollated-copies": False}
DOCUMENT_TIMEOUT = 240
MARGINS = ("media-left-margin", "media-top-margin", "media-right-margin", "media-bottom-margin")
STANDARD_MEDIA = {
    (21000, 29700): "iso_a4_210x297mm",
    (29700, 42000): "iso_a3_297x420mm",
    (14800, 21000): "iso_a5_148x210mm",
    (10500, 14800): "iso_a6_105x148mm",
    (21590, 27940): "na_letter_8.5x11in",
    (21590, 35560): "na_legal_8.5x14in",
    (27940, 43180): "na_ledger_11x17in",
    (10160, 15240): "na_index-4x6_4x6in",
    (12700, 17780): "na_5x7_5x7in",
    (10000, 15000): "om_100x150mm_100x150mm",
    (11000, 22000): "iso_dl_110x220mm",
}
BIN_NAMES = {1: "main", 2: "alternate", 3: "middle", 4: "manual", 5: "envelope",
             7: "auto", 8: "tractor", 11: "large-capacity", 14: "main-roll"}
MEDIA_TYPES = {1: "stationery", 2: "transparency", 3: "photographic-glossy"}


def keyword(text):
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")


def slug(name):
    return f"{keyword(name)[:48] or 'printer'}-{hashlib.sha256(name.encode()).hexdigest()[:10]}"


def selected_printers(backend, allowlist, preferred):
    catalog = getattr(backend, "ipp_catalog", backend.printers)
    exposed = [p for p in catalog()
               if (p["name"] in allowlist if allowlist is not None else not is_virtual_printer(p))]
    return {slug(p["name"]): p for p in prioritize_printers(exposed, preferred)}


class Unsupported(ValueError):
    def __init__(self, attr):
        super().__init__(f"Unsupported IPP attribute or value: {attr}")
        self.attr = attr


def get(attributes, key, tag=None, default=None):
    if key not in attributes:
        return default
    entries = attributes[key]
    tags = tag if isinstance(tag, tuple) else (tag,)
    if len(entries) != 1 or tag is not None and entries[0].tag not in tags:
        raise Unsupported(key)
    return entries[0].data


def _named(paper):
    x, y = (round(paper[key] * 100) for key in ("width_mm", "height_mm"))
    if paper["id"] < 256:
        point, name = min(STANDARD_MEDIA.items(), key=lambda item: max(abs(x-item[0][0]), abs(y-item[0][1])))
        if max(abs(x-point[0]), abs(y-point[1])) <= 100:
            return name
    return (f"custom_{keyword(paper['name'])[:35] or 'paper'}-{paper['id']}_"
            f"{x / 100:g}x{y / 100:g}mm")


def _size_col(x, y, tag=c.INTEGER):
    return {"x-dimension": c.values(tag, x), "y-dimension": c.values(tag, y)}


@dataclass
class Printer:
    backend: object
    info: dict
    caps: dict

    @property
    def name(self):
        return self.info["name"]

    @property
    def path(self):
        return "/ipp/print/" + slug(self.name)

    @property
    def uuid(self):
        return uuid.uuid5(uuid.NAMESPACE_DNS, f"{socket.gethostname()}:{self.name}")

    @cached_property
    def papers(self):
        papers = {}
        for paper in self.caps["papers"]:
            papers.setdefault(_named(paper), paper)
        return papers

    @cached_property
    def default_media(self):
        default = self.caps["defaults"]["paper_id"]
        return next((key for key, p in self.papers.items() if p["id"] == default), next(iter(self.papers)))

    @cached_property
    def sources(self):
        return {"auto": None} | {
            BIN_NAMES.get(entry["id"], f"tray-{entry['id']}"): entry["id"]
            for entry in self.caps["bins"]
        }

    @cached_property
    def media_types(self):
        return {"auto": None} | {
            MEDIA_TYPES.get(entry["id"], f"vendor-type-{entry['id']}"): entry["id"]
            for entry in self.caps["media_types"]
        }

    @cached_property
    def resolutions(self):
        available = sorted({(x, y, 3) for x, y in self.caps["resolutions"] if 0 < x <= 2400 and 0 < y <= 2400})
        default = self.caps["defaults"]["dpi"] or 300
        return available or [(default, default, 3)]

    @property
    def default_resolution(self):
        dpi = self.caps["defaults"]["dpi"]
        return next((r for r in self.resolutions if r[0] == dpi), self.resolutions[0])

    @property
    def formats(self):
        return FORMATS

    @property
    def urf(self):
        dp = sorted({x for x, y, _ in self.resolutions if x == y and x <= 600})
        if not dp:
            dp = [300]
        return (["V1.4", "W8"] + (["SRGB24"] if self.caps["color"] else [])
                + ["RS" + "-".join(map(str, dp)), "PQ3-4-5", "CP1"]
                + (["DM1"] if self.caps["duplex"] else []))

    @cached_property
    def media_collections(self):
        collections = {}
        batch = getattr(self.backend, "media_sheets", None)
        sheets = batch(self.name, self.papers.values(), self.caps) if batch else None
        for name, paper in self.papers.items():
            w, h = paper["width_mm"], paper["height_mm"]
            try:
                if sheets is not None and paper["id"] in sheets:
                    sheet = sheets[paper["id"]]
                elif sheets is not None:
                    raise ValueError("Driver did not report geometry for this form")
                else:
                    sheet = self.backend.sheet(self.name, Settings(paper_id=paper["id"], orientation="portrait"), False)
                area = sheet.printable
                margins = (area.x_mm, area.y_mm, sheet.width_mm-area.x_mm-area.width_mm,
                           sheet.height_mm-area.y_mm-area.height_mm)
            except (PrinterError, ValueError, LookupError):
                log.warning("Cannot obtain printable area for %s / %s", self.name, paper["name"])
                margins = (min(5, w / 4), min(5, h / 4), min(5, w / 4), min(5, h / 4))
            collections[name] = {
                "media-key": c.values(c.KEYWORD, name),
                "media-size-name": c.values(c.KEYWORD, name),
                "media-size": c.values(c.COLLECTION, _size_col(round(w*100), round(h*100))),
            } | {key: c.values(c.INTEGER, max(0, round(mm*100))) for key, mm in zip(MARGINS, margins)}
        return collections

    @cached_property
    def static_attributes(self):
        media_col = self.media_collections
        default = media_col[self.default_media]
        sizes = [entry["media-size"][0].data for entry in media_col.values()]
        if bounds := self.caps.get("custom_size_range_mm"):
            x, y = (tuple(round(mm * 100) for mm in pair) for pair in zip(*bounds))
            sizes.append(_size_col(x, y, c.RANGE))
        sides = tuple(SIDES) if self.caps["duplex"] else ("one-sided",)
        colors = ("monochrome", "color", "auto") if self.caps["color"] else ("monochrome",)
        default_color = "color" if self.caps["defaults"]["color"] == "color" else "monochrome"
        default_sides = next((s for s in sides if SIDES[s] == self.caps["defaults"]["duplex"]), sides[0])
        return {
            "uri-authentication-supported": c.values(c.KEYWORD, "none"),
            "uri-security-supported": c.values(c.KEYWORD, "none"),
            "printer-name": c.values(c.NAME, self.name[:127]),
            "printer-info": c.values(c.TEXT, (self.info["comment"] or self.name)[:255]),
            "printer-location": c.values(c.TEXT, self.info["location"][:127]),
            "printer-make-and-model": c.values(c.TEXT, self.name[:127]),
            "printer-uuid": c.values(c.URI, f"urn:uuid:{self.uuid}"),
            "printer-state-change-time": c.values(c.INTEGER, 1),
            "printer-config-change-time": c.values(c.INTEGER, 1),
            "printer-get-attributes-supported": c.values(c.KEYWORD, "document-format"),
            "pdl-override-supported": c.values(c.KEYWORD, "attempted"),
            "which-jobs-supported": c.values(c.KEYWORD, "completed", "not-completed", "all"),
            "job-ids-supported": c.values(c.BOOLEAN, True),
            "preferred-attributes-supported": c.values(c.BOOLEAN, False),
            "printer-device-id": c.values(c.TEXT, "MFG:winprint-web;MDL:" +
                                           self.name.replace(";", " ").replace(":", " ")[:100] + ";"),
            "print-content-optimize-default": c.values(c.KEYWORD, "auto"),
            "print-content-optimize-supported": c.values(c.KEYWORD, "auto"),
            "print-rendering-intent-default": c.values(c.KEYWORD, "auto"),
            "print-rendering-intent-supported": c.values(c.KEYWORD, "auto"),
            "identify-actions-default": c.values(c.KEYWORD, "display"),
            "identify-actions-supported": c.values(c.KEYWORD, "display"),
            "ipp-versions-supported": c.values(c.KEYWORD, "1.1", "2.0"),
            "ipp-features-supported": c.values(c.KEYWORD, "ipp-everywhere"),
            "operations-supported": c.values(c.ENUM, *OPERATIONS),
            "charset-configured": c.values(c.CHARSET, "utf-8"),
            "charset-supported": c.values(c.CHARSET, "utf-8", "us-ascii"),
            "natural-language-configured": c.values(c.LANGUAGE, "en"),
            "generated-natural-language-supported": c.values(c.LANGUAGE, "en"),
            "document-format-default": c.values(c.MIME, "application/pdf"),
            "document-format-supported": c.values(c.MIME, *FORMATS),
            "document-format-preferred": c.values(c.MIME, "application/pdf"),
            "compression-supported": c.values(c.KEYWORD, "none", "gzip", "deflate"),
            "urf-supported": c.values(c.KEYWORD, *self.urf),
            "pwg-raster-document-resolution-supported": c.values(c.RESOLUTION, *self.resolutions),
            "pwg-raster-document-type-supported": c.values(c.KEYWORD, "black_1", "sgray_8",
                                                          *(["srgb_8"] if self.caps["color"] else [])),
            "pwg-raster-document-sheet-back": c.values(c.KEYWORD, "normal"),
            "media-supported": c.values(c.KEYWORD, *self.papers),
            "media-default": c.values(c.KEYWORD, self.default_media),
            "media-ready": c.values(c.KEYWORD, self.default_media),
            "media-col-database": c.values(c.COLLECTION, *media_col.values()),
            "media-col-ready": c.values(c.COLLECTION, default),
            "media-col-default": c.values(c.COLLECTION, default),
            "media-size-supported": c.values(c.COLLECTION, *sizes),
            "media-col-supported": c.values(c.KEYWORD, "media-size", "media-size-name", "media-source",
                                           "media-type", *MARGINS),
            "media-source-supported": c.values(c.KEYWORD, *self.sources),
            "media-type-supported": c.values(c.KEYWORD, *self.media_types),
            "color-supported": c.values(c.BOOLEAN, self.caps["color"]),
            "print-color-mode-supported": c.values(c.KEYWORD, *colors),
            "print-color-mode-default": c.values(c.KEYWORD, default_color),
            "sides-supported": c.values(c.KEYWORD, *sides),
            "sides-default": c.values(c.KEYWORD, default_sides),
            "copies-supported": c.values(c.RANGE, (1, self.max_copies)),
            "copies-default": c.values(c.INTEGER, 1),
            "orientation-requested-supported": c.values(c.ENUM, *ORIENTATION),
            "orientation-requested-default": c.values(0x13, b""),
            "pages-per-minute": c.values(c.INTEGER, 0),
            **({"pages-per-minute-color": c.values(c.INTEGER, 0)} if self.caps["color"] else {}),
            "output-bin-default": c.values(c.KEYWORD, "face-down"),
            "output-bin-supported": c.values(c.KEYWORD, "face-down"),
            "printer-resolution-supported": c.values(c.RESOLUTION, *self.resolutions),
            "printer-resolution-default": c.values(c.RESOLUTION, self.default_resolution),
            "print-quality-supported": c.values(c.ENUM, 3, 4, 5),
            "print-quality-default": c.values(c.ENUM, 4),
            "print-scaling-supported": c.values(c.KEYWORD, *SCALING),
            "print-scaling-default": c.values(c.KEYWORD, "auto"),
            "page-ranges-supported": c.values(c.BOOLEAN, True),
            "multiple-document-jobs-supported": c.values(c.BOOLEAN, False),
            "multiple-operation-time-out": c.values(c.INTEGER, DOCUMENT_TIMEOUT),
            "multiple-operation-time-out-action": c.values(c.KEYWORD, "abort-job"),
            "multiple-document-handling-supported": c.values(c.KEYWORD, *HANDLING),
            "multiple-document-handling-default": c.values(c.KEYWORD, next(iter(HANDLING))),
            "job-creation-attributes-supported": c.values(c.KEYWORD, "job-name", "document-format",
                                                          "ipp-attribute-fidelity", *TEMPLATE),
            "job-priority-default": c.values(c.INTEGER, 50),
            "job-priority-supported": c.values(c.INTEGER, 1),
            "job-sheets-supported": c.values(c.KEYWORD, "none"),
            "job-sheets-default": c.values(c.KEYWORD, "none"),
            "finishings-supported": c.values(c.ENUM, 3),
            "finishings-default": c.values(c.ENUM, 3),
        } | {key+"-supported": c.values(c.INTEGER, *sorted({entry[key][0].data for entry in media_col.values()}))
             for key in MARGINS}

    def attributes(self, uri, admin_url):
        state = self.info["status"]
        return self.static_attributes | {
            "printer-uri-supported": c.values(c.URI, uri),
            "printer-more-info": c.values(c.URI, admin_url),
            "printer-state": c.values(c.ENUM, {"busy": 4, "paused": 5, "offline": 5, "error": 5}.get(state, 3)),
            "printer-state-reasons": c.values(c.KEYWORD, {"paused": "paused", "offline": "offline",
                                                         "error": "other"}.get(state, "none")),
            "printer-is-accepting-jobs": c.values(c.BOOLEAN, True),
            "printer-state-message": c.values(c.TEXT, state),
            "queued-job-count": c.values(c.INTEGER, self.info["jobs"]),
        }

    @property
    def max_copies(self):
        return self.caps["max_copies"]

    def raster_media(self, size):
        for dimensions in (size, size[::-1]):
            width, height = dimensions
            for paper in self.papers.values():
                if max(abs(width-paper["width_mm"]), abs(height-paper["height_mm"])) <= 0.5:
                    return {"paper_id": paper["id"], "custom_size_mm": None}
        return {}

    def _paper(self, attributes, collection):
        media = get(collection, "media-size-name", (c.KEYWORD, c.NAME),
                    get(attributes, "media", (c.KEYWORD, c.NAME)))
        size = get(collection, "media-size", c.COLLECTION)
        if media is not None and media not in self.papers:
            match = re.fullmatch(r"custom_[a-z0-9.-]+_([0-9]{1,5}(?:\.[0-9]{1,2})?)x([0-9]{1,5}(?:\.[0-9]{1,2})?)mm", media)
            if match is None:
                raise Unsupported("media")
            if size is None:
                size = _size_col(*(round(float(mm)*100) for mm in match.groups()))
            media = None
        if size is None:
            return self.papers[media or self.default_media]["id"], None
        dimensions = [get(size, key, c.INTEGER) for key in ("x-dimension", "y-dimension")]
        if None in dimensions or min(dimensions) <= 0:
            raise Unsupported("media-col")
        w, h = (mm / 100 for mm in dimensions)
        candidates = [self.papers[media]] if media is not None else self.papers.values()
        def distance(paper):
            return max(abs(w-paper["width_mm"]), abs(h-paper["height_mm"]))
        closest = min(candidates, key=distance, default=None)
        if closest and distance(closest) <= 1.0:
            return closest["id"], None
        bounds = self.caps.get("custom_size_range_mm")
        if media is None and bounds and all(lo <= mm <= hi for mm, (lo, hi) in zip((w, h), zip(*bounds))):
            return self.papers[self.default_media]["id"], (w, h)
        raise Unsupported("media-col")

    def settings(self, attributes):
        collection = get(attributes, "media-col", c.COLLECTION, {})
        paper, custom = self._paper(attributes, collection)
        settings = {"paper_id": paper, "custom_size_mm": custom}
        for key, tag, mapping, field, default in (
            ("media-source", (c.KEYWORD, c.NAME), self.sources, "bin_id", None),
            ("media-type", (c.KEYWORD, c.NAME), self.media_types, "media_type_id", None),
            ("sides", c.KEYWORD, SIDES, "duplex", self.caps["defaults"]["duplex"]),
            ("print-color-mode", c.KEYWORD, {"auto": self.caps["defaults"]["color"], "color": "color",
                                             "monochrome": "mono", "auto-monochrome": "mono", "process-monochrome": "mono",
                                             "bi-level": "mono", "process-bi-level": "mono"}, "color", self.caps["defaults"]["color"]),
            ("print-scaling", c.KEYWORD, SCALING, "fit", "fit"),
            ("orientation-requested", c.ENUM, ORIENTATION, "orientation", "auto"),
            ("multiple-document-handling", c.KEYWORD, HANDLING, "collate", True),
        ):
            selection = get(collection, key, tag, get(attributes, key, tag))
            if selection is not None and selection not in mapping:
                raise Unsupported(key)
            settings[field] = mapping[selection] if selection is not None else default
        if settings["duplex"] != "none" and not self.caps["duplex"]:
            raise Unsupported("sides")
        if not self.caps["color"] and settings["color"] == "color":
            raise Unsupported("print-color-mode")
        copies = get(attributes, "copies", c.INTEGER, 1)
        if not 1 <= copies <= self.max_copies:
            raise Unsupported("copies")
        settings["copies"] = copies
        ranges = []
        for item in attributes.get("page-ranges", []):
            if item.tag != c.RANGE or not 1 <= item.data[0] <= item.data[1]:
                raise Unsupported("page-ranges")
            ranges.append(f"{item.data[0]}-{item.data[1]}")
        settings["page_ranges"] = ",".join(ranges)
        resolution = get(attributes, "printer-resolution", c.RESOLUTION)
        quality = get(attributes, "print-quality", c.ENUM, 4)
        if quality not in (3, 4, 5):
            raise Unsupported("print-quality")
        if resolution is None and quality != 4:
            resolution = self.resolutions[0 if quality == 3 else -1]
        if resolution is not None:
            if resolution[2] == 4:
                resolution = (round(resolution[0] * 2.54), round(resolution[1] * 2.54), 3)
            if resolution not in self.resolutions:
                raise Unsupported("printer-resolution")
            settings["dpi"], settings["dpi_y"], _ = resolution
        settings["reverse_orientation"] = get(attributes, "orientation-requested", c.ENUM) in (5, 6)
        for key, tag, allowed in (
            ("finishings", c.ENUM, 3), ("job-priority", c.INTEGER, 50),
            ("job-sheets", (c.KEYWORD, c.NAME), "none"), ("print-content-optimize", c.KEYWORD, "auto"),
            ("print-rendering-intent", c.KEYWORD, "auto"),
        ):
            if any(v.tag not in (tag if isinstance(tag, tuple) else (tag,)) or v.data != allowed
                   for v in attributes.get(key, ())):
                raise Unsupported(key)
        return DeviceSettings(**settings)
