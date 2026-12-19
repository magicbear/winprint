import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageChops, ImageOps
from pydantic import ValidationError

from server.app import create_app
from server.config import Config
from server.labels.models import Label
from server.labels.paper import printable_warnings
from server.labels.render import render_label
from server.layout import Rect, Sheet


PATTERNS = ("scallop", "dots", "stitch", "wave", "hearts", "stars",
            "flowers", "ticket", "double-round")


def frame_label(pattern="scallop", **options):
    return {
        "name": "花边", "width_mm": 50, "height_mm": 40,
        "elements": [{"id": "border", "type": "frame", "x_mm": 5, "y_mm": 5,
                      "w_mm": 40, "h_mm": 30, "pattern": pattern, **options}],
    }


@pytest.mark.parametrize("pattern", PATTERNS)
@pytest.mark.parametrize("dpi", (203, 300, 360))
@pytest.mark.parametrize(("label_width", "label_height"), ((50, 40), (100, 100)))
def test_frame_device_pixels(pattern, dpi, label_width, label_height):
    data = frame_label(pattern)
    data.update(width_mm=label_width, height_mm=label_height)
    data["elements"][0].update(w_mm=label_width - 10, h_mm=label_height - 10)
    label = Label.model_validate(data)
    image, warnings = render_label(label, dpi=(dpi, dpi))
    scale = dpi / 25.4
    width, height = round((label_width - 10) * scale), round((label_height - 10) * scale)
    x, y = round(label_width * scale / 2 - width / 2), round(label_height * scale / 2 - height / 2)
    assert warnings == []
    binary = image.convert("L").point(lambda value: 0 if value < 128 else 255)
    mask = ImageOps.invert(binary)
    bounds = mask.getbbox()
    assert bounds and x <= bounds[0] < bounds[2] <= x + width
    assert y <= bounds[1] < bounds[3] <= y + height
    frame = binary.crop((x, y, x + width, y + height))
    assert ImageChops.difference(frame, ImageOps.mirror(frame)).getbbox() is None
    assert ImageChops.difference(frame, ImageOps.flip(frame)).getbbox() is None
    margin = round(7 * scale)
    for region in ((0, 0, margin, margin), (width - margin, 0, width, margin),
                   (0, height - margin, margin, height), (width - margin, height - margin, width, height)):
        assert frame.crop(region).getextrema()[0] == 0
    assert frame.getpixel((width // 2, height // 2)) == 255


def test_frame_validation_openapi_and_render(tmp_path):
    valid = Label.model_validate(frame_label())
    frame = valid.elements[0]
    assert (frame.size_mm, frame.stroke_mm, frame.radius_mm, frame.color) == (3, .4, 0, "#000000")
    for options in ({"pattern": "invalid"}, {"size_mm": 1.99}, {"size_mm": 8.01},
                    {"stroke_mm": -1}, {"radius_mm": -1}, {"color": "black"}, {"rotate": 45}):
        data = frame_label()
        data["elements"][0].update(options)
        with pytest.raises(ValidationError):
            Label.model_validate(data)
    with TestClient(create_app(Config(upload_dir=tmp_path, backend="mock"))) as client:
        schema = client.get("/openapi.json").json()["components"]["schemas"]
        assert schema["Frame"]["properties"]["pattern"]["enum"] == list(PATTERNS) + ["hazard", "chevron"]
        assert schema["Label"]["properties"]["elements"]["items"]["discriminator"]["mapping"]["frame"]
        response = client.post("/api/labels/render", json={"label": frame_label("flowers")})
        assert response.status_code == 200
        assert Image.open(io.BytesIO(response.content)).convert("L").getextrema() == (0, 255)
        printed = client.post("/api/v1/labels/print", json={
            "printer": "Mock Mono", "label": frame_label("flowers")})
        assert printed.status_code == 200, printed.text
        output = next((tmp_path / "out" / printed.json()["job_ids"][0]).glob("*.png"))
        with Image.open(output) as image:
            assert image.convert("L").getextrema() == (0, 255)


def test_frame_rotation_and_printable_bounds():
    model = Label.model_validate(frame_label("hearts", rotate=90))
    sheet = Sheet(50, 40, Rect(11, 0, 39, 40))
    assert printable_warnings(model, sheet) == [
        ("frame", "元素“border”超出打印机可打印区域，将被裁切")]
    image, _ = render_label(model, dpi=(203, 300))
    assert image.getbbox()
    assert image.convert("L").getextrema() == (0, 255)


@pytest.mark.parametrize("pattern", PATTERNS)
def test_frame_rotation_and_preview_match_device(pattern):
    normal = Label.model_validate(frame_label(pattern))
    rotated = Label.model_validate(frame_label(pattern, rotate=90))
    preview, _ = render_label(normal, scale=10)
    device, _ = render_label(normal, dpi=(254, 254))
    assert ImageChops.difference(preview, device).getbbox() is None
    result, _ = render_label(rotated, dpi=(254, 254))
    expected = preview.crop((50, 50, 450, 350)).rotate(-90, expand=True)
    assert ImageChops.difference(result.crop((100, 0, 400, 400)), expected).getbbox() is None


def test_frame_very_small_box_and_stroke():
    model = Label.model_validate(frame_label("double-round", w_mm=.1, h_mm=.1, stroke_mm=0))
    image, _ = render_label(model, dpi=(203, 203))
    assert image.convert("L").getextrema() == (0, 255)
