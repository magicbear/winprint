import hashlib
import re
from pathlib import Path
from typing import get_args

import pytest
from fastapi.testclient import TestClient
from PIL import ImageChops, ImageOps
from pydantic import ValidationError

from server.app import create_app
from server.config import Config
from server.labels.icon import _symbol
from server.labels.models import Icon, Label
from server.labels.paper import printable_warnings
from server.labels.render import render_label
from server.layout import Rect, Sheet


NAMES = get_args(Icon.model_fields["name"].annotation)
ICONS = Path(__file__).resolve().parents[1] / "server" / "labels" / "icons"


def label_for(element):
    return Label.model_validate({
        "name": "安全标志", "width_mm": 40, "height_mm": 40,
        "elements": [{"id": "mark", "x_mm": 5, "y_mm": 5,
                      "w_mm": 30, "h_mm": 30, **element}],
    })


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("dpi", (203, 300, 360))
def test_icons_at_device_resolution(name, dpi):
    label = label_for({"type": "icon", "name": name})
    image, warnings = render_label(label, dpi=(dpi, dpi))
    assert not warnings
    ink = ImageOps.invert(image.convert("L").point(lambda x: 0 if x < 128 else 255))
    bounds = ink.getbbox()
    offset = round(5 * dpi / 25.4)
    size = round(30 * dpi / 25.4)
    x = round(20 * dpi / 25.4 - size / 2)
    assert bounds and x <= bounds[0] < bounds[2] <= x + size
    assert x <= bounds[1] < bounds[3] <= x + size
    assert offset > 0
    ratio = sum(ink.histogram()[1:]) / (size * size)
    assert .001 < ratio < .9


@pytest.mark.parametrize("pattern", ("hazard", "chevron"))
@pytest.mark.parametrize("dpi", (203, 300, 360))
def test_warning_frames_at_device_resolution(pattern, dpi):
    label = label_for({"type": "frame", "pattern": pattern, "size_mm": 3})
    image, warnings = render_label(label, dpi=(dpi, dpi))
    assert not warnings
    ink = ImageOps.invert(image.convert("L").point(lambda x: 0 if x < 128 else 255))
    bounds = ink.getbbox()
    size = round(30 * dpi / 25.4)
    start = round(20 * dpi / 25.4 - size / 2)
    assert bounds and start <= bounds[0] < bounds[2] <= start + size
    assert start <= bounds[1] < bounds[3] <= start + size
    assert .001 < sum(ink.histogram()[1:]) / (size * size) < .7
    assert image.getpixel((image.width // 2, image.height // 2)) == (255, 255, 255)


def test_frame_colors_and_full_band():
    element = {"type": "frame", "pattern": "hazard", "size_mm": 8,
               "w_mm": 15, "h_mm": 10, "color": "#000000", "color2": "#ff0000"}
    image, _ = render_label(label_for(element), scale=10)
    colors = image.getcolors(image.width * image.height)
    assert colors and (255, 0, 0) in {color for _, color in colors}
    assert image.getpixel((125, 100)) in ((255, 0, 0), (0, 0, 0))


@pytest.mark.parametrize(("width", "height", "unit"), [(15, 10, 5), (10.1, 15, 8)])
def test_full_hazard_band_has_no_unpainted_center(width, height, unit):
    label = label_for({"type": "frame", "pattern": "hazard", "size_mm": unit,
                       "w_mm": width, "h_mm": height, "color2": "#ff0000"})
    scale = 7.5
    image, _ = render_label(label, scale=scale)
    w, h = round(width * scale), round(height * scale)
    left = round((5 + width / 2) * scale - w / 2)
    top = round((5 + height / 2) * scale - h / 2)
    colors = {color for _, color in image.crop((left, top, left + w, top + h)).getcolors(w * h)}
    assert colors == {(0, 0, 0), (255, 0, 0)}


def test_prohibit_overlay_is_transparent_and_slants_downward():
    fish = {"id": "fish", "type": "icon", "name": "fish", "x_mm": 5, "y_mm": 5,
            "w_mm": 30, "h_mm": 30}
    prohibit = {**fish, "id": "prohibit", "name": "prohibit", "color": "#ff0000"}
    label = Label.model_validate({"name": "禁止钓鱼", "width_mm": 40, "height_mm": 40,
                                  "elements": [fish]})
    before, _ = render_label(label, scale=10)
    label = label.model_validate({**label.model_dump(), "elements": [fish, prohibit]})
    after, _ = render_label(label, scale=10)
    assert after.getpixel((160, 160)) == (255, 0, 0)
    assert after.getpixel((160, 240)) == before.getpixel((160, 240))
    assert after.getpixel((160, 240)) != (255, 0, 0)
    assert sum(1 for y in range(50, 350) for x in range(50, 350)
               if before.getpixel((x, y)) == after.getpixel((x, y)) == (0, 0, 0)) > 100


def test_ghs_color_rotation_and_bounds():
    element = {"type": "icon", "name": "ghs07", "color": "#ff0000"}
    image, _ = render_label(label_for(element), dpi=(203, 203))
    assert any(r > 200 and g < 40 and b < 40
               for _, (r, g, b) in image.getcolors(image.width * image.height))
    black, _ = render_label(label_for({**element, "color": "#000000"}), dpi=(203, 203))
    assert not any(r > 200 and g < 40 and b < 40
                   for _, (r, g, b) in black.getcolors(black.width * black.height))
    rotated = label_for({**element, "rotate": 90})
    assert printable_warnings(rotated, Sheet(40, 40, Rect(10, 0, 30, 40))) == [
        ("icon", "元素“mark”超出打印机可打印区域，将被裁切")]
    result, _ = render_label(rotated, scale=10)
    expected, _ = render_label(label_for(element), scale=10)
    assert ImageChops.difference(result, expected.rotate(-90)).getbbox() is None


@pytest.mark.parametrize("name", ("warning", "fire", "prohibit", "no-touch", "ghs07", "dg-3"))
def test_reverse_icons_are_visible(name):
    label = label_for({"type": "icon", "name": name, "fill": "#000000"})
    image, _ = render_label(label, scale=10)
    crop = image.crop((50, 50, 350, 350)).convert("L")
    dark = crop.histogram()[0]
    light = crop.histogram()[255]
    assert dark > 100 and light > 100


def test_icon_physical_aspect_ratio_with_unequal_dpi():
    label = label_for({"type": "icon", "name": "prohibit", "w_mm": 30, "h_mm": 20})
    image, _ = render_label(label, dpi=(203, 300))
    bounds = ImageOps.invert(image.convert("L").point(lambda x: 0 if x < 128 else 255)).getbbox()
    assert bounds
    physical_width = (bounds[2] - bounds[0]) * 25.4 / 203
    physical_height = (bounds[3] - bounds[1]) * 25.4 / 300
    assert physical_width == pytest.approx(physical_height, abs=.2)


def test_dog_silhouette_has_separate_legs():
    alpha = _symbol("dog", "#000000", None).getchannel("A")
    row = [alpha.getpixel((x, 375)) > 0 for x in range(alpha.width)]
    assert sum(value and (i == 0 or not row[i - 1]) for i, value in enumerate(row)) >= 4


def test_cargo_captions_clear_of_art_and_border():
    alpha = _symbol("cargo-aircraft-only", "#000000", None).getchannel("A")
    assert alpha.crop((60, 111, 452, 126)).getbbox() is None
    assert alpha.crop((60, 399, 452, 405)).getbbox() is None
    assert alpha.crop((200, 405, 312, 433)).getbbox() is not None
    assert alpha.crop((60, 433, 452, 442)).getbbox() is None


def test_icon_validation_openapi_and_assets(tmp_path):
    with pytest.raises(ValidationError):
        label_for({"type": "icon", "name": "../invalid"})
    with TestClient(create_app(Config(upload_dir=tmp_path, backend="mock"))) as client:
        schema = client.get("/openapi.json").json()["components"]["schemas"]
        assert schema["Label"]["properties"]["elements"]["items"]["discriminator"]["mapping"]["icon"]
        assert set(schema["Icon"]["properties"]["name"]["enum"]) == set(NAMES)
        response = client.post("/api/labels/render", json={
            "label": label_for({"type": "icon", "name": "ghs06"}).model_dump()})
        assert response.status_code == 200
    entries = re.findall(r"^\| ([\w.\\-]+\.png) \|.*\| ([0-9a-f]{64}) \|$",
                         (ICONS / "README.md").read_text(), re.MULTILINE)
    assert {name for name, _ in entries} == {path.name for path in ICONS.glob("*.png")}
    assert len(entries) == 15
    for name, expected in entries:
        assert hashlib.sha256((ICONS / name).read_bytes()).hexdigest() == expected
