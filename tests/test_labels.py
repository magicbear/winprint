import base64
import io
import json
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pydantic import ValidationError

from server.app import create_app
from server.backends.mock import COLOR_NAME, MONO_NAME, VIRTUAL_NAME
from server.config import Config
from server.labels.models import Label
from server.labels.paper import match_paper
from server.labels.render import render_label
from server.driver_ui.presets import PresetStore


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(Config(upload_dir=tmp_path, backend="mock"))) as client:
        yield client


def label(*elements, **kwargs):
    return {"version": 1, "name": "测试标签", "width_mm": 50, "height_mm": 30,
            "dpi": 300, "background": "#ffffff", "elements": list(elements), **kwargs}


def box(identifier, kind, x=1, y=1, w=10, h=10, **kwargs):
    return {"id": identifier, "type": kind, "x_mm": x, "y_mm": y,
            "w_mm": w, "h_mm": h, **kwargs}


def image_bytes(color="red"):
    out = io.BytesIO()
    Image.new("RGB", (20, 10), color).save(out, "PNG")
    return out.getvalue()


def test_model_validation_and_variables(client):
    element = box("t", "text", w=46, h=25, text="{{name}} / {{missing}} / {{missing}}",
                  shrink_to_fit=True)
    template = label(element)
    for bad in (label({**element, "rotate": 45}),
                label(element, element), label({**element, "type": "unknown"}),
                label(element, width_mm=-1), label(element, width_mm="50"),
                label({**element, "unexpected": True})):
        with pytest.raises(ValidationError):
            Label.model_validate(bad)
    response = client.post("/api/labels/render", json={"label": template, "variables": {"name": "商品"}})
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert json.loads(unquote(response.headers["x-label-warnings"])) == ["未提供变量：missing"]
    with Image.open(io.BytesIO(response.content)) as image:
        assert image.size == (400, 240)
    model = Label.model_validate(template)
    rendered, warnings = render_label(model, {"name": "商品", "missing": "ok"}, scale=8)
    with rendered:
        assert not warnings and rendered.getbbox()


def test_elements_and_rotation_pixels(client):
    uri = "data:image/png;base64," + base64.b64encode(image_bytes()).decode()
    elements = [
        box("rect", "rect", x=1, y=1, w=8, h=4, fill="#ff0000", stroke_mm=0, rotate=90),
        {"id": "line", "type": "line", "x_mm": 1, "y_mm": 9, "x2_mm": 9, "y2_mm": 9,
         "stroke_mm": 0.5, "stroke": "#0000ff"},
        box("image", "image", x=12, y=1, w=8, h=8, src=uri, fit="contain"),
        box("text", "text", x=22, y=1, w=25, h=8, text="Hello 你好", font_size_pt=16,
            bold=True, italic=True, shrink_to_fit=True, align="center", valign="middle"),
        box("barcode", "barcode", x=1, y=12, w=24, h=12,
            symbology="code128", data="123456", show_text=False),
        box("qr", "qrcode", x=30, y=12, w=14, h=14, data="hello", ecc="M"),
    ]
    response = client.post("/api/labels/render", json={"label": label(*elements), "scale": 10})
    assert response.status_code == 200, response.text
    with Image.open(io.BytesIO(response.content)).convert("RGB") as image:
        assert image.size == (500, 300)
        assert image.getpixel((50, 0)) == (255, 0, 0)
        assert image.getpixel((15, 15)) == (255, 255, 255)
        assert image.getpixel((50, 90)) == (0, 0, 255)
        assert image.getpixel((160, 50)) == (255, 0, 0)
        for area in [(220, 10, 470, 90), (10, 120, 250, 240), (300, 120, 440, 260)]:
            crop = image.crop(area).convert("L")
            assert crop.getextrema()[0] < 30 and crop.getextrema()[1] == 255
        # A QR finder pattern has black corners, a white ring, and a black center.
        qr = image.crop((300, 120, 440, 260))
        assert qr.getpixel((0, 0)) == (255, 255, 255)
        assert qr.getpixel((29, 29)) == (0, 0, 0)
        assert qr.getpixel((33, 33)) == (255, 255, 255)
        assert qr.getpixel((37, 37)) == (0, 0, 0)


@pytest.mark.parametrize(("symbology", "data"), [
    ("code128", "ABC123"), ("ean13", "123456789012"), ("ean8", "1234567"),
    ("upca", "12345678901"), ("code39", "ABC123"), ("itf", "123456"),
])
def test_barcode_types(symbology, data):
    model = Label.model_validate(label(box("b", "barcode", w=40, h=10,
                                           symbology=symbology, data=data, show_text=False)))
    image, _ = render_label(model, scale=8)
    with image:
        assert image.convert("L").getextrema()[0] == 0


def test_invalid_barcode_and_missing_variables(client):
    element = box("barcode", "barcode", w=40, h=10, symbology="ean13",
                  data="1234567890129")
    response = client.post("/api/labels/render", json={"label": label(element)})
    assert response.status_code == 400 and "校验位" in response.json()["detail"]
    element["data"] = "{{sku}}"
    response = client.post("/api/labels/render", json={"label": label(element)})
    assert response.status_code == 200
    warnings = json.loads(unquote(response.headers["x-label-warnings"]))
    assert warnings == ["未提供变量：sku", "条码“barcode”缺少变量，未生成条码"]


def test_image_file_id_and_fit(client):
    uploaded = client.post("/api/files", files={"file": ("red.png", image_bytes(), "image/png")}).json()
    template = label(box("image", "image", x=1, y=1, w=10, h=10, src=uploaded["file_id"], fit="contain"))
    response = client.post("/api/labels/render", json={"label": template, "scale": 10})
    assert response.status_code == 200
    with Image.open(io.BytesIO(response.content)).convert("RGB") as image:
        assert image.getpixel((60, 20)) == (255, 255, 255)
        assert image.getpixel((60, 60)) == (255, 0, 0)
    template["elements"][0]["src"] = "f_00000000000000000000000000000000"
    assert client.post("/api/labels/render", json={"label": template}).status_code == 404


def test_size_matching_and_templates(client, tmp_path):
    papers = [{"id": 3, "width_mm": 50, "height_mm": 30}]
    assert match_paper(50.5, 29.5, papers)["id"] == 3
    assert match_paper(30, 50, papers)["id"] == 3
    assert match_paper(50.51, 30, papers) is None
    sizes = client.get(f"/api/printers/{COLOR_NAME}/label-sizes").json()
    assert any(p["id"] == 118 for p in sizes)
    assert any(p.get("custom") for p in sizes)
    assert client.get(f"/api/printers/{VIRTUAL_NAME}/label-sizes").status_code == 404
    template = label(box("t", "text", text="Hello"))
    identifier = client.post("/api/labels/templates", json=template).json()["id"]
    assert (tmp_path / "labels" / f"{identifier}.json").is_file()
    assert client.get(f"/api/labels/templates/{identifier}").json()["name"] == "测试标签"
    assert client.get("/api/labels/templates").json()[0]["id"] == identifier
    template["name"] = "新名称"
    assert client.put(f"/api/labels/templates/{identifier}", json=template).status_code == 200
    assert client.get(f"/api/labels/templates/{identifier}").json()["name"] == "新名称"
    assert client.delete(f"/api/labels/templates/{identifier}").status_code == 200
    assert client.get(f"/api/labels/templates/{identifier}").status_code == 404
    assert client.put(f"/api/labels/templates/{identifier}", json=template).status_code == 404


def test_batch_print_pipeline_and_render_index(client, tmp_path):
    template = label(box("t", "text", x=5, y=5, w=40, h=10, text="{{name}}",
                         font_size_pt=18, shrink_to_fit=True))
    payload = {"printer": MONO_NAME, "label": template,
               "records": [{"name": "AAAA"}, {"name": "BBBB"}, {"name": "CCCC"}],
               "copies": 2,
               "settings": {"collate": False,
                            "advanced": {"seagull.driver.printer.tsc:JobDarknessLevel": 5}}}
    response = client.post("/api/v1/labels/print", json=payload)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["records"] == 3 and result["sheets"] == 6
    assert result["warnings"] == []
    job_id, = result["job_ids"]
    files = sorted((tmp_path / "out" / job_id).glob("*.png"))
    assert len(files) == 6
    outputs = []
    for file in files:
        with Image.open(file) as image:
            assert image.size == (round(50 * 300 / 25.4), round(30 * 300 / 25.4))
            assert image.convert("L").getextrema()[0] < 50
            outputs.append(image.tobytes())
    assert len(set(outputs[:3])) == 3
    assert outputs[:3] == outputs[3:]
    for index, record in enumerate(payload["records"]):
        single = client.post("/api/v1/labels/print", json={**payload, "records": [record], "copies": 1})
        assert single.status_code == 200
        single_id, = single.json()["job_ids"]
        with Image.open(tmp_path / "out" / single_id / "000001.png") as image:
            assert outputs[index] == image.tobytes()
    job = client.get(f"/api/v1/jobs/{job_id}").json()
    assert job["pages"] == 6 and job["status"] == "done"
    assert next(j for j in client.get("/api/jobs").json() if j["job_id"] == job_id)["pages"] == 6
    assert client.delete(f"/api/v1/jobs/{job_id}").status_code == 409
    first = client.post("/api/v1/labels/render?index=0", json=payload)
    second = client.post("/api/v1/labels/render?index=1", json=payload)
    assert first.status_code == second.status_code == 200 and first.content != second.content
    assert client.post("/api/v1/labels/render?index=3", json=payload).status_code == 400
    payload["records"] = [{"name": "ok"}, {}]
    payload["label"]["elements"][0]["text"] = "{{name}} {{missing}}"
    response = client.post("/api/v1/labels/print", json=payload)
    assert response.status_code == 200
    assert response.json()["warnings"] == ["未提供变量：missing", "未提供变量：name"]


def test_batch_preflight_and_preset(client, tmp_path, monkeypatch):
    from server.backends.mock import MockBackend

    observations = []
    original = MockBackend.print_document

    def observe(self, printer, settings, document, pages, job_id, file_name):
        observations.append((settings.paper_id, settings.custom_size_mm, settings.fit,
                             settings._driver_preset, settings.advanced))
        return original(self, printer, settings, document, pages, job_id, file_name)

    monkeypatch.setattr(MockBackend, "print_document", observe)
    preset = PresetStore(tmp_path / "presets").create(
        COLOR_NAME, "mock-driver-v1", "预设", b"mock-preset")["id"]
    barcode = box("b", "barcode", w=40, h=32, symbology="ean13", data="{{sku}}")
    template = label(barcode, width_mm=101.6, height_mm=152.4, dpi=150)
    payload = {"printer": COLOR_NAME, "label": template,
               "records": [{"sku": "123456789012"}, {"sku": "invalid"}],
               "settings": {"preset_id": preset, "dpi": 300,
                            "advanced": {"psk:PageBorderless": True}}}
    assert client.post("/api/v1/labels/print", json=payload).status_code == 400
    assert observations == []
    payload["records"] = [payload["records"][0]]
    response = client.post("/api/v1/labels/print", json=payload)
    assert response.status_code == 200, response.text
    assert observations == [(118, None, "actual", b"mock-preset", {"psk:PageBorderless": True})]
    payload["settings"]["preset_id"] = "0" * 32
    assert client.post("/api/v1/labels/print", json=payload).status_code == 404


def test_api_token_print_upload_and_openapi(tmp_path):
    config = Config(upload_dir=tmp_path, backend="mock", password="web密码", api_token="secret")
    with TestClient(create_app(config)) as client:
        assert client.get("/api/v1/printers").status_code == 401
        assert client.get("/api/v1/printers", headers={"Authorization": "Bearer bad"}).status_code == 401
        headers = {"Authorization": "Bearer secret"}
        response = client.get("/api/v1/printers", headers=headers)
        assert response.status_code == 200 and all(p["kind"] in ("label", "document") for p in response.json())
        assert client.get("/api/printers", headers=headers).status_code == 401
        assert client.post("/api/login", json={"password": "web密码"}).status_code == 200
        assert client.get("/api/printers").status_code == 200
        internal = client.post("/api/labels/print", json={
            "printer": COLOR_NAME, "label": label(box("t", "text", text="测试"))})
        assert internal.status_code == 200, internal.text
        assert internal.json()["records"] == 1 and internal.json()["sheets"] == 1
        assert client.post("/api/v1/labels/print", json={
            "printer": COLOR_NAME, "label": label(box("t", "text", text="测试"))}).status_code == 401
        client.cookies.clear()
        response = client.post("/api/v1/print", headers=headers,
                               files={"file": ("sample.png", image_bytes(), "image/png")},
                               data={"printer": COLOR_NAME, "settings": '{"paper_id":9,"dpi":300}'})
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["status"] == "done"
        assert client.get(f"/api/v1/jobs/{result['job_id']}", headers=headers).status_code == 200
        assert client.get(f"/api/v1/printers/{VIRTUAL_NAME}/capabilities", headers=headers).status_code == 404
        spec = client.get("/openapi.json").json()
        for path in ("/api/v1/printers", "/api/v1/printers/{name}/capabilities",
                     "/api/v1/print", "/api/v1/labels/print", "/api/v1/labels/render", "/api/v1/jobs/{job_id}"):
            assert path in spec["paths"]
        assert "LabelPrintRequest" in spec["components"]["schemas"]
        assert "multipart/form-data" in spec["paths"]["/api/v1/print"]["post"]["requestBody"]["content"]
