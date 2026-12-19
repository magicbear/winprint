import math

from PIL import Image, ImageDraw, ImageOps


def _warning_frame(layer, element):
    width, height = layer.size
    sx, sy = width / element.w_mm, height / element.h_mm
    band = min(element.size_mm, element.w_mm / 2, element.h_mm / 2)
    mask = Image.new("L", layer.size, 255)
    inner = (round(band * sx), round(band * sy),
             width - round(band * sx) - 1, height - round(band * sy) - 1)
    if (element.size_mm * 2 < min(element.w_mm, element.h_mm)
            and inner[0] <= inner[2] and inner[1] <= inner[3]):
        ImageDraw.Draw(mask).rectangle(inner, fill=0)
    stripes = Image.new("RGBA", layer.size, element.color2 or (0, 0, 0, 0))
    draw = ImageDraw.Draw(stripes)

    def pt(x, y):
        return round(x * sx), round(y * sy)

    if element.pattern == "hazard":
        unit = element.size_mm
        start = math.floor(-element.h_mm / (2 * unit)) * 2 * unit
        for i in range(math.ceil((element.w_mm - start) / (2 * unit)) + 1):
            x = start + i * 2 * unit
            draw.polygon([pt(x, 0), pt(x + unit, 0),
                          pt(x + unit + element.h_mm, element.h_mm),
                          pt(x + element.h_mm, element.h_mm)], fill=element.color)
    else:
        pen = max(1, round(element.stroke_mm * min(sx, sy)))
        for vertical in (False, True):
            length = element.h_mm if vertical else element.w_mm
            span = max(0, length - band)
            count = max(1, round(span / element.size_mm))
            for opposite in (False, True):
                points = []
                for i in range(count * 2 + 1):
                    along = band / 2 + span * i / (count * 2)
                    depth = band * (.5 if i in (0, count * 2) else
                                    (.2 if i % 2 == 0 else .8))
                    if opposite:
                        depth = (element.w_mm if vertical else element.h_mm) - depth
                    points.append(pt(depth, along) if vertical else pt(along, depth))
                draw.line(points, fill=element.color, width=pen, joint="curve")
    layer.paste(stripes, (0, 0), mask)


def draw_frame(layer, element, scale_x, scale_y):
    """Draw one quadrant in physical units, then mirror it on device pixels."""
    if element.pattern in ("hazard", "chevron"):
        _warning_frame(layer, element)
        return
    width, height = layer.size
    qw, qh = (width + 1) // 2, (height + 1) // 2
    quadrant = Image.new("RGBA", (qw, qh))
    draw = ImageDraw.Draw(quadrant)
    sx = (width - 1) / element.w_mm
    sy = (height - 1) / element.h_mm
    pen = max(1, min(width, height, round(element.stroke_mm * min(scale_x, scale_y))))
    color = element.color
    unit = min(element.size_mm, element.w_mm, element.h_mm)
    inset = unit / 2

    def point(x, y):
        return round(x * sx), round(y * sy)

    def line(points):
        draw.line([point(x, y) for x, y in points], fill=color, width=pen, joint="curve")

    def ellipse(x, y, rx, ry, *, fill=None):
        draw.ellipse((*point(x - rx, y - ry), *point(x + rx, y + ry)),
                     fill=fill, outline=color, width=pen)

    def motif(cx, cy, vertical=False):
        size = unit * 0.72

        def place(x, y):
            return (cx + y * size, cy + x * size) if vertical else (cx + x * size, cy + y * size)

        if element.pattern == "dots":
            ellipse(cx, cy, size * 0.28, size * 0.28, fill=color)
        elif element.pattern == "hearts":
            # A polygonal heart remains printable without relying on glyph fonts.
            coords = [(-.48, -.12), (-.46, -.28), (-.34, -.42), (-.18, -.43),
                      (0, -.26), (.18, -.43), (.34, -.42), (.46, -.28),
                      (.48, -.12), (.42, .04), (0, .45), (-.42, .04)]
            draw.polygon([point(*place(x, y)) for x, y in coords], fill=color)
        elif element.pattern == "stars":
            coords = []
            for index in range(10):
                angle = -math.pi / 2 + index * math.pi / 5
                radius = .48 if index % 2 == 0 else .21
                coords.append(point(*place(radius * math.cos(angle), radius * math.sin(angle))))
            draw.polygon(coords, fill=color)
        elif element.pattern == "flowers":
            for index in range(6):
                angle = index * math.tau / 6
                x, y = place(.28 * math.cos(angle), .28 * math.sin(angle))
                ellipse(x, y, size * .18, size * .18, fill=color)
            center = size * .11
            draw.ellipse((*point(cx - center, cy - center), *point(cx + center, cy + center)),
                         fill=(0, 0, 0, 0))

    def side(length, vertical=False):
        span = max(0, length - 2 * inset)
        count = max(1, round(span / element.size_mm))

        def position(along, depth):
            return (depth, along) if vertical else (along, depth)

        if element.pattern in ("scallop", "wave"):
            points = []
            for index in range(count * 12 + 1):
                progress = index / 12
                along = inset + span * progress / count
                if along > length / 2 + unit:
                    break
                amplitude = unit * .30
                if element.pattern == "scallop":
                    depth = inset - amplitude * math.sin(math.pi * progress % math.pi)
                else:
                    depth = inset + amplitude * math.sin(math.tau * progress)
                points.append(position(along, depth))
            line(points)
        elif element.pattern == "stitch":
            for index in range(count):
                start = inset + span * index / count
                if start > length / 2 + unit:
                    break
                end = inset + span * (index + .58) / count
                line([position(start, inset), position(end, inset)])
        else:
            for index in range(1, count):
                along = inset + span * index / count
                if along > length / 2 + unit:
                    break
                motif(*position(along, inset), vertical=vertical)

    if element.pattern == "double-round":
        for offset in (max(element.stroke_mm / 2, 0), max(element.stroke_mm / 2, 0) + unit * .6):
            if offset * 2 >= min(element.w_mm, element.h_mm):
                continue
            bounds = (*point(offset, offset),
                      *point(element.w_mm - offset, element.h_mm - offset))
            radius = round(max(0, element.radius_mm - offset) * min(sx, sy))
            draw.rounded_rectangle(bounds, radius=radius, outline=color, width=pen)
    elif element.pattern == "ticket":
        left = min(element.w_mm / 2, (pen // 2) / sx) if sx else 0
        top = min(element.h_mm / 2, (pen // 2) / sy) if sy else 0
        cut = min(max(element.radius_mm, unit * .55),
                  element.w_mm / 2 - left, element.h_mm / 2 - top)
        line([(left + cut, top), (element.w_mm / 2 + unit, top)])
        line([(left, top + cut), (left, element.h_mm / 2 + unit)])
        draw.arc((*point(left - cut, top - cut), *point(left + cut, top + cut)),
                 0, 90, fill=color, width=pen)
    else:
        side(element.w_mm)
        side(element.h_mm, vertical=True)
        if element.pattern not in ("scallop", "wave", "stitch"):
            motif(inset, inset)

    # Mirroring the actual dot raster avoids one-pixel asymmetry at odd sizes.
    layer.alpha_composite(quadrant)
    if width // 2:
        layer.alpha_composite(ImageOps.mirror(quadrant.crop((0, 0, width // 2, qh))), (qw, 0))
    top = layer.crop((0, 0, width, height // 2))
    if height // 2:
        layer.alpha_composite(ImageOps.flip(top), (0, qh))
