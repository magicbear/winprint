"""Windows PrintTicket (prntvpt.dll) wrapper, PrintCapabilities XML parser,
and IPP advanced-capabilities mapper.

Pure XML / DEVMODE-struct / IPP functions have no Windows runtime dependency
and are tested on Linux against captured real-driver PrintCapabilities fixtures.
"""

from __future__ import annotations

import ctypes
import io
import logging
import struct
import sys
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from .base import PrinterError

log = logging.getLogger(__name__)

PSF_URI = "http://schemas.microsoft.com/windows/2003/08/printing/printschemaframework"
PSK_URI = "http://schemas.microsoft.com/windows/2003/08/printing/printschemakeywords"
XSI_URI = "http://www.w3.org/2001/XMLSchema-instance"
XSD_URI = "http://www.w3.org/2001/XMLSchema"
BPE_URI = "http://www.adobe.com/schemas/2006/01/bpeschema"

PSF = f"{{{PSF_URI}}}"

# Standard PrintSchema features already controlled by WinPrint's basic settings.
BASIC_OVERLAP_LOCALS = frozenset({
    "PageMediaSize",
    "PageMediaSizeMediaSizeWidth",
    "PageMediaSizeMediaSizeHeight",
    "PageOrientation",
    "JobDuplexAllDocumentsContiguously",
    "JobDuplex",
    "DocumentDuplex",
    "PageOutputColor",
    "JobCopiesAllDocuments",
    "DocumentCollate",
    "JobCollateAllDocuments",
    "PageInputBin",
    "JobInputBin",
    "DocumentInputBin",
    "PageMediaType",
})

# Internal binary/metadata keywords that should never be rendered as UI controls.
INTERNAL_LOCALS = frozenset({
    "PageDevmodeSnapshot",
    "JobTicketProperties",
    "JobCommonValueDefinitions",
    "JobBPECalibrationDue",
    "JobBPELastCalibration",
    "JobAPPrinterUtilityPath",
    "JobAdjustableStockSupport",
    "PageDestinationColorProfileURI",
})

# Known off/on local option pairs for recognizing boolean toggle features.
_OFF_TOKENS = frozenset({"none", "off", "optno", "no", "false", "disabled", "disable"})
_ON_TOKENS = frozenset({"on", "optyes", "yes", "true", "enabled", "enable", "borderless"})
_OFF_DISPLAYS = frozenset({"关", "关闭", "否", "已禁用", "禁用", "off", "no", "none", "disabled"})
_ON_DISPLAYS = frozenset({"开", "开启", "是", "已启用", "启用", "on", "yes", "enabled"})

# DEVMODEW fixed C structure layout (wingdi.h): exactly 220 bytes + dmDriverExtra bytes.
DEVMODEW_FORMAT = "<64sHHHHI13h64sH13I"
DEVMODEW_SIZE = struct.calcsize(DEVMODEW_FORMAT)
assert DEVMODEW_SIZE == 220

DEVMODEW_INT_FIELDS = (
    "SpecVersion", "DriverVersion", "Size", "DriverExtra", "Fields",
    "Orientation", "PaperSize", "PaperLength", "PaperWidth", "Scale",
    "Copies", "DefaultSource", "PrintQuality", "Color", "Duplex",
    "YResolution", "TTOption", "Collate",
)
DEVMODEW_TAIL_FIELDS = (
    "LogPixels", "BitsPerPel", "PelsWidth", "PelsHeight",
    "DisplayFlags", "DisplayFrequency", "ICMMethod", "ICMIntent",
    "MediaType", "DitherType", "Reserved1", "Reserved2",
    "PanningWidth", "PanningHeight",
)


def _encode_wchar32(text: str) -> bytes:
    raw = (text or "")[:31].encode("utf-16-le")
    return raw.ljust(64, b"\x00")[:64]


def _decode_wchar32(raw: bytes) -> str:
    return raw.decode("utf-16-le", errors="ignore").split("\x00", 1)[0]


def pydevmode_to_bytes(dm: Any) -> bytes:
    """Serialize a pywin32 PyDEVMODEW (or duck-typed object) to raw DEVMODEW bytes."""
    driver_data = bytes(getattr(dm, "DriverData", b"") or b"")
    driver_extra = len(driver_data)
    header = struct.pack(
        DEVMODEW_FORMAT,
        _encode_wchar32(getattr(dm, "DeviceName", "")),
        int(getattr(dm, "SpecVersion", 0x0401)) & 0xFFFF,
        int(getattr(dm, "DriverVersion", 0)) & 0xFFFF,
        DEVMODEW_SIZE,
        driver_extra & 0xFFFF,
        int(getattr(dm, "Fields", 0)) & 0xFFFFFFFF,
        int(getattr(dm, "Orientation", 0)),
        int(getattr(dm, "PaperSize", 0)),
        int(getattr(dm, "PaperLength", 0)),
        int(getattr(dm, "PaperWidth", 0)),
        int(getattr(dm, "Scale", 0)),
        int(getattr(dm, "Copies", 0)),
        int(getattr(dm, "DefaultSource", 0)),
        int(getattr(dm, "PrintQuality", 0)),
        int(getattr(dm, "Color", 0)),
        int(getattr(dm, "Duplex", 0)),
        int(getattr(dm, "YResolution", 0)),
        int(getattr(dm, "TTOption", 0)),
        int(getattr(dm, "Collate", 0)),
        _encode_wchar32(getattr(dm, "FormName", "")),
        int(getattr(dm, "LogPixels", 0)) & 0xFFFF,
        int(getattr(dm, "BitsPerPel", 0)) & 0xFFFFFFFF,
        int(getattr(dm, "PelsWidth", 0)) & 0xFFFFFFFF,
        int(getattr(dm, "PelsHeight", 0)) & 0xFFFFFFFF,
        int(getattr(dm, "DisplayFlags", 0)) & 0xFFFFFFFF,
        int(getattr(dm, "DisplayFrequency", 0)) & 0xFFFFFFFF,
        int(getattr(dm, "ICMMethod", 0)) & 0xFFFFFFFF,
        int(getattr(dm, "ICMIntent", 0)) & 0xFFFFFFFF,
        int(getattr(dm, "MediaType", 0)) & 0xFFFFFFFF,
        int(getattr(dm, "DitherType", 0)) & 0xFFFFFFFF,
        int(getattr(dm, "Reserved1", 0)) & 0xFFFFFFFF,
        int(getattr(dm, "Reserved2", 0)) & 0xFFFFFFFF,
        int(getattr(dm, "PanningWidth", 0)) & 0xFFFFFFFF,
        int(getattr(dm, "PanningHeight", 0)) & 0xFFFFFFFF,
    )
    return header + driver_data


def bytes_to_pydevmode(raw: bytes, factory: Any) -> Any:
    """Deserialize raw DEVMODEW bytes into a PyDEVMODEW via pywintypes.DEVMODEType.
    Strictly validates DEVMODEW header size and private payload length."""
    if len(raw) < DEVMODEW_SIZE:
        raise PrinterError("PrintTicket 转换返回的 DEVMODE 长度无效")
    unpacked = struct.unpack_from(DEVMODEW_FORMAT, raw, 0)
    dev_name = _decode_wchar32(unpacked[0])
    spec_version = unpacked[1]
    dm_size = unpacked[3]
    dm_extra = unpacked[4]
    if dm_size != DEVMODEW_SIZE:
        raise PrinterError(f"DEVMODEW 头部尺寸无效（期望 {DEVMODEW_SIZE}，实际 {dm_size}）")
    if spec_version == 0:
        raise PrinterError("DEVMODEW 头部版本无效")
    if dm_size + dm_extra > len(raw):
        raise PrinterError(
            f"DEVMODEW 私有数据长度不完整（声明 {dm_size + dm_extra}，实际 {len(raw)}）"
        )
    dm = factory(dm_extra)
    actual_size = getattr(dm, "Size", DEVMODEW_SIZE)
    if actual_size != DEVMODEW_SIZE:
        raise PrinterError(f"目标 DEVMODEW 结构尺寸不匹配（{actual_size}）")
    dm.DeviceName = dev_name
    for attr, val in zip(DEVMODEW_INT_FIELDS, unpacked[1:19]):
        if attr in ("Size", "DriverExtra"):
            continue
        setattr(dm, attr, val)
    dm.FormName = _decode_wchar32(unpacked[19])
    for attr, val in zip(DEVMODEW_TAIL_FIELDS, unpacked[20:34]):
        setattr(dm, attr, val)
    if dm_extra > 0:
        dm.DriverData = raw[dm_size:dm_size + dm_extra]
    return dm


# ==================== PrintCapabilities & PrintTicket XML ====================

@dataclass(frozen=True)
class ScoredPropSpec:
    name: str
    value_type: str
    value: str


@dataclass(frozen=True)
class OptionSpec:
    name: str
    display_name: str
    constrained: bool = False
    raw_name: str = ""
    expanded: tuple[str, str] | None = None
    scored_properties: tuple[ScoredPropSpec, ...] = ()

    def public(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "display_name": self.display_name,
            "constrained": self.constrained,
        }


@dataclass(frozen=True)
class FeatureSpec:
    name: str
    display_name: str
    kind: str  # "select" | "boolean"
    options: tuple[OptionSpec, ...]
    default: str | None = None
    group: str | None = None
    description: str = ""
    parent: str | None = None
    on_value: str | None = None
    off_value: str | None = None
    expanded: tuple[str, str] = ("", "")

    def public(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "name": self.name,
            "display_name": self.display_name,
            "kind": self.kind,
            "group": self.group,
            "description": self.description,
            "parent": self.parent,
            "default": self.default,
            "options": [opt.public() for opt in self.options],
        }
        if self.kind == "boolean":
            out["on_value"] = self.on_value
            out["off_value"] = self.off_value
        return out


@dataclass(frozen=True)
class ParameterSpec:
    name: str
    display_name: str
    kind: str  # "integer" | "decimal" | "string"
    xml_type: str = "xsd:integer"
    min_value: float | int | None = None
    max_value: float | int | None = None
    step: float | int | None = None
    unit: str | None = None
    default: Any = None
    group: str | None = None
    description: str = ""
    expanded: tuple[str, str] = ("", "")

    def public(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "display_name": self.display_name,
            "kind": self.kind,
            "group": self.group,
            "description": self.description,
            "min": self.min_value,
            "max": self.max_value,
            "step": self.step,
            "unit": self.unit,
            "default": self.default,
        }


@dataclass
class ParsedCapabilities:
    source: str
    features: list[FeatureSpec] = field(default_factory=list)
    parameters: list[ParameterSpec] = field(default_factory=list)
    namespaces: dict[str, str] = field(default_factory=dict)

    def public_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "features": [f.public() for f in self.features],
            "parameters": [p.public() for p in self.parameters],
        }

    def feature_by_name(self, name: str) -> FeatureSpec | None:
        return next((f for f in self.features if f.name == name), None)

    def parameter_by_name(self, name: str) -> ParameterSpec | None:
        return next((p for p in self.parameters if p.name == name), None)


def _extract_namespaces(xml_bytes: bytes) -> dict[str, str]:
    ns: dict[str, str] = {}
    for _, (prefix, uri) in ET.iterparse(io.BytesIO(xml_bytes), events=("start-ns",)):
        if prefix and prefix not in ns:
            ns[prefix] = uri
    return ns


def _to_bytes(xml_data: bytes | str) -> bytes:
    if isinstance(xml_data, bytes):
        return xml_data
    return xml_data.encode("utf-8")


def _split_qname(qname: str, namespaces: dict[str, str]) -> tuple[str, str]:
    if not qname:
        return "", ""
    if ":" in qname:
        prefix, local = qname.split(":", 1)
        return namespaces.get(prefix, prefix), local
    return "", qname


def _local_name(qname: str) -> str:
    return qname.split(":", 1)[1] if ":" in qname else qname


def _child_property(el: ET.Element, target_local: str) -> str | None:
    for ch in el:
        if ch.tag == f"{PSF}Property" and _local_name(ch.attrib.get("name", "")) == target_local:
            val = ch.find(f"{PSF}Value")
            if val is not None and val.text is not None:
                text = val.text.strip()
                if text:
                    return text
    return None


def _scored_properties(opt_el: ET.Element, namespaces: dict[str, str]) -> tuple[ScoredPropSpec, ...]:
    props: list[ScoredPropSpec] = []
    for ch in opt_el:
        if ch.tag != f"{PSF}ScoredProperty":
            continue
        pname = ch.attrib.get("name", "")
        val_el = ch.find(f"{PSF}Value")
        if val_el is not None and val_el.text is not None:
            vtype = val_el.attrib.get(f"{{{XSI_URI}}}type", "xsd:string")
            props.append(ScoredPropSpec(pname, vtype, val_el.text.strip()))
    return tuple(props)


def _scored_signature(props: tuple[ScoredPropSpec, ...], namespaces: dict[str, str]) -> tuple[tuple[tuple[str, str], str], ...]:
    return tuple(sorted((_split_qname(sp.name, namespaces), sp.value) for sp in props))


def _make_option_key(raw_name: str, scored: tuple[ScoredPropSpec, ...], index: int) -> str:
    if raw_name:
        return raw_name
    if scored:
        parts = [f"{sp.name}={sp.value}" for sp in scored]
        return "scored:" + ";".join(parts)
    return f"option:{index}"


def _detect_boolean(options: tuple[OptionSpec, ...], control_type: str | None) -> tuple[str, str] | None:
    if len(options) != 2:
        return None
    a, b = options[0], options[1]

    def classify(opt: OptionSpec) -> str | None:
        loc = _local_name(opt.raw_name).lower()
        disp = opt.display_name.strip().lower()
        if loc in _OFF_TOKENS or disp in _OFF_DISPLAYS:
            return "off"
        if loc in _ON_TOKENS or disp in _ON_DISPLAYS:
            return "on"
        return None

    ca, cb = classify(a), classify(b)
    if ca == "off" and cb == "on":
        return b.name, a.name
    if ca == "on" and cb == "off":
        return a.name, b.name
    if control_type and control_type.lower() == "checkbox":
        return a.name, b.name
    return None


def _is_pure_dpi_resolution_feature(options: tuple[OptionSpec, ...]) -> bool:
    """Keep PageResolution if it has named quality tiers (e.g. Epson 省墨/普通/优质)."""
    if len(options) <= 1:
        return True
    for opt in options:
        disp = opt.display_name.lower()
        if disp and not any(tok in disp for tok in ("dpi", "dots per inch")):
            return False
    return True


def _parse_number(raw: str | None, integer: bool) -> int | float | None:
    if raw is None:
        return None
    try:
        return int(raw) if integer else float(raw)
    except ValueError:
        try:
            fval = float(raw)
            return int(fval) if integer and fval.is_integer() else fval
        except ValueError:
            return None


def _extract_ticket_values_by_path(
    ticket_xml: bytes | str,
) -> tuple[
    dict[tuple[tuple[str, str], ...], tuple[tuple[str, str] | None, tuple[tuple[tuple[str, str], str], ...]]],
    dict[tuple[str, str], tuple[tuple[str, str] | None, tuple[tuple[tuple[str, str], str], ...]]],
    dict[tuple[str, str], str],
]:
    """Return (feature_by_path, feature_by_qname, param_values) keyed by expanded (ns_uri, local_name)."""
    raw = _to_bytes(ticket_xml)
    ns = _extract_namespaces(raw)
    root = ET.fromstring(raw)
    feature_paths: dict[
        tuple[tuple[str, str], ...],
        tuple[tuple[str, str] | None, tuple[tuple[tuple[str, str], str], ...]],
    ] = {}
    feature_vals: dict[
        tuple[str, str],
        tuple[tuple[str, str] | None, tuple[tuple[tuple[str, str], str], ...]],
    ] = {}
    param_vals: dict[tuple[str, str], str] = {}

    def walk(parent: ET.Element, prefix_path: tuple[tuple[str, str], ...] = ()) -> None:
        for ch in parent:
            if ch.tag == f"{PSF}Feature":
                fkey = _split_qname(ch.attrib.get("name", ""), ns)
                path = (*prefix_path, fkey)
                opt_el = ch.find(f"{PSF}Option")
                if opt_el is not None:
                    oname = opt_el.attrib.get("name", "")
                    okey = _split_qname(oname, ns) if oname else None
                    sig = _scored_signature(_scored_properties(opt_el, ns), ns)
                    feature_paths[path] = (okey, sig)
                    feature_vals[fkey] = (okey, sig)
                walk(ch, path)
            elif ch.tag == f"{PSF}ParameterInit":
                pkey = _split_qname(ch.attrib.get("name", ""), ns)
                val_el = ch.find(f"{PSF}Value")
                if val_el is not None and val_el.text is not None:
                    param_vals[pkey] = val_el.text.strip()

    walk(root)
    return feature_paths, feature_vals, param_vals


def _extract_ticket_values(
    ticket_xml: bytes | str,
) -> tuple[
    dict[tuple[str, str], tuple[tuple[str, str] | None, tuple[tuple[tuple[str, str], str], ...]]],
    dict[tuple[str, str], str],
]:
    """Return (feature_selections, param_values) keyed by expanded (ns_uri, local_name)."""
    _, feature_vals, param_vals = _extract_ticket_values_by_path(ticket_xml)
    return feature_vals, param_vals


def _feature_hierarchy_path(parsed: ParsedCapabilities, fspec: FeatureSpec) -> tuple[tuple[str, str], ...]:
    chain: list[tuple[str, str]] = []
    cur: FeatureSpec | None = fspec
    seen: set[str] = set()
    while cur is not None and cur.name not in seen:
        seen.add(cur.name)
        chain.append(cur.expanded)
        cur = parsed.feature_by_name(cur.parent) if cur.parent else None
    chain.reverse()
    return tuple(chain)


def _match_option_from_ticket(
    feature: FeatureSpec,
    ticket_entry: tuple[tuple[str, str] | None, tuple[tuple[tuple[str, str], str], ...]] | None,
    namespaces: dict[str, str],
) -> str | None:
    if ticket_entry is None:
        return None
    okey, sig = ticket_entry
    if okey is not None:
        for opt in feature.options:
            if opt.expanded == okey:
                return opt.name
    if sig:
        for opt in feature.options:
            if opt.scored_properties and _scored_signature(opt.scored_properties, namespaces) == sig:
                return opt.name
    return None


def parse_print_capabilities(
    caps_xml: bytes | str,
    default_ticket_xml: bytes | str | None = None,
) -> ParsedCapabilities:
    """Parse Windows PrintCapabilities XML (+ optional DefaultPrintTicket XML)
    into a UI-friendly capability descriptor."""
    raw = _to_bytes(caps_xml)
    namespaces = _extract_namespaces(raw)
    root = ET.fromstring(raw)

    default_features: dict[Any, Any] = {}
    default_params: dict[tuple[str, str], str] = {}
    if default_ticket_xml:
        try:
            default_features, default_params = _extract_ticket_values(default_ticket_xml)
        except ET.ParseError:
            log.warning("无法解析默认 PrintTicket XML，将回退使用首选项作为默认值")

    features: list[FeatureSpec] = []
    parameters: list[ParameterSpec] = []
    seen_features: set[str] = set()
    seen_params: set[str] = set()

    def walk(parent: ET.Element, parent_feature: str | None = None) -> None:
        for ch in parent:
            if ch.tag == f"{PSF}Feature":
                fname = ch.attrib.get("name", "")
                if not fname or fname in seen_features:
                    continue
                uri, local = _split_qname(fname, namespaces)
                if local in INTERNAL_LOCALS or uri == BPE_URI:
                    continue
                if uri == PSK_URI and local in BASIC_OVERLAP_LOCALS:
                    continue
                if (_child_property(ch, "DisplayUI") or "").lower() == "hide":
                    continue

                raw_options: list[OptionSpec] = []
                for idx, opt_el in enumerate(c for c in ch if c.tag == f"{PSF}Option"):
                    raw_oname = opt_el.attrib.get("name", "")
                    scored = _scored_properties(opt_el, namespaces)
                    odisp = _child_property(opt_el, "DisplayName")
                    if not raw_oname and not scored:
                        continue
                    okey = _make_option_key(raw_oname, scored, idx)
                    label = odisp or _local_name(raw_oname) or (scored[0].value if scored else okey)
                    cons_attr = opt_el.attrib.get("constrained", "")
                    constrained = bool(cons_attr) and _local_name(cons_attr).lower() != "none"
                    raw_options.append(
                        OptionSpec(
                            name=okey,
                            display_name=label,
                            constrained=constrained,
                            raw_name=raw_oname,
                            expanded=_split_qname(raw_oname, namespaces) if raw_oname else None,
                            scored_properties=scored,
                        )
                    )

                options = tuple(raw_options)
                if uri == PSK_URI and local == "PageResolution" and _is_pure_dpi_resolution_feature(options):
                    continue

                if len(options) >= 2:
                    fdisp = _child_property(ch, "DisplayName") or local
                    fgroup = _child_property(ch, "DisplayGroup")
                    fdesc = _child_property(ch, "DisplayDescription") or ""
                    ctrl_type = _child_property(ch, "ControlType")
                    bool_pair = _detect_boolean(options, ctrl_type)
                    spec = FeatureSpec(
                        name=fname,
                        display_name=fdisp,
                        kind="boolean" if bool_pair else "select",
                        options=options,
                        default=None,
                        group=fgroup,
                        description=fdesc,
                        parent=parent_feature,
                        on_value=bool_pair[0] if bool_pair else None,
                        off_value=bool_pair[1] if bool_pair else None,
                        expanded=(uri, local),
                    )
                    default_opt = _match_option_from_ticket(
                        spec, default_features.get((uri, local)), namespaces
                    ) or options[0].name
                    spec = FeatureSpec(
                        name=spec.name,
                        display_name=spec.display_name,
                        kind=spec.kind,
                        options=spec.options,
                        default=default_opt,
                        group=spec.group,
                        description=spec.description,
                        parent=spec.parent,
                        on_value=spec.on_value,
                        off_value=spec.off_value,
                        expanded=spec.expanded,
                    )
                    seen_features.add(fname)
                    features.append(spec)
                    walk(ch, parent_feature=fname)
                else:
                    # Even if a container feature has <= 1 option, still inspect sub-features.
                    walk(ch, parent_feature=parent_feature)

            elif ch.tag == f"{PSF}ParameterDef":
                pname = ch.attrib.get("name", "")
                if not pname or pname in seen_params:
                    continue
                uri, local = _split_qname(pname, namespaces)
                if local in INTERNAL_LOCALS or uri == BPE_URI:
                    continue
                if uri == PSK_URI and local in BASIC_OVERLAP_LOCALS:
                    continue
                unit = _child_property(ch, "UnitType")
                if unit and unit.lower() == "base64":
                    continue
                if (_child_property(ch, "DisplayUI") or "").lower() == "hide":
                    continue

                xml_type = _child_property(ch, "DataType") or "xsd:string"
                is_int = _local_name(xml_type).lower() == "integer"
                is_dec = _local_name(xml_type).lower() in ("decimal", "float", "double")
                raw_min = _child_property(ch, "MinValue")
                raw_max = _child_property(ch, "MaxValue")
                raw_step = _child_property(ch, "Multiple")
                raw_def = default_params.get((uri, local)) or _child_property(ch, "DefaultValue")
                pdisp = _child_property(ch, "DisplayName")

                # Skip internal string parameters that have no display name and no bounds/default.
                if not is_int and not is_dec:
                    has_numeric_bounds = raw_min is not None or raw_max is not None
                    if not pdisp and not has_numeric_bounds:
                        continue
                    if not has_numeric_bounds and raw_def is None:
                        continue

                if is_int:
                    kind = "integer"
                    min_v = _parse_number(raw_min, True)
                    max_v = _parse_number(raw_max, True)
                    step_v = _parse_number(raw_step, True) or 1
                    def_v: Any = _parse_number(raw_def, True)
                elif is_dec or (raw_min is not None and raw_max is not None):
                    kind = "decimal"
                    min_v = _parse_number(raw_min, False)
                    max_v = _parse_number(raw_max, False)
                    step_v = _parse_number(raw_step, False)
                    def_v = _parse_number(raw_def, False)
                    # Seagull drivers sometimes declare offset bounds in microns while default is "0.00".
                    if def_v is None:
                        kind = "string"
                        def_v = raw_def or ""
                else:
                    kind = "string"
                    min_v, max_v, step_v = None, None, None
                    def_v = raw_def or ""

                seen_params.add(pname)
                parameters.append(
                    ParameterSpec(
                        name=pname,
                        display_name=pdisp or local,
                        kind=kind,
                        xml_type=xml_type,
                        min_value=min_v,
                        max_value=max_v,
                        step=step_v,
                        unit=unit,
                        default=def_v,
                        group=_child_property(ch, "DisplayGroup"),
                        description=_child_property(ch, "DisplayDescription") or "",
                        expanded=(uri, local),
                    )
                )

    walk(root)
    return ParsedCapabilities(
        source="printticket",
        features=features,
        parameters=parameters,
        namespaces=namespaces,
    )


def normalize_advanced_input(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Accept either flat {name: value} or structured {features: {...}, parameters: {...}}."""
    if not raw or not isinstance(raw, dict):
        return {}
    if ("features" in raw or "parameters" in raw) and all(
        k in ("features", "parameters") for k in raw
    ):
        merged: dict[str, Any] = {}
        if isinstance(raw.get("features"), dict):
            merged.update(raw["features"])
        if isinstance(raw.get("parameters"), dict):
            merged.update(raw["parameters"])
        return {k: v for k, v in merged.items() if v is not None}
    return {k: v for k, v in raw.items() if v is not None}


def _collect_prefixes(name: str, used: set[str]) -> None:
    if ":" in name:
        used.add(name.split(":", 1)[0])


def _append_option_element(parent: ET.Element, opt: OptionSpec, used_prefixes: set[str]) -> None:
    attrs = {"name": opt.raw_name} if opt.raw_name else {}
    if opt.raw_name:
        _collect_prefixes(opt.raw_name, used_prefixes)
    opt_el = ET.SubElement(parent, "psf:Option", attrs)
    if not opt.raw_name:
        for sp in opt.scored_properties:
            _collect_prefixes(sp.name, used_prefixes)
            sp_el = ET.SubElement(opt_el, "psf:ScoredProperty", {"name": sp.name})
            val_el = ET.SubElement(sp_el, "psf:Value", {"xsi:type": sp.value_type})
            val_el.text = sp.value


def build_delta_ticket(
    parsed: ParsedCapabilities,
    advanced: dict[str, Any] | None,
    *,
    base_ticket_xml: bytes | str | None = None,
) -> bytes:
    """Build a valid psf:PrintTicket XML delta for the requested advanced settings.
    When filling missing ancestor features for a requested child feature, prefers the
    option present in base_ticket_xml at the same QName & hierarchy before falling back
    to the queue capability default."""
    flat = normalize_advanced_input(advanced)
    used_prefixes: set[str] = {"psf", "psk", "xsi", "xsd"}

    base_by_path: dict[
        tuple[tuple[str, str], ...],
        tuple[tuple[str, str] | None, tuple[tuple[tuple[str, str], str], ...]],
    ] = {}
    if base_ticket_xml:
        try:
            base_by_path, _, _ = _extract_ticket_values_by_path(base_ticket_xml)
        except ET.ParseError:
            log.warning("无法解析基底 PrintTicket XML，父 Feature 将回退队列默认值")

    # Validate & separate requested features and parameters.
    req_features: dict[str, OptionSpec] = {}
    req_params: dict[str, tuple[ParameterSpec, str]] = {}

    for key, val in flat.items():
        fspec = parsed.feature_by_name(key)
        if fspec is not None:
            if isinstance(val, bool) and fspec.kind == "boolean":
                target_name = fspec.on_value if val else fspec.off_value
            else:
                target_name = str(val)
            matched = next((o for o in fspec.options if o.name == target_name), None)
            if matched is None:
                raise ValueError(f"高级设置“{fspec.display_name}”不支持选项“{target_name}”")
            req_features[key] = matched
            continue

        pspec = parsed.parameter_by_name(key)
        if pspec is not None:
            if pspec.kind == "integer":
                try:
                    num = int(val)
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"高级设置“{pspec.display_name}”必须为整数") from exc
                if pspec.min_value is not None and num < pspec.min_value:
                    raise ValueError(f"高级设置“{pspec.display_name}”不能小于 {pspec.min_value}")
                if pspec.max_value is not None and num > pspec.max_value:
                    raise ValueError(f"高级设置“{pspec.display_name}”不能大于 {pspec.max_value}")
                req_params[key] = (pspec, str(num))
            elif pspec.kind == "decimal":
                try:
                    num_f = float(val)
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"高级设置“{pspec.display_name}”必须为数值") from exc
                if pspec.min_value is not None and num_f < pspec.min_value:
                    raise ValueError(f"高级设置“{pspec.display_name}”不能小于 {pspec.min_value}")
                if pspec.max_value is not None and num_f > pspec.max_value:
                    raise ValueError(f"高级设置“{pspec.display_name}”不能大于 {pspec.max_value}")
                req_params[key] = (pspec, f"{num_f:g}")
            else:
                req_params[key] = (pspec, str(val))

    # Ensure any requested child feature also has its parent feature included,
    # preserving the parent option from base_ticket_xml (e.g. driver preset) when present.
    for key in list(req_features):
        fspec = parsed.feature_by_name(key)
        while fspec and fspec.parent and fspec.parent not in req_features:
            parent_spec = parsed.feature_by_name(fspec.parent)
            if parent_spec is None:
                break
            parent_opt: OptionSpec | None = None
            if base_by_path:
                parent_path = _feature_hierarchy_path(parsed, parent_spec)
                base_match = _match_option_from_ticket(
                    parent_spec, base_by_path.get(parent_path), parsed.namespaces
                )
                if base_match is not None:
                    parent_opt = next((o for o in parent_spec.options if o.name == base_match), None)
            if parent_opt is None:
                parent_opt = next(
                    (o for o in parent_spec.options if o.name == parent_spec.default),
                    parent_spec.options[0],
                )
            req_features[parent_spec.name] = parent_opt
            fspec = parent_spec

    root = ET.Element("psf:PrintTicket", {"version": "1"})

    # Emit top-level features first, then attach children inside their parent element.
    feature_elements: dict[str, ET.Element] = {}
    ordered_features = [f for f in parsed.features if f.name in req_features]
    for fspec in ordered_features:
        _collect_prefixes(fspec.name, used_prefixes)
        parent_el = feature_elements.get(fspec.parent) if fspec.parent else root
        if parent_el is None:
            parent_el = root
        fel = ET.SubElement(parent_el, "psf:Feature", {"name": fspec.name})
        _append_option_element(fel, req_features[fspec.name], used_prefixes)
        feature_elements[fspec.name] = fel

    for pname, (pspec, str_val) in req_params.items():
        _collect_prefixes(pname, used_prefixes)
        _collect_prefixes(pspec.xml_type, used_prefixes)
        pel = ET.SubElement(root, "psf:ParameterInit", {"name": pname})
        vel = ET.SubElement(pel, "psf:Value", {"xsi:type": pspec.xml_type})
        vel.text = str_val

    # Attach namespace declarations on root element.
    ns_decls = {
        "psf": PSF_URI,
        "psk": PSK_URI,
        "xsi": XSI_URI,
        "xsd": XSD_URI,
    }
    for prefix in sorted(used_prefixes):
        if prefix not in ns_decls and prefix in parsed.namespaces:
            ns_decls[prefix] = parsed.namespaces[prefix]
    for prefix, uri in ns_decls.items():
        root.attrib[f"xmlns:{prefix}"] = uri

    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="utf-8")


def diff_print_ticket(
    parsed: ParsedCapabilities,
    advanced: dict[str, Any] | None,
    merged_ticket_xml: bytes | str,
    reason: str = "驱动因约束自动调整",
) -> list[dict[str, Any]]:
    """Compare requested advanced settings against merged/validated PrintTicket XML.
    Returns adjustment entries for every item modified or reverted by the driver."""
    flat = normalize_advanced_input(advanced)
    if not flat:
        return []

    merged_features, merged_params = _extract_ticket_values(merged_ticket_xml)
    adjustments: list[dict[str, Any]] = []

    for key, req_raw in flat.items():
        fspec = parsed.feature_by_name(key)
        if fspec is not None:
            req_name = (
                (fspec.on_value if req_raw else fspec.off_value)
                if isinstance(req_raw, bool) and fspec.kind == "boolean"
                else str(req_raw)
            )
            actual_name = _match_option_from_ticket(
                fspec, merged_features.get(fspec.expanded), parsed.namespaces
            )
            if actual_name is not None and actual_name != req_name:
                req_opt = next((o for o in fspec.options if o.name == req_name), None)
                act_opt = next((o for o in fspec.options if o.name == actual_name), None)
                adjustments.append({
                    "name": fspec.name,
                    "display_name": fspec.display_name,
                    "requested": req_name,
                    "requested_display": req_opt.display_name if req_opt else req_name,
                    "actual": actual_name,
                    "actual_display": act_opt.display_name if act_opt else actual_name,
                    "reason": reason,
                })
            continue

        pspec = parsed.parameter_by_name(key)
        if pspec is not None:
            actual_str = merged_params.get(pspec.expanded)
            if actual_str is None:
                continue
            if pspec.kind == "integer":
                req_num = _parse_number(str(req_raw), True)
                act_num = _parse_number(actual_str, True)
                if req_num is not None and act_num is not None and req_num != act_num:
                    adjustments.append({
                        "name": pspec.name,
                        "display_name": pspec.display_name,
                        "requested": req_num,
                        "requested_display": str(req_num),
                        "actual": act_num,
                        "actual_display": str(act_num),
                        "reason": reason,
                    })
            elif pspec.kind == "decimal":
                req_f = _parse_number(str(req_raw), False)
                act_f = _parse_number(actual_str, False)
                if req_f is not None and act_f is not None and abs(req_f - act_f) > 1e-6:
                    adjustments.append({
                        "name": pspec.name,
                        "display_name": pspec.display_name,
                        "requested": req_f,
                        "requested_display": f"{req_f:g}",
                        "actual": act_f,
                        "actual_display": f"{act_f:g}",
                        "reason": reason,
                    })
            else:
                if str(req_raw) != actual_str:
                    adjustments.append({
                        "name": pspec.name,
                        "display_name": pspec.display_name,
                        "requested": str(req_raw),
                        "requested_display": str(req_raw),
                        "actual": actual_str,
                        "actual_display": actual_str,
                        "reason": reason,
                    })

    return adjustments


def reconcile_final_adjustments(
    pt_adjustments: list[dict[str, Any]],
    final_diffs: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Reconcile intermediate PrintTicket adjustments against the final DEVMODE ticket diff.
    Final DEVMODE values always supersede intermediate values, and any intermediate
    adjustment that was restored to the requested value in the final DEVMODE is cleared."""
    pt_by_name = {adj["name"]: adj for adj in pt_adjustments}
    result: list[dict[str, Any]] = []
    for fadj in final_diffs:
        prev = pt_by_name.get(fadj["name"])
        if prev is not None and prev.get("actual") == fadj.get("actual"):
            result.append(prev)
        else:
            result.append(fadj)
    return result


def merge_orientation_adjustments(
    per_orientation: list[tuple[bool, list[dict[str, Any]]]],
) -> list[dict[str, Any]]:
    """Merge adjustments across one or more page orientations (portrait/landscape).
    When multiple orientations exist and results differ, annotates the scope in reason."""
    if not per_orientation:
        return []
    if len(per_orientation) == 1:
        return list(per_orientation[0][1])

    order: list[str] = []
    by_name: dict[str, list[tuple[bool, dict[str, Any]]]] = {}
    for landscape, adjs in per_orientation:
        for adj in adjs:
            name = adj["name"]
            if name not in by_name:
                order.append(name)
                by_name[name] = []
            by_name[name].append((landscape, adj))

    total_orientations = len(per_orientation)
    merged: list[dict[str, Any]] = []
    for name in order:
        entries = by_name[name]
        if len(entries) == total_orientations and len({e[1].get("actual") for e in entries}) == 1:
            merged.append(entries[0][1])
        else:
            for landscape, adj in entries:
                scope = "横向页" if landscape else "纵向页"
                reason = adj.get("reason") or ""
                scoped_reason = f"{scope}：{reason}" if reason else f"仅适用于{scope}"
                merged.append({**adj, "reason": scoped_reason})
    return merged


# ==================== Native IPP Advanced Mapping ====================

_IPP_QUALITY_LABELS = {3: "草稿 / 经济", 4: "标准", 5: "高质量"}
_IPP_OPTIMIZE_LABELS = {
    "auto": "自动",
    "photo": "照片",
    "graphic": "图形",
    "text": "文本",
    "text-and-graphic": "图文混排",
}
_IPP_INTENT_LABELS = {
    "auto": "自动",
    "perceptual": "可感知（照片）",
    "relative": "相对色度",
    "relative-bpc": "相对色度（黑点补偿）",
    "saturation": "饱和度（图表）",
    "absolute": "绝对色度",
}
_IPP_MEDIA_TYPE_LABELS = {
    "stationery": "普通纸",
    "stationery-coated": "涂层纸",
    "stationery-heavyweight": "厚纸",
    "stationery-letterhead": "信笺纸",
    "stationery-preprinted": "预印纸",
    "photographic": "照片纸",
    "photographic-glossy": "光面照片纸",
    "photographic-high-gloss": "高光照片纸",
    "photographic-semi-gloss": "半光面照片纸",
    "photographic-matte": "亚光照片纸",
    "photographic-satin": "绒面照片纸",
    "envelope": "信封",
    "labels": "标签纸",
    "transparency": "透明胶片",
}
_IPP_SOURCE_LABELS = {
    "auto": "自动选择",
    "main": "主纸盒",
    "top": "顶部进纸",
    "rear": "后部进纸器",
    "alternate": "备用纸盒",
    "manual": "手动进纸",
    "tray-1": "纸盒 1",
    "tray-2": "纸盒 2",
    "tray-3": "纸盒 3",
    "photo": "照片纸盒",
    "envelope": "信封进纸器",
    "by-pass-tray": "多功能进纸槽",
}
_IPP_MARGINS = ("media-left-margin", "media-top-margin", "media-right-margin", "media-bottom-margin")


def _ipp_values(attrs: dict[str, Any], key: str) -> list[Any]:
    return [v.data for v in attrs.get(key, [])]


def ipp_advanced_capabilities(native_attrs: dict[str, Any]) -> dict[str, Any]:
    """Map upstream IPP Get-Printer-Attributes into the common §6.2 advanced schema."""
    features: list[dict[str, Any]] = []

    # 1. Print quality
    qualities = [q for q in _ipp_values(native_attrs, "print-quality-supported") if q in _IPP_QUALITY_LABELS]
    if len(qualities) >= 2:
        q_default = next(iter(_ipp_values(native_attrs, "print-quality-default")), qualities[0])
        if q_default not in qualities:
            q_default = qualities[0]
        features.append({
            "name": "ipp:print-quality",
            "display_name": "打印质量",
            "kind": "select",
            "group": "画质与色彩",
            "description": "",
            "parent": None,
            "default": str(q_default),
            "options": [
                {"name": str(q), "display_name": _IPP_QUALITY_LABELS[q], "constrained": False}
                for q in qualities
            ],
        })

    # 2. Borderless (supported if all four margin-supported attributes include 0)
    supports_borderless = all(
        0 in _ipp_values(native_attrs, f"{m}-supported") for m in _IPP_MARGINS
    )
    if supports_borderless:
        features.append({
            "name": "ipp:borderless",
            "display_name": "无边距打印",
            "kind": "boolean",
            "group": "纸张与版面",
            "description": "将上下左右边距设为 0（需纸张支持无边距）",
            "parent": None,
            "default": "off",
            "on_value": "on",
            "off_value": "off",
            "options": [
                {"name": "off", "display_name": "关", "constrained": False},
                {"name": "on", "display_name": "开", "constrained": False},
            ],
        })

    # 3. Content optimize
    optimizes = _ipp_values(native_attrs, "print-content-optimize-supported")
    if len(optimizes) >= 2:
        opt_def = next(iter(_ipp_values(native_attrs, "print-content-optimize-default")), optimizes[0])
        features.append({
            "name": "ipp:print-content-optimize",
            "display_name": "内容优化",
            "kind": "select",
            "group": "画质与色彩",
            "description": "",
            "parent": None,
            "default": opt_def if opt_def in optimizes else optimizes[0],
            "options": [
                {"name": v, "display_name": _IPP_OPTIMIZE_LABELS.get(v, v), "constrained": False}
                for v in optimizes
            ],
        })

    # 4. Rendering intent
    intents = _ipp_values(native_attrs, "print-rendering-intent-supported")
    if len(intents) >= 2:
        int_def = next(iter(_ipp_values(native_attrs, "print-rendering-intent-default")), intents[0])
        features.append({
            "name": "ipp:print-rendering-intent",
            "display_name": "色彩渲染意图",
            "kind": "select",
            "group": "画质与色彩",
            "description": "",
            "parent": None,
            "default": int_def if int_def in intents else intents[0],
            "options": [
                {"name": v, "display_name": _IPP_INTENT_LABELS.get(v, v), "constrained": False}
                for v in intents
            ],
        })

    # 5. Media type
    media_types = _ipp_values(native_attrs, "media-type-supported")
    if len(media_types) >= 2:
        features.append({
            "name": "ipp:media-type",
            "display_name": "介质类型（IPP）",
            "kind": "select",
            "group": "纸张与版面",
            "description": "",
            "parent": None,
            "default": media_types[0],
            "options": [
                {"name": v, "display_name": _IPP_MEDIA_TYPE_LABELS.get(v, v), "constrained": False}
                for v in media_types
            ],
        })

    # 6. Media source
    media_sources = _ipp_values(native_attrs, "media-source-supported")
    if len(media_sources) >= 2:
        features.append({
            "name": "ipp:media-source",
            "display_name": "进纸源（IPP）",
            "kind": "select",
            "group": "纸张与版面",
            "description": "",
            "parent": None,
            "default": media_sources[0],
            "options": [
                {"name": v, "display_name": _IPP_SOURCE_LABELS.get(v, v), "constrained": False}
                for v in media_sources
            ],
        })

    return {"source": "ipp", "features": features, "parameters": []}


def _ipp_col_value(col: dict[str, Any], key: str) -> Any:
    entries = col.get(key)
    if not entries:
        return None
    return entries[0].data


def _ipp_col_size_hundredths(col: dict[str, Any]) -> tuple[int, int] | None:
    size = _ipp_col_value(col, "media-size")
    if not isinstance(size, dict):
        return None
    x = _ipp_col_value(size, "x-dimension")
    y = _ipp_col_value(size, "y-dimension")
    if isinstance(x, int) and isinstance(y, int) and x > 0 and y > 0:
        return (x, y)
    return None


def _ipp_col_margins(col: dict[str, Any]) -> tuple[int | None, ...]:
    return tuple(_ipp_col_value(col, m) for m in _IPP_MARGINS)


def _ipp_db_matches_size(
    col: dict[str, Any],
    target_size_hundredths: tuple[int, int] | None,
    target_paper_name: str | None,
) -> bool:
    col_size = _ipp_col_size_hundredths(col)
    col_name = _ipp_col_value(col, "media-size-name")
    if target_size_hundredths is not None and col_size is not None:
        return (
            abs(col_size[0] - target_size_hundredths[0]) <= 100
            and abs(col_size[1] - target_size_hundredths[1]) <= 100
        )
    if target_paper_name is not None and col_name is not None:
        return col_name == target_paper_name
    return False


def _ipp_margins_mm_from_col(col: dict[str, Any] | None) -> tuple[float, float, float, float]:
    if not col:
        return (0.0, 0.0, 0.0, 0.0)
    return tuple(((_ipp_col_value(col, m) or 0) / 100.0) for m in _IPP_MARGINS)


def resolve_ipp_media_margins(
    native_attrs: dict[str, Any],
    *,
    paper_name: str | None = None,
    paper_size_mm: tuple[float, float] | None = None,
    media_type: str | None = None,
    media_source: str | None = None,
    want_borderless: bool = False,
    duplex: str = "none",
    fallback_collection: dict[str, Any] | None = None,
    validate_media_col: Any = None,
    is_custom_size: bool = False,
) -> tuple[tuple[float, float, float, float], bool, str | None]:
    """Resolve effective (left, top, right, bottom) margins in mm and whether borderless
    is supported for the exact (paper, media_type, media_source, duplex) combination.
    Returns (margins_mm, borderless_active, fallback_reason_or_None)."""
    database = [
        v.data for v in native_attrs.get("media-col-database", [])
        if isinstance(v.data, dict)
    ]
    target_h = (
        (round(paper_size_mm[0] * 100), round(paper_size_mm[1] * 100))
        if paper_size_mm is not None
        else None
    )

    size_matches = [
        col for col in database
        if _ipp_db_matches_size(col, target_h, None if is_custom_size else paper_name)
    ]

    def _attr_compatible(col: dict[str, Any], key: str, val: str | None) -> bool:
        col_val = _ipp_col_value(col, key)
        return val is None or col_val is None or col_val == val

    combo_matches = [
        col for col in size_matches
        if _attr_compatible(col, "media-type", media_type)
        and _attr_compatible(col, "media-source", media_source)
    ]

    def _is_zero_margin(col: dict[str, Any]) -> bool:
        vals = _ipp_col_margins(col)
        return all(v == 0 for v in vals)

    def _pick_bordered(entries: list[dict[str, Any]]) -> tuple[float, float, float, float] | None:
        if not entries:
            return None
        non_zero = next((c for c in entries if not _is_zero_margin(c)), None)
        return _ipp_margins_mm_from_col(non_zero or entries[0])

    bordered_margins = (
        _pick_bordered(combo_matches)
        or _pick_bordered(size_matches)
        or (_ipp_margins_mm_from_col(fallback_collection) if fallback_collection else (0.0, 0.0, 0.0, 0.0))
    )

    if not want_borderless:
        return bordered_margins, False, None

    if duplex != "none":
        return bordered_margins, False, "双面打印与无边距冲突，已自动关闭"

    global_zero = all(0 in _ipp_values(native_attrs, f"{m}-supported") for m in _IPP_MARGINS)
    if not global_zero:
        return bordered_margins, False, "上游打印机不支持无边距，已自动关闭"

    if database:
        if combo_matches:
            if any(_is_zero_margin(col) for col in combo_matches):
                return (0.0, 0.0, 0.0, 0.0), True, None
            return bordered_margins, False, "当前纸张、介质或进纸源组合不支持无边距，已自动关闭"
        if size_matches:
            if callable(validate_media_col):
                if validate_media_col():
                    return (0.0, 0.0, 0.0, 0.0), True, None
            return bordered_margins, False, "当前纸张、介质或进纸源组合不支持无边距，已自动关闭"
        if callable(validate_media_col):
            if validate_media_col():
                return (0.0, 0.0, 0.0, 0.0), True, None
            return bordered_margins, False, "上游打印机确认当前尺寸不支持无边距，已自动关闭"
        return bordered_margins, False, "当前纸张尺寸未在设备无边距支持列表中，已自动关闭"

    if callable(validate_media_col):
        if validate_media_col():
            return (0.0, 0.0, 0.0, 0.0), True, None
        return bordered_margins, False, "上游打印机确认当前组合不支持无边距，已自动关闭"
    return (0.0, 0.0, 0.0, 0.0), True, None


def apply_ipp_advanced(
    template: dict[str, Any],
    advanced: dict[str, Any] | None,
    native_attrs: dict[str, Any],
    *,
    paper_name: str | None = None,
    paper_size_mm: tuple[float, float] | None = None,
    duplex: str = "none",
    is_custom_size: bool = False,
    fallback_collection: dict[str, Any] | None = None,
    validate_media_col: Any = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Apply settings.advanced onto an IPP job template dict (codec.Value format).
    Explicit basic settings already present in template (e.g., media-source, media-type)
    take priority over advanced overrides and emit conflict adjustments when differing.
    Returns (updated_template, adjustments)."""
    from ..ipp import codec as c

    updated = dict(template)
    flat = normalize_advanced_input(advanced)
    adjustments: list[dict[str, Any]] = []

    if "ipp:print-quality" in flat:
        try:
            qval = int(flat["ipp:print-quality"])
        except (TypeError, ValueError) as exc:
            raise ValueError("打印质量必须为有效枚举值") from exc
        supported_q = _ipp_values(native_attrs, "print-quality-supported")
        if supported_q and qval not in supported_q:
            fallback_q = next(iter(_ipp_values(native_attrs, "print-quality-default")), supported_q[0])
            adjustments.append({
                "name": "ipp:print-quality",
                "display_name": "打印质量",
                "requested": str(qval),
                "requested_display": _IPP_QUALITY_LABELS.get(qval, str(qval)),
                "actual": str(fallback_q),
                "actual_display": _IPP_QUALITY_LABELS.get(fallback_q, str(fallback_q)),
                "reason": "上游打印机不支持所选质量，已回退默认值",
            })
            qval = fallback_q
        updated["print-quality"] = c.values(c.ENUM, qval)

    for adv_key, ipp_key, label, label_map in (
        ("ipp:print-content-optimize", "print-content-optimize", "内容优化", _IPP_OPTIMIZE_LABELS),
        ("ipp:print-rendering-intent", "print-rendering-intent", "色彩渲染意图", _IPP_INTENT_LABELS),
    ):
        if adv_key not in flat:
            continue
        val = str(flat[adv_key])
        supported = _ipp_values(native_attrs, f"{ipp_key}-supported")
        if supported and val not in supported:
            fallback = next(iter(_ipp_values(native_attrs, f"{ipp_key}-default")), supported[0])
            adjustments.append({
                "name": adv_key,
                "display_name": label,
                "requested": val,
                "requested_display": label_map.get(val, val),
                "actual": fallback,
                "actual_display": label_map.get(fallback, fallback),
                "reason": "上游打印机不支持所选项，已回退默认值",
            })
            val = fallback
        updated[ipp_key] = c.values(c.KEYWORD, val)

    # Media source & media type: explicit basic fields already in template take priority.
    for adv_key, ipp_key, label, label_map, conflict_reason in (
        ("ipp:media-type", "media-type", "介质类型（IPP）", _IPP_MEDIA_TYPE_LABELS, "与基础介质类型设置冲突，已优先使用基础设置"),
        ("ipp:media-source", "media-source", "进纸源（IPP）", _IPP_SOURCE_LABELS, "与基础进纸源设置冲突，已优先使用基础设置"),
    ):
        if adv_key not in flat:
            continue
        val = str(flat[adv_key])
        existing_col = updated["media-col"][0].data if "media-col" in updated else {}
        basic_val = (
            updated[ipp_key][0].data
            if ipp_key in updated and updated[ipp_key]
            else _ipp_col_value(existing_col, ipp_key)
        )
        if basic_val is not None:
            if str(basic_val) != val:
                adjustments.append({
                    "name": adv_key,
                    "display_name": label,
                    "requested": val,
                    "requested_display": label_map.get(val, val),
                    "actual": str(basic_val),
                    "actual_display": label_map.get(str(basic_val), str(basic_val)),
                    "reason": conflict_reason,
                })
            continue
        supported = _ipp_values(native_attrs, f"{ipp_key}-supported")
        if supported and val not in supported:
            fallback = next(iter(_ipp_values(native_attrs, f"{ipp_key}-default")), supported[0])
            adjustments.append({
                "name": adv_key,
                "display_name": label,
                "requested": val,
                "requested_display": label_map.get(val, val),
                "actual": fallback,
                "actual_display": label_map.get(fallback, fallback),
                "reason": "上游打印机不支持所选项，已回退默认值",
            })
            val = fallback
        updated[ipp_key] = c.values(c.KEYWORD, val)

    existing_col = dict(updated["media-col"][0].data) if "media-col" in updated else {}
    eff_media_type = (
        updated["media-type"][0].data
        if "media-type" in updated and updated["media-type"]
        else _ipp_col_value(existing_col, "media-type")
    )
    eff_media_source = (
        updated["media-source"][0].data
        if "media-source" in updated and updated["media-source"]
        else _ipp_col_value(existing_col, "media-source")
    )

    def _build_media_col(zero_margins: bool) -> dict[str, Any]:
        col = dict(existing_col)
        if paper_size_mm is not None:
            col["media-size"] = c.values(c.COLLECTION, {
                "x-dimension": c.values(c.INTEGER, round(paper_size_mm[0] * 100)),
                "y-dimension": c.values(c.INTEGER, round(paper_size_mm[1] * 100)),
            })
        if paper_name and not is_custom_size:
            col["media-size-name"] = c.values(c.KEYWORD, paper_name)
        elif is_custom_size:
            col.pop("media-size-name", None)
        if eff_media_type is not None:
            col["media-type"] = c.values(c.KEYWORD, str(eff_media_type))
        if eff_media_source is not None:
            col["media-source"] = c.values(c.KEYWORD, str(eff_media_source))
        if zero_margins:
            for m in _IPP_MARGINS:
                col[m] = c.values(c.INTEGER, 0)
        return col

    want_borderless = False
    if "ipp:borderless" in flat:
        raw_b = flat["ipp:borderless"]
        want_borderless = raw_b is True or str(raw_b).lower() in ("on", "true", "1")

    borderless_active = False
    if want_borderless:
        validator = None
        if callable(validate_media_col):
            proposed = _build_media_col(zero_margins=True)
            validator = lambda: bool(validate_media_col(proposed))
        _, borderless_active, fallback_reason = resolve_ipp_media_margins(
            native_attrs,
            paper_name=paper_name,
            paper_size_mm=paper_size_mm,
            media_type=str(eff_media_type) if eff_media_type is not None else None,
            media_source=str(eff_media_source) if eff_media_source is not None else None,
            want_borderless=True,
            duplex=duplex,
            fallback_collection=fallback_collection,
            validate_media_col=validator,
            is_custom_size=is_custom_size,
        )
        if not borderless_active:
            adjustments.append({
                "name": "ipp:borderless",
                "display_name": "无边距打印",
                "requested": "on",
                "requested_display": "开",
                "actual": "off",
                "actual_display": "关",
                "reason": fallback_reason or "上游打印机不支持无边距，已自动关闭",
            })

    media_col_supported = set(_ipp_values(native_attrs, "media-col-supported"))
    job_creation_supported = set(_ipp_values(native_attrs, "job-creation-attributes-supported"))
    needs_media_col_for_attrs = (
        (eff_media_type is not None and "media-type" in media_col_supported and "media-type" not in job_creation_supported)
        or (eff_media_source is not None and "media-source" in media_col_supported and "media-source" not in job_creation_supported)
    )

    if borderless_active or is_custom_size or "media-col" in updated or needs_media_col_for_attrs:
        col = _build_media_col(zero_margins=borderless_active)
        updated["media-col"] = c.values(c.COLLECTION, col)
        updated.pop("media", None)
        if "media-type" in col:
            updated.pop("media-type", None)
        if "media-source" in col:
            updated.pop("media-source", None)

    return updated, adjustments


# ==================== Windows prntvpt.dll ctypes Client ====================

K_PT_PAGE_SCOPE = 0
K_PT_DOCUMENT_SCOPE = 1
K_PT_JOB_SCOPE = 2
K_USER_DEFAULT_DEVMODE = 0
K_PRINTER_DEFAULT_DEVMODE = 1
S_PT_NO_CONFLICT = 0x00040001
S_PT_CONFLICT_RESOLVED = 0x00040002
COINIT_MULTITHREADED = 0x0
RPC_E_CHANGED_MODE = -2147417850
GMEM_MOVEABLE = 0x0002
STREAM_SEEK_SET = 0
STREAM_SEEK_END = 2


class _ComStream:
    """Thin ctypes wrapper around a Win32 COM IStream* created via CreateStreamOnHGlobal."""

    def __init__(self, ptr: ctypes.c_void_p):
        self.ptr = ptr

    def _vtable_fn(self, index: int, restype: Any, *argtypes: Any) -> Any:
        vtable_ptr = ctypes.cast(self.ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
        fn_type = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
        return fn_type(vtable_ptr[index])

    def read_all(self) -> bytes:
        seek = self._vtable_fn(5, ctypes.c_long, ctypes.c_int64, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint64))
        read = self._vtable_fn(3, ctypes.c_long, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32))
        end_pos = ctypes.c_uint64(0)
        hr = seek(self.ptr, 0, STREAM_SEEK_END, ctypes.byref(end_pos))
        if hr < 0:
            raise PrinterError(f"读取 PrintTicket 流长度失败 (0x{hr & 0xFFFFFFFF:08X})")
        size = end_pos.value
        if size == 0:
            return b""
        hr = seek(self.ptr, 0, STREAM_SEEK_SET, None)
        if hr < 0:
            raise PrinterError(f"重置 PrintTicket 流位置失败 (0x{hr & 0xFFFFFFFF:08X})")
        buf = ctypes.create_string_buffer(size)
        got = ctypes.c_uint32(0)
        hr = read(self.ptr, buf, size, ctypes.byref(got))
        if hr < 0:
            raise PrinterError(f"读取 PrintTicket 流内容失败 (0x{hr & 0xFFFFFFFF:08X})")
        return buf.raw[:got.value]

    def set_size(self, size: int) -> None:
        fn = self._vtable_fn(6, ctypes.c_long, ctypes.c_uint64)
        hr = fn(self.ptr, size)
        if hr < 0:
            raise PrinterError(f"设置 PrintTicket 流长度失败 (0x{hr & 0xFFFFFFFF:08X})")

    def release(self) -> None:
        if self.ptr and self.ptr.value:
            rel = self._vtable_fn(2, ctypes.c_uint32)
            rel(self.ptr)
            self.ptr = ctypes.c_void_p(0)


class Win32PrintTicketClient:
    """Windows prntvpt.dll ctypes binding (only instantiated on sys.platform == 'win32')."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise ImportError("prntvpt.dll 仅支持 Windows")
        from ctypes import wintypes

        self.prntvpt = ctypes.WinDLL("prntvpt.dll")
        self.ole32 = ctypes.WinDLL("ole32.dll")
        self.oleaut32 = ctypes.WinDLL("oleaut32.dll")
        self.kernel32 = ctypes.WinDLL("kernel32.dll")

        self.ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
        self.ole32.CoInitializeEx.restype = ctypes.c_long
        self.ole32.CoUninitialize.argtypes = []
        self.ole32.CoUninitialize.restype = None

        self.ole32.CreateStreamOnHGlobal.argtypes = [ctypes.c_void_p, wintypes.BOOL, ctypes.POINTER(ctypes.c_void_p)]
        self.ole32.CreateStreamOnHGlobal.restype = ctypes.c_long

        self.oleaut32.SysFreeString.argtypes = [ctypes.c_void_p]
        self.oleaut32.SysFreeString.restype = None

        self.kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        self.kernel32.GlobalAlloc.restype = ctypes.c_void_p
        self.kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        self.kernel32.GlobalLock.restype = ctypes.c_void_p
        self.kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        self.kernel32.GlobalUnlock.restype = wintypes.BOOL
        self.kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
        self.kernel32.GlobalFree.restype = ctypes.c_void_p

        self.prntvpt.PTOpenProvider.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p)]
        self.prntvpt.PTOpenProvider.restype = ctypes.c_long
        self.prntvpt.PTCloseProvider.argtypes = [ctypes.c_void_p]
        self.prntvpt.PTCloseProvider.restype = ctypes.c_long
        self.prntvpt.PTReleaseMemory.argtypes = [ctypes.c_void_p]
        self.prntvpt.PTReleaseMemory.restype = ctypes.c_long

        self.prntvpt.PTGetPrintCapabilities.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
        ]
        self.prntvpt.PTGetPrintCapabilities.restype = ctypes.c_long

        self.prntvpt.PTMergeAndValidatePrintTicket.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int,
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
        ]
        self.prntvpt.PTMergeAndValidatePrintTicket.restype = ctypes.c_long

        self.prntvpt.PTConvertDevModeToPrintTicket.argtypes = [
            ctypes.c_void_p, wintypes.ULONG, ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p,
        ]
        self.prntvpt.PTConvertDevModeToPrintTicket.restype = ctypes.c_long

        self.prntvpt.PTConvertPrintTicketToDevMode.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
            ctypes.POINTER(wintypes.ULONG), ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
        ]
        self.prntvpt.PTConvertPrintTicketToDevMode.restype = ctypes.c_long

    def _bstr_to_str(self, bstr_ptr: ctypes.c_void_p) -> str:
        if not bstr_ptr or not bstr_ptr.value:
            return ""
        try:
            return ctypes.wstring_at(bstr_ptr.value)
        finally:
            self.oleaut32.SysFreeString(bstr_ptr)

    @contextmanager
    def _stream(self, initial: bytes | None = None):
        hglobal = None
        if initial is not None:
            size = max(1, len(initial))
            hglobal = self.kernel32.GlobalAlloc(GMEM_MOVEABLE, size)
            if not hglobal:
                raise PrinterError("分配 PrintTicket 内存流失败")
            if initial:
                locked = self.kernel32.GlobalLock(hglobal)
                if not locked:
                    self.kernel32.GlobalFree(hglobal)
                    raise PrinterError("锁定 PrintTicket 内存流失败")
                try:
                    ctypes.memmove(locked, initial, len(initial))
                finally:
                    self.kernel32.GlobalUnlock(hglobal)
        pstm = ctypes.c_void_p(0)
        hr = self.ole32.CreateStreamOnHGlobal(hglobal, True, ctypes.byref(pstm))
        if hr < 0:
            if hglobal:
                self.kernel32.GlobalFree(hglobal)
            raise PrinterError(f"创建 COM IStream 失败 (0x{hr & 0xFFFFFFFF:08X})")
        stream = _ComStream(pstm)
        try:
            if initial is not None:
                stream.set_size(len(initial))
            yield stream
        finally:
            stream.release()

    @contextmanager
    def provider(self, printer_name: str):
        co_hr = self.ole32.CoInitializeEx(None, COINIT_MULTITHREADED)
        should_uninit = co_hr in (0, 1)
        if co_hr < 0 and co_hr != RPC_E_CHANGED_MODE:
            raise PrinterError(f"初始化 COM 失败 (0x{co_hr & 0xFFFFFFFF:08X})")
        handle = ctypes.c_void_p(0)
        try:
            hr = self.prntvpt.PTOpenProvider(printer_name, 1, ctypes.byref(handle))
            if hr < 0:
                raise PrinterError(f"打开 PrintTicket 提供程序失败 (0x{hr & 0xFFFFFFFF:08X})")
            try:
                yield handle
            finally:
                self.prntvpt.PTCloseProvider(handle)
        finally:
            if should_uninit:
                self.ole32.CoUninitialize()

    def devmode_to_ticket(self, hprovider: ctypes.c_void_p, devmode_bytes: bytes) -> bytes:
        buf = ctypes.create_string_buffer(devmode_bytes, len(devmode_bytes))
        with self._stream() as out_stream:
            hr = self.prntvpt.PTConvertDevModeToPrintTicket(
                hprovider, len(devmode_bytes), buf, K_PT_JOB_SCOPE, out_stream.ptr,
            )
            if hr < 0:
                raise PrinterError(f"DEVMODE 转 PrintTicket 失败 (0x{hr & 0xFFFFFFFF:08X})")
            return out_stream.read_all()

    def get_capabilities_xml(
        self, printer_name: str, base_devmode_bytes: bytes | None = None,
    ) -> tuple[bytes, bytes | None]:
        with self.provider(printer_name) as hp:
            default_ticket_xml = (
                self.devmode_to_ticket(hp, base_devmode_bytes) if base_devmode_bytes else None
            )
            err_bstr = ctypes.c_void_p(0)
            with self._stream(default_ticket_xml) if default_ticket_xml else self._stream() as base_s:
                with self._stream() as caps_s:
                    base_ptr = base_s.ptr if default_ticket_xml else None
                    hr = self.prntvpt.PTGetPrintCapabilities(hp, base_ptr, caps_s.ptr, ctypes.byref(err_bstr))
                    err_msg = self._bstr_to_str(err_bstr)
                    if hr < 0:
                        raise PrinterError(f"读取 PrintCapabilities 失败：{err_msg or hex(hr & 0xFFFFFFFF)}")
                    return caps_s.read_all(), default_ticket_xml

    def apply_advanced_to_devmode(
        self,
        printer_name: str,
        base_devmode_bytes: bytes,
        parsed: ParsedCapabilities,
        advanced: dict[str, Any] | None,
    ) -> tuple[bytes, list[dict[str, Any]]]:
        from ctypes import wintypes

        flat = normalize_advanced_input(advanced)
        if not flat:
            return base_devmode_bytes, []

        with self.provider(printer_name) as hp:
            base_ticket_xml = self.devmode_to_ticket(hp, base_devmode_bytes)
            delta_xml = build_delta_ticket(parsed, flat, base_ticket_xml=base_ticket_xml)
            err_bstr = ctypes.c_void_p(0)
            with self._stream(base_ticket_xml) as base_s, \
                    self._stream(delta_xml) as delta_s, \
                    self._stream() as merged_s:
                hr = self.prntvpt.PTMergeAndValidatePrintTicket(
                    hp, base_s.ptr, delta_s.ptr, K_PT_JOB_SCOPE, merged_s.ptr, ctypes.byref(err_bstr),
                )
                err_msg = self._bstr_to_str(err_bstr)
                if hr < 0:
                    raise PrinterError(f"PrintTicket 合并校验失败：{err_msg or hex(hr & 0xFFFFFFFF)}")
                merged_xml = merged_s.read_all()

            out_len = wintypes.ULONG(0)
            out_ptr = ctypes.c_void_p(0)
            err_bstr2 = ctypes.c_void_p(0)
            with self._stream(merged_xml) as merged_in:
                hr = self.prntvpt.PTConvertPrintTicketToDevMode(
                    hp, merged_in.ptr, K_USER_DEFAULT_DEVMODE, K_PT_JOB_SCOPE,
                    ctypes.byref(out_len), ctypes.byref(out_ptr), ctypes.byref(err_bstr2),
                )
                err_msg2 = self._bstr_to_str(err_bstr2)
                if hr < 0:
                    raise PrinterError(f"PrintTicket 转 DEVMODE 失败：{err_msg2 or hex(hr & 0xFFFFFFFF)}")
                try:
                    new_devmode = ctypes.string_at(out_ptr.value, out_len.value)
                finally:
                    if out_ptr.value:
                        self.prntvpt.PTReleaseMemory(out_ptr)

        adjustments = diff_print_ticket(parsed, flat, merged_xml)
        return new_devmode, adjustments
