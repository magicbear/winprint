"""Shared virtual-printer detection for Web listing and IPP/AirPrint exposure."""
import re

IPP_ALIAS_SUFFIX = " (IPP)"

# 名称或驱动名命中即视为 Windows 虚拟队列（PDF / Fax / XPS / OneNote / 远程桌面等）
VIRTUAL_NAME = re.compile(
    r"\bfax\b|onenote|print to pdf|xps document writer|pdfcreator|adobe pdf"
    r"|打印为\s*pdf|传真|send to|remote desktop easy print|microsoft xps",
    re.I,
)
# 虚拟端口：打印到文件/提示/传真/XPS
VIRTUAL_PORT = re.compile(r"^(?:portprompt|nul|shrfax|xpsport)\s*:", re.I)


def _field(printer, *keys):
    for key in keys:
        value = printer.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def is_virtual_printer(printer):
    """Return True for virtual Windows queues; native IPP alias entries are kept."""
    name = _field(printer, "name", "pPrinterName")
    if name.endswith(IPP_ALIAS_SUFFIX):
        return False
    driver = _field(printer, "driver", "driver_name", "drivername", "pDriverName")
    port = _field(printer, "port", "port_name", "portname", "pPortName")
    return bool(VIRTUAL_NAME.search(name) or VIRTUAL_NAME.search(driver) or VIRTUAL_PORT.match(port))


def filter_printers(printers, show_virtual=False):
    items = list(printers)
    if show_virtual:
        return items
    return [printer for printer in items if not is_virtual_printer(printer)]


MODEL = re.compile(r"\b(?:DL[- ]?\d+[A-Z]*|TM[- ]?[CL]\d+[A-Z]*|LW[- ]?\d+[A-Z]*|"
                   r"L\d{4,}[A-Z]*|SC[- ]?P\d+[A-Z]*)\b", re.I)


def printer_model(driver):
    match = MODEL.search(driver)
    return match.group().upper().replace(" ", "-") if match else driver


def recommended_queue_names(models, printers):
    keywords = [printer_model(model).strip().casefold() for model in models if model.strip()]
    return [printer["name"] for printer in printers if any(
        keyword in printer.get(field, "").casefold()
        for keyword in keywords for field in ("driver", "model", "name"))]
