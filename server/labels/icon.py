"""Font-independent safety symbols and licensed raster pictograms."""

from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageOps


_ASSETS = Path(__file__).with_name("icons")


def _asset(name, color, fill):
    with Image.open(_ASSETS / f"{name}.png") as source:
        image = source.convert("RGBA")
    r, g, b, alpha = image.split()
    red = ImageChops.subtract(r, ImageChops.lighter(g, b))
    replacement = Image.new("RGBA", image.size, color)
    replacement.putalpha(alpha)
    image = Image.composite(replacement, image, red)
    if fill and fill.lower() == color.lower() == "#000000":
        image = ImageOps.invert(image.convert("RGB")).convert("RGBA")
        image.putalpha(alpha)
        return image
    if fill:
        # Preserve the white knockouts within colored transport symbols.
        white = ImageChops.darker(ImageChops.darker(r, g), b).point(
            lambda value: max(0, min(255, (value - 220) * 8)))
        background = Image.new("RGBA", image.size, fill)
        background.putalpha(alpha)
        image = Image.composite(background, image, white)
    return image


def _symbol(name, color, fill):
    image = Image.new("RGBA", (512, 512))
    d = ImageDraw.Draw(image)
    ink = "#ffffff" if fill and fill.lower() == color.lower() else color
    width = 20
    if fill and ink == "#ffffff" and name not in ("warning", "electric", "hot", "exclamation", "info"):
        d.rectangle((0, 0, 511, 511), fill=fill)

    def line(points, color=ink, w=width):
        d.line(points, fill=color, width=w, joint="curve")

    def circle(box, *, bg=None, outline=ink, w=width):
        d.ellipse(box, fill=bg, outline=outline, width=w)

    def rect(box, *, bg=None, outline=ink, w=width):
        d.rectangle(box, fill=bg, outline=outline, width=w)

    def flame():
        def curve(start, controls):
            points = [start]
            for a, b, end in controls:
                p = points[-1]
                for step in range(1, 21):
                    t = step / 20
                    u = 1 - t
                    points.append((round(u**3*p[0] + 3*u*u*t*a[0] + 3*u*t*t*b[0] + t**3*end[0]),
                                   round(u**3*p[1] + 3*u*u*t*a[1] + 3*u*t*t*b[1] + t**3*end[1])))
            return points

        d.polygon(curve((256, 460), [
            ((114, 462), (82, 346), (116, 275)),
            ((128, 246), (145, 221), (149, 181)),
            ((178, 205), (182, 232), (185, 249)),
            ((190, 176), (255, 115), (244, 38)),
            ((311, 100), (338, 172), (311, 239)),
            ((337, 219), (357, 195), (362, 164)),
            ((443, 247), (443, 326), (414, 384)),
            ((389, 435), (340, 460), (256, 460)),
        ]), fill=ink)
        d.polygon(curve((258, 426), [
            ((204, 426), (191, 381), (214, 346)),
            ((225, 327), (246, 309), (247, 273)),
            ((272, 298), (280, 317), (277, 335)),
            ((293, 323), (303, 309), (305, 294)),
            ((343, 363), (322, 426), (258, 426)),
        ]), fill=fill or (0, 0, 0, 0))

    def hand():
        line([(138, 281), (138, 174), (155, 158), (172, 174), (172, 259),
              (172, 105), (188, 88), (205, 105), (205, 242),
              (205, 78), (222, 61), (239, 78), (239, 242),
              (239, 115), (255, 99), (272, 115), (272, 264),
              (306, 226), (326, 225), (333, 244), (294, 335),
              (269, 371), (263, 429), (172, 429), (165, 365),
              (119, 310), (120, 287), (138, 281)])

    if name in ("warning", "electric", "hot"):
        d.polygon([(256, 28), (485, 455), (27, 455)], fill=fill,
                  outline=color, width=width)
        if name == "warning":
            d.rounded_rectangle((241, 150, 271, 319), radius=13, fill=ink)
            circle((239, 345, 273, 379), bg=ink)
        elif name == "electric":
            d.polygon([(275, 117), (193, 277), (246, 277), (223, 373),
                       (323, 224), (270, 224)], fill=ink)
        else:
            for x in (194, 256, 318):
                line([(x, 328), (x - 16, 300), (x + 12, 265), (x, 225), (x + 13, 190)])
            line([(177, 352), (335, 352)])
    elif name in ("exclamation", "info"):
        circle((35, 35, 477, 477), bg=fill, outline=color)
        if name == "exclamation":
            d.rounded_rectangle((239, 120, 273, 302), radius=15, fill=ink)
            circle((237, 334, 275, 372), bg=ink)
        else:
            circle((238, 120, 274, 156), bg=ink)
            line([(226, 209), (258, 209), (258, 366), (222, 366), (295, 366)])
    elif name == "prohibit":
        circle((35, 35, 477, 477), bg=fill, outline=ink, w=28)
        line([(99, 99), (413, 413)], ink, 28)
    elif name in ("hand", "no-touch"):
        hand()
        if name == "no-touch":
            circle((35, 35, 477, 477), outline=ink, w=25)
            line([(99, 99), (413, 413)], ink, 25)
    elif name == "handle-with-care":
        rect((166, 90, 346, 283), bg=fill)
        line([(65, 244), (105, 267), (149, 286), (207, 286),
              (220, 296), (214, 308), (165, 310), (216, 328), (256, 352),
              (296, 328), (347, 310), (298, 308), (292, 296), (305, 286),
              (363, 286), (407, 267), (447, 244)])
        line([(65, 244), (57, 275), (91, 346), (151, 391), (226, 416)])
        line([(447, 244), (455, 275), (421, 346), (361, 391), (286, 416)])
    elif name == "fire":
        flame()
    elif name == "fragile":
        line([(151, 83), (168, 237), (207, 284), (256, 299), (305, 284),
              (344, 237), (361, 83), (151, 83)])
        line([(266, 83), (240, 139), (274, 164), (241, 220), (265, 242)], w=14)
        line([(256, 299), (256, 411), (192, 430), (320, 430)])
    elif name == "this-way-up":
        for x in (165, 347):
            d.polygon([(x, 55), (x - 66, 160), (x - 30, 160),
                       (x - 30, 380), (x + 30, 380), (x + 30, 160),
                       (x + 66, 160)], fill=ink)
        line([(75, 430), (437, 430)])
    elif name == "keep-dry":
        d.pieslice((45, 80, 467, 462), 180, 360, fill=fill, outline=ink, width=width)
        line([(45, 271), (467, 271)])
        line([(256, 272), (256, 395), (242, 426), (213, 426), (198, 407)])
        for x in (105, 181, 257, 333, 409):
            line([(x, 28), (x - 12, 54)], w=12)
    elif name == "fish":
        d.polygon([(102, 251), (143, 206), (197, 180), (262, 176),
                   (320, 196), (362, 228), (380, 250), (362, 271),
                   (320, 305), (262, 325), (197, 321), (143, 295)],
                  outline=ink, width=width)
        line([(103, 250), (40, 189), (44, 311), (103, 250)])
        line([(174, 191), (204, 146), (256, 176)])
        line([(190, 322), (219, 355), (261, 325)])
        d.arc((259, 203, 315, 296), 270, 90, fill=ink, width=12)
        circle((323, 225, 339, 241), bg=ink)
        for x in (174, 208, 242):
            d.arc((x, 225, x + 24, 268), 270, 90, fill=ink, width=8)
        line([(410, 51), (410, 269), (398, 293), (374, 293), (366, 276)], w=14)
    elif name == "cigarette":
        rect((46, 238, 466, 308))
        line([(340, 238), (340, 308)], w=12)
        line([(375, 202), (356, 167), (378, 136), (365, 101)], w=12)
        line([(424, 202), (406, 167), (428, 136), (415, 101)], w=12)
    elif name == "camera":
        rect((58, 158, 454, 399), bg=fill)
        rect((125, 121, 205, 158))
        circle((180, 196, 335, 351))
    elif name == "food":
        d.arc((42, 149, 246, 305), 180, 360, fill=ink, width=width)
        line([(42, 227), (246, 227)])
        for x in (104, 143, 182):
            line([(x, 192), (x + 10, 186)], w=8)
        line([(48, 251), (240, 251)])
        line([(48, 276), (240, 276)])
        d.rounded_rectangle((47, 295, 241, 349), radius=20, outline=ink, width=width)
        line([(286, 191), (306, 366), (420, 366), (440, 191)])
        rect((276, 169, 450, 198))
        line([(363, 169), (378, 113), (417, 102)], w=14)
    elif name == "dog":
        line([(126, 238), (90, 220), (69, 192), (61, 163)], w=25)
        d.ellipse((105, 202, 350, 324), fill=ink)
        d.polygon([(308, 250), (325, 203), (358, 184), (390, 211),
                   (357, 283)], fill=ink)
        d.ellipse((338, 158, 419, 226), fill=ink)
        d.polygon([(393, 192), (453, 195), (463, 215), (410, 230)], fill=ink)
        d.polygon([(346, 165), (363, 159), (381, 197), (366, 240), (348, 222)], fill=ink)
        for leg in (((128, 283), (161, 291), (153, 387), (122, 387)),
                    ((174, 286), (202, 294), (207, 387), (178, 387)),
                    ((268, 291), (297, 286), (292, 387), (264, 387)),
                    ((313, 282), (342, 277), (351, 387), (321, 387))):
            d.polygon(leg, fill=ink)
        d.line([(354, 185), (366, 207), (360, 225)], fill=fill or (0, 0, 0, 0), width=7)
        d.ellipse((398, 182, 409, 193), fill=fill or (0, 0, 0, 0))
    elif name == "walk":
        circle((221, 55, 291, 125), bg=ink)
        line([(252, 144), (225, 251), (185, 321), (150, 418)], w=36)
        line([(225, 251), (295, 315), (342, 416)], w=36)
        line([(244, 166), (182, 203), (130, 199)], w=28)
        line([(250, 168), (300, 221), (355, 232)], w=28)
    elif name in ("no-stack", "no-trample"):
        rect((110, 285, 402, 431))
        if name == "no-stack":
            rect((145, 90, 368, 231))
        else:
            d.polygon([(155, 115), (222, 91), (269, 165), (342, 184),
                       (360, 232), (230, 235), (171, 209)], fill=ink)
        line([(76, 80), (436, 440)], color, 25)
    elif name == "lithium-battery":
        for x, y, w, h in ((67, 214, 86, 202), (180, 171, 90, 245)):
            d.rounded_rectangle((x, y, x + w, y + h), radius=8, fill=fill, outline=ink, width=15)
            rect((x + w // 3, y - 15, x + 2 * w // 3, y), bg=ink, w=1)
            line([(x + 23, y + 34), (x + w - 23, y + 34)], w=10)
            line([(x + w // 2, y + 20), (x + w // 2, y + 48)], w=10)
        line([(305, 263), (305, 416), (428, 416), (428, 263),
              (400, 263), (387, 277), (372, 263), (353, 277),
              (337, 263), (305, 263)], w=15)
        line([(363, 294), (344, 334), (368, 334), (354, 373), (392, 319), (371, 319)], w=10)
        d.polygon([(369, 244), (344, 225), (339, 201), (348, 175), (355, 190),
                   (369, 164), (374, 132), (391, 153), (399, 181),
                   (410, 167), (419, 193), (414, 222), (399, 240)], fill=ink)
        d.polygon([(373, 232), (366, 218), (370, 204), (381, 188),
                   (383, 205), (392, 198), (398, 216), (394, 232)],
                  fill=fill or (0, 0, 0, 0))
    elif name == "cargo-aircraft-only":
        rect((35, 50, 477, 462), bg=fill, outline=color)
        glyphs = {
            "A": ("01110", "10001", "10001", "11111", "10001", "10001", "10001"),
            "C": ("01111", "10000", "10000", "10000", "10000", "10000", "01111"),
            "F": ("11111", "10000", "10000", "11110", "10000", "10000", "10000"),
            "G": ("01111", "10000", "10000", "10111", "10001", "10001", "01111"),
            "I": ("11111", "00100", "00100", "00100", "00100", "00100", "11111"),
            "L": ("10000", "10000", "10000", "10000", "10000", "10000", "11111"),
            "N": ("10001", "11001", "11001", "10101", "10011", "10011", "10001"),
            "O": ("01110", "10001", "10001", "10001", "10001", "10001", "01110"),
            "R": ("11110", "10001", "10001", "11110", "10100", "10010", "10001"),
            "T": ("11111", "00100", "00100", "00100", "00100", "00100", "00100"),
            "Y": ("10001", "10001", "01010", "00100", "00100", "00100", "00100"),
            " ": ("00000",) * 7,
        }

        def caption(text, y, dot):
            x = (512 - len(text) * 6 * dot) // 2
            for char in text:
                for row, pixels in enumerate(glyphs[char]):
                    for column, value in enumerate(pixels):
                        if value == "1":
                            d.rectangle((x + column * dot, y + row * dot,
                                         x + (column + 1) * dot - 1, y + (row + 1) * dot - 1), fill=ink)
                x += 6 * dot

        caption("CARGO AIRCRAFT", 82, 4)
        d.polygon([(68, 202), (206, 191), (247, 127), (276, 127),
                   (268, 185), (389, 173), (437, 186), (392, 206),
                   (270, 220), (277, 256), (254, 256), (219, 227),
                   (78, 239)], fill=ink)
        line([(110, 375), (110, 314), (131, 286), (186, 286),
              (210, 316), (210, 375), (110, 375)], w=14)
        line([(131, 313), (190, 313), (190, 337), (131, 337), (131, 313)], w=10)
        circle((117, 364, 151, 398), bg=ink, w=1)
        circle((179, 364, 213, 398), bg=ink, w=1)
        line([(224, 276), (224, 378), (374, 378)], w=14)
        rect((256, 302, 345, 370), w=12)
        line([(300, 302), (300, 327)], w=8)
        caption("ONLY", 405, 4)
    return image


def draw_icon(layer, element, scale_x, scale_y):
    name = element.name
    image = (_asset(name, element.color, element.fill)
             if name.startswith(("ghs", "dg-"))
             else _symbol(name, element.color, element.fill))
    if element.fill is None and name in ("fish", "cigarette", "dog", "food", "camera", "hand", "walk"):
        symbol = image.resize((348, 348), Image.Resampling.LANCZOS)
        image = Image.new("RGBA", (512, 512))
        image.alpha_composite(symbol, (82, 82))
    aspect = image.width / image.height
    physical_width = min(element.w_mm, element.h_mm * aspect)
    physical_height = physical_width / aspect
    size = (max(1, min(layer.width, round(physical_width * scale_x))),
            max(1, min(layer.height, round(physical_height * scale_y))))
    image = image.resize(size, Image.Resampling.LANCZOS)
    if element.color.lower() == "#000000" and element.fill in (None, "#ffffff", "#FFFFFF"):
        alpha = image.getchannel("A")
        gray = ImageOps.grayscale(image).point(lambda value: 0 if value < 128 else 255)
        image = Image.merge("RGBA", (gray, gray, gray, alpha))
    layer.alpha_composite(image, ((layer.width - size[0]) // 2, (layer.height - size[1]) // 2))
