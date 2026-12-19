import re


DOCUMENT_MODELS = re.compile(r"\b(?:l15160|sc[\s-]*p700)\b", re.I)
LABEL_MODELS = re.compile(
    r"(?:\blabel\b|标签|\btm[\s-]*[cl]\d|\blw[\s-]*\d|\bdl[\s-]*7\d|"
    r"\b(?:zd|zt|gk)\s*[- ]?\d|\btsc\b|\bbrother\s*[- ]?(?:ql|td)[-\s]*\d|"
    r"\bdymo\b|\bxprinter\b|\bgprinter\b|\bhprt\b)",
    re.I,
)


def printer_kind(name, capabilities, driver=""):
    identity = f"{name} {driver}"
    if DOCUMENT_MODELS.search(identity):
        return "document"
    if LABEL_MODELS.search(identity):
        return "label"
    papers = capabilities.get("papers", [])
    if papers and all(min(paper["width_mm"], paper["height_mm"]) <= 120 for paper in papers):
        return "label"
    if papers:
        return "document"
    bounds = capabilities.get("custom_size_range_mm")
    if bounds and bounds[1][0] <= 120:
        return "label"
    return "document"


def printable_warnings(label, sheet, reverse=False):
    area = sheet.printable
    left = sheet.width_mm - area.x_mm - area.width_mm if reverse else area.x_mm
    top = sheet.height_mm - area.y_mm - area.height_mm if reverse else area.y_mm
    warnings = []
    for element in label.elements:
        if element.type == "line":
            pad = element.stroke_mm / 2
            x1, x2 = min(element.x_mm, element.x2_mm) - pad, max(element.x_mm, element.x2_mm) + pad
            y1, y2 = min(element.y_mm, element.y2_mm) - pad, max(element.y_mm, element.y2_mm) + pad
        else:
            w, h = ((element.h_mm, element.w_mm) if element.rotate in (90, 270)
                    else (element.w_mm, element.h_mm))
            x1 = element.x_mm + (element.w_mm - w) / 2
            y1 = element.y_mm + (element.h_mm - h) / 2
            x2, y2 = x1 + w, y1 + h
        if (x1 < left or y1 < top or
                x2 > left + area.width_mm or y2 > top + area.height_mm):
            warnings.append((element.type, f"元素“{element.id}”超出打印机可打印区域，将被裁切"))
    return warnings


def match_paper(width, height, papers, preferred_id=None):
    for rotated in (False, True):
        matches = []
        for paper in papers:
            w, h = paper["width_mm"], paper["height_mm"]
            if rotated:
                w, h = h, w
            if abs(w - width) <= 0.500000001 and abs(h - height) <= 0.500000001:
                matches.append((abs(w-width) + abs(h-height), paper))
        if matches:
            return min(matches, key=lambda item: (item[1]["id"] != preferred_id, item[0]))[1]
    return None


def label_stock(width, height, capabilities, preferred_id=None):
    """Return driver form ID and optional dimensions in feed coordinates."""
    papers = capabilities["papers"]
    if not papers:
        raise ValueError("打印机没有可用纸张")
    if matched := match_paper(width, height, papers, preferred_id):
        return matched["id"], None
    bounds = capabilities.get("custom_size_range_mm")
    tape = capabilities.get("custom_size_widths_mm")
    if tape:
        # Tape width is a discrete form dimension; only the feed length is custom.
        for w, h in ((width, height), (height, width)):
            matches = [paper for paper in papers if any(
                paper["width_mm"] == size and abs(size - w) <= 0.05 for size in tape)]
            if matches and (not bounds or bounds[0][1] <= h <= bounds[1][1]):
                selected = next((paper for paper in matches if paper["id"] == preferred_id), matches[0])
                return selected["id"], (selected["width_mm"], h)
        widths = "、".join(f"{size:g}" for size in tape)
        lengths = f"，长度 {bounds[0][1]:g}–{bounds[1][1]:g} mm" if bounds else ""
        raise ValueError(f"标签尺寸超出打印机色带范围：支持宽度 {widths} mm{lengths}")
    fallback = capabilities["defaults"]["paper_id"]
    if not any(paper["id"] == fallback for paper in papers):
        fallback = papers[0]["id"]
    for size in ((width, height), (height, width)):
        if not bounds or all(low <= value <= high for value, low, high in zip(size, *bounds)):
            return fallback, size
    raise ValueError("标签尺寸超出打印机自定义纸张范围")


def label_sizes(capabilities):
    result = [dict(paper) for paper in capabilities["papers"]
              if paper["id"] >= 256 or min(paper["width_mm"], paper["height_mm"]) <= 120]
    if bounds := capabilities.get("custom_size_range_mm"):
        result.append(dict(id=0, name="自定义尺寸", custom=True,
                           min_width_mm=bounds[0][0], min_height_mm=bounds[0][1],
                           max_width_mm=bounds[1][0], max_height_mm=bounds[1][1]))
        if widths := capabilities.get("custom_size_widths_mm"):
            result[-1]["widths_mm"] = widths
    return result
