"""Normalize pywin32 values without importing Windows APIs."""

from .base import PrinterError


def paper_sizes(ids, names, dimensions):
    return [
        dict(id=i, name=n.split("\0", 1)[0].strip(), width_mm=size["x"] / 10, height_mm=size["y"] / 10)
        for i, n, size in zip(ids, names, dimensions)
        if size["x"] > 0 and size["y"] > 0
    ]


def resolutions(entries):
    return [[r["xdpi"], r["ydpi"]] for r in entries if r["xdpi"] > 0 and r["ydpi"] > 0]


def supported_default(value, entries, fallback=None):
    return value if any(entry["id"] == value for entry in entries) else fallback


def printer_status(status, attributes=0):
    if attributes & 0x400 or status & (0x80 | 0x1000):
        return "offline"
    if status & 1:
        return "paused"
    if status & (0x2 | 0x8 | 0x10 | 0x40 | 0x40000 | 0x100000 | 0x400000):
        return "error"
    if status & (0x100 | 0x200 | 0x400 | 0x4000):
        return "busy"
    return "ready" if status in (0, 0x20000) else "unknown"



def driver_devmode(mode, required_size, factory, populate):
    if required_size <= 0:
        raise PrinterError("无法取得打印驱动的 DEVMODE 长度")
    if mode is not None and required_size <= mode.Size + mode.DriverExtra:
        return mode
    extra = max(0, required_size - factory().Size)
    if extra > 65535:
        raise PrinterError("打印驱动的 DEVMODE 超出支持的缓冲长度")
    mode = factory(extra)
    if populate(mode) != 1:
        raise PrinterError("打印驱动未提供默认 DEVMODE")
    return mode


def merge_devmode_with_output(input_mode, required_size, factory, merge_fn):
    """Allocate a fresh output DEVMODE sized to at least required_size so Win32
    DocumentProperties never writes past a smaller PrintTicket/preset input buffer."""
    if required_size <= 0:
        raise PrinterError("无法取得打印驱动的 DEVMODE 长度")
    header_size = factory().Size
    extra = max(0, required_size - header_size)
    if extra > 65535:
        raise PrinterError("打印驱动的 DEVMODE 超出支持的缓冲长度")
    output_mode = factory(extra)
    if output_mode.Size + output_mode.DriverExtra < required_size:
        raise PrinterError("无法分配足够大小的 DEVMODE 输出缓冲区")
    if merge_fn(output_mode, input_mode) != 1:
        raise PrinterError("打印驱动拒绝了所选设置")
    return output_mode


def merged_fields(mode, requested):
    """Return only requested values the driver changed or cleared."""
    return [(field, flag, value) for field, flag, value in requested
            if not mode.Fields & flag or getattr(mode, field) != value]

def geometry_matches(actual, expected, *, dpi=None):
    if dpi:
        # Custom media may round to a tenth of a millimeter and to device dots.
        # Never let the general stock tolerance hide a wrong tape selection.
        return all(abs(a - b) <= 0.5 + 25.4 / axis_dpi
                   for a, b, axis_dpi in zip(actual, expected, dpi))
    if abs(expected[0] - expected[1]) > 3 and (actual[0] > actual[1]) != (expected[0] > expected[1]):
        return False
    return all(abs(a - b) <= max(3, b * 0.03) for a, b in zip(actual, expected))


def paper_mode_candidates(paper_id, custom_size, capabilities):
    """Yield (paper flag ID, explicit feed dimensions), in order of preference.

    None as the ID means dimensions only. A registered name stays the first
    choice for registered media; a DC must verify every alternative.
    """
    papers = capabilities["papers"]
    if capabilities.get("custom_size_widths_mm"):
        if custom_size is None:
            return [(paper_id, None)]
        matching = [p["id"] for p in papers if abs(p["width_mm"] - custom_size[0]) <= 0.05]
        if not matching:
            raise ValueError("所选宽度没有对应的色带表单")
        return [(paper_id if paper_id in matching else matching[0], custom_size)]
    if custom_size is not None:
        return [(256, custom_size), (None, custom_size)]
    options = [(paper_id, None)]
    paper = next((p for p in papers if p["id"] == paper_id), None)
    if paper and paper_id >= 256:
        size = (paper["width_mm"], paper["height_mm"])
        options.extend(dict.fromkeys(((paper_id, size), (256, size), (None, size))))
    return options
