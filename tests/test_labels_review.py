import ast
import hashlib
import io
import json
from contextlib import contextmanager
from itertools import takewhile
from pathlib import Path
from urllib.parse import unquote

import barcode
import qrcode
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageChops

from server.app import LABEL_BODY_LIMIT, create_app
from server.backends.base import PrinterError
from server.backends.mock import COLOR_NAME, MONO_NAME, MockBackend
from server.config import Config
from server.labels.batches import BatchStore
from server.labels.models import Label, LabelPrintRequest
from server.labels.paper import label_sizes, printable_warnings, printer_kind
from server.labels.render import LabelDocument, render_label
from server.layout import DeviceSettings, Rect, Sheet, render_bands, render_sheet


def template(elements=(), **kwargs):
    return {"version": 1, "name": "测试", "width_mm": 50, "height_mm": 30,
            "dpi": 300, "elements": list(elements), **kwargs}


def box(kind, **kwargs):
    return {"id": kind, "type": kind, "x_mm": 5, "y_mm": 5,
            "w_mm": 30, "h_mm": 10, **kwargs}


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(Config(upload_dir=tmp_path, backend="mock"))) as client:
        yield client


def test_label_request_limits_and_bad_image(client):
    def chunks():
        for _ in range(LABEL_BODY_LIMIT // (64 * 1024) + 1):
            yield b"x" * (64 * 1024)

    response = client.post("/api/labels/render", content=chunks(),
                           headers={"content-type": "application/json"})
    assert response.status_code == 413
    image = box("image", src="data:image/png;base64," + "A" * (6 * 1024 * 1024))
    response = client.post("/api/labels/templates", json=template([image]))
    assert response.status_code == 400 and "4 MiB" in response.json()["detail"]
    image["src"] = "data:image/svg+xml;base64,PHN2Zy8+"
    assert client.post("/api/labels/templates", json=template([image])).status_code == 400
    assert not [item for item in client.get("/api/labels/templates").json() if not item["builtin"]]


@pytest.mark.parametrize(("dpi_x", "dpi_y"), [(203, 203), (300, 300), (203, 300)])
def test_device_pixels_are_not_resampled(client, tmp_path, monkeypatch, dpi_x, dpi_y):
    original = MockBackend.capabilities

    def capabilities(self, name):
        caps = original(self, name)
        if name == COLOR_NAME:
            caps["resolutions"] = [[dpi_x, dpi_y]]
            caps["defaults"]["dpi"] = dpi_x
        return caps

    monkeypatch.setattr(MockBackend, "capabilities", capabilities)
    elements = [
        box("barcode", symbology="code128", data="123456", show_text=False),
        box("qrcode", x_mm=39, y_mm=15, w_mm=10, h_mm=10, data="abc", ecc="M"),
    ]
    label = template(elements, dpi=300)
    response = client.post("/api/v1/labels/print", json={
        "printer": COLOR_NAME, "label": label,
        "settings": {"dpi": dpi_x, "advanced": {"psk:PageBorderless": True}},
    })
    assert response.status_code == 200, response.text
    job_id = response.json()["job_ids"][0]
    with Image.open(tmp_path / "out" / job_id / "000001.png") as spooled:
        expected, _ = render_label(Label.model_validate(label), dpi=(dpi_x, dpi_y))
        with expected:
            assert spooled.size == expected.size
            assert ImageChops.difference(spooled.convert("RGB"), expected).getbbox() is None
            assert set(spooled.convert("L").tobytes()) <= {0, 255}
            code = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=4, box_size=1)
            code.add_data("abc")
            code.make(fit=True)
            n = len(code.get_matrix())
            left, top = round(39 * dpi_x / 25.4), round(15 * dpi_y / 25.4)
            region = spooled.crop((left, top, left + round(10 * dpi_x / 25.4),
                                   top + round(10 * dpi_y / 25.4))).convert("L")
            black = [(x, y) for y in range(region.height) for x in range(region.width)
                     if region.getpixel((x, y)) == 0]
            min_x, min_y = min(x for x, _ in black), min(y for _, y in black)
            span_x = len(list(takewhile(lambda x: region.getpixel((x, min_y)) == 0,
                                        range(min_x, region.width))))
            span_y = len(list(takewhile(lambda y: region.getpixel((min_x, y)) == 0,
                                        range(min_y, region.height))))
            assert span_x % 7 == span_y % 7 == 0
            assert abs((span_x / dpi_x) / (span_y / dpi_y) - 1) < 0.02


def test_band_output_matches_device_raster():
    element = box("qrcode", x_mm=8, y_mm=8, w_mm=15, h_mm=15, data="data", ecc="M")
    label = Label.model_validate(template([element]))
    doc = LabelDocument(label, {}, lambda _: b"")
    sheet = Sheet(50, 30, Rect(0, 0, 50, 30))
    settings = DeviceSettings(paper_id=9)
    expected = render_sheet(doc, 1, sheet, settings, 203, 300)
    bands = list(render_bands(doc, 1, sheet, settings, 203, 300))
    actual = Image.new("RGB", expected.size, "white")
    top = 0
    for band in bands:
        actual.paste(band, (0, top))
        top += band.height
        band.close()
    assert ImageChops.difference(expected, actual).getbbox() is None


def test_actual_render_budget_is_shared_across_documents():
    label = Label.model_validate(template())
    budget = {"bytes": 0, "pixels": 0, "output_pixels": 0}
    first = LabelDocument(label, {}, lambda _: b"", budget)
    with first.render_device_page(1, 203, 203):
        assert budget["output_pixels"] > 0
    budget["output_pixels"] = 128_000_000
    second = LabelDocument(label, {}, lambda _: b"", budget)
    with pytest.raises(ValueError, match="实际渲染像素"):
        second.render_device_page(1, 300, 300)


def test_actual_printable_area_is_rechecked():
    label = Label.model_validate(template([box("qrcode", x_mm=1, y_mm=5, w_mm=15,
                                               h_mm=15, data="abc")]))
    doc = LabelDocument(label, {}, lambda _: b"")
    settings = DeviceSettings(paper_id=9)
    safe = Sheet(50, 30, Rect(0, 0, 50, 30))
    changed = Sheet(50, 30, Rect(2, 0, 48, 30))
    with render_sheet(doc, 1, safe, settings, 203):
        pass
    with pytest.raises(ValueError, match="可打印区域"):
        render_sheet(doc, 1, changed, settings, 203)
    assert printable_warnings(label, changed)
    assert not printable_warnings(label, changed, reverse=True)


def test_ean_modules_are_not_oversized():
    element = box("barcode", x_mm=1, y_mm=1, w_mm=100, h_mm=45,
                  symbology="ean13", data="123456789012", show_text=False)
    label = Label.model_validate(template([element], width_mm=102, height_mm=50))
    with render_label(label, dpi=(203, 203))[0] as image:
        row = [image.getpixel((x, round(2 * 203 / 25.4)))[0] for x in range(image.width)]
        first = row.index(0)
        run = len(list(takewhile(lambda pixel: pixel == 0, row[first:])))
        assert run * 25.4 / 203 <= 0.66


def test_rotated_anisotropic_band_output():
    element = box("qrcode", x_mm=8, y_mm=8, w_mm=15, h_mm=15, data="data", ecc="M")
    label = Label.model_validate(template([element]))
    doc = LabelDocument(label, {}, lambda _: b"")
    sheet = Sheet(30, 50, Rect(0, 0, 30, 50))
    settings = DeviceSettings(paper_id=9)
    original, _ = render_label(label, dpi=(300, 203))
    expected = original.transpose(Image.Transpose.ROTATE_90)
    bands = list(render_bands(doc, 1, sheet, settings, 203, 300, rotate=True))
    actual = Image.new("RGB", expected.size, "white")
    top = 0
    for band in bands:
        actual.paste(band, (0, top))
        top += band.height
        band.close()
    assert ImageChops.difference(expected, actual).getbbox() is None


@pytest.mark.parametrize("dpi", [203, 300])
def test_ean_quiet_zones_and_minimum_modules(dpi):
    element = box("barcode", x_mm=2, y_mm=2, w_mm=50, h_mm=35,
                  symbology="ean13", data="123456789012", show_text=False)
    label = Label.model_validate(template([element], width_mm=60, height_mm=40))
    image, _ = render_label(label, dpi=(dpi, dpi))
    with image:
        y = round(3 * dpi / 25.4)
        x = round(2 * dpi / 25.4)
        w = round(50 * dpi / 25.4)
        row = [image.getpixel((x + offset, y))[0] for offset in range(w)]
        bits = barcode.get_barcode_class("ean13")("123456789012").build()[0]
        unit = w // (len(bits) + 18)
        left = row.index(0)
        right = len(row) - 1 - row[::-1].index(0)
        assert left >= 11 * unit and len(row) - right - 1 >= 7 * unit
        assert unit * 25.4 / dpi >= 0.264
        assert row[left:left + len(bits) * unit] == [
            0 if bit == "1" else 255 for bit in bits for _ in range(unit)]
    small = dict(element, w_mm=20)
    with pytest.raises(ValueError, match="过窄"):
        render_label(Label.model_validate(template([small])), dpi=(dpi, dpi))


def test_batch_submission_failure_and_idempotency(tmp_path, monkeypatch):
    calls = []

    def fail_submission(self, name, settings, doc, pages, job_id, file_name):
        assert settings.copies == 1 and pages == [1, 2, 3]
        calls.append(job_id)
        raise PrinterError("设备故障")

    monkeypatch.setattr(MockBackend, "print_document", fail_submission)
    config = Config(upload_dir=tmp_path, backend="mock")
    body = {"printer": MONO_NAME, "label": template(), "records": [{}, {}, {}]}
    headers = {"Idempotency-Key": "order-42"}
    with TestClient(create_app(config)) as client:
        response = client.post("/api/v1/labels/print", json=body, headers=headers)
        assert response.status_code == 502
        error = response.json()
        assert error["job_ids"] == [] and error["failed_index"] == 0
        assert error["attempted_job_id"] == calls[0]
        assert error["job_availability"] == {calls[0]: True}
        assert [item["state"] for item in error["items"]] == ["uncertain"]
        replay = client.post("/api/v1/labels/print", json=body, headers=headers)
        assert replay.status_code == 409 and len(calls) == 1
        assert replay.json()["items"] == error["items"]
        assert replay.json()["attempted_index"] == 0
        assert client.get(f"/api/v1/jobs/{calls[0]}").status_code == 200
        assert client.post("/api/v1/labels/print", json=body | {"copies": 2}, headers=headers).status_code == 400
    with TestClient(create_app(config)) as client:
        assert client.post("/api/v1/labels/print", json=body, headers=headers).status_code == 409
        assert len(calls) == 1
    batch = json.loads(next((tmp_path / "label-batches").glob("*.json")).read_text())
    assert batch["status"] == "failed" and batch["job_ids"] == []


def test_batch_jobs_remain_queryable_and_replay(client, monkeypatch):
    monkeypatch.setattr(MockBackend, "print_document", lambda *args: [])
    body = {"printer": MONO_NAME, "label": template(width_mm=20, height_mm=20),
            "records": [{} for _ in range(101)]}
    headers = {"Idempotency-Key": "large-batch"}
    response = client.post("/api/v1/labels/print", json=body, headers=headers)
    assert response.status_code == 200, response.text
    result = response.json()
    job_id, = result["job_ids"]
    assert client.get(f"/api/v1/jobs/{job_id}").json()["pages"] == 101
    assert client.post("/api/v1/labels/print", json=body, headers=headers).json() == result


@pytest.mark.parametrize("status", ["done", "failed"])
def test_legacy_multi_job_batch_replay(tmp_path, monkeypatch, status):
    body = {"printer": MONO_NAME, "label": template(), "records": [{}, {}, {}]}
    payload = LabelPrintRequest.model_validate(body).model_dump(mode="json")
    fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    store = BatchStore(tmp_path / "label-batches")
    identifiers = ["j_legacy_a", "j_legacy_b", "j_legacy_c"]
    batch, created = store.begin("old-batch", fingerprint, identifiers)
    assert created
    batch["status"] = status
    batch["job_ids"] = identifiers if status == "done" else identifiers[:2]
    batch["attempted_index"] = 2
    batch["attempted_job_id"] = identifiers[2]
    for item in batch["items"][:2]:
        item["state"] = "submitted"
    batch["items"][2]["state"] = "submitted" if status == "done" else "uncertain"
    if status == "done":
        batch["result"] = {"batch_id": batch["batch_id"], "job_ids": identifiers,
                           "records": 3, "sheets": 3, "warnings": [], "adjustments": []}
    store.save(batch)
    calls = []
    monkeypatch.setattr(MockBackend, "print_document", lambda *args: calls.append(args) or [])
    with TestClient(create_app(Config(upload_dir=tmp_path, backend="mock"))) as client:
        response = client.post("/api/v1/labels/print", json=body,
                               headers={"Idempotency-Key": "old-batch"})
        assert response.status_code == (200 if status == "done" else 409)
        result = response.json()
        assert result["job_ids"] == batch["job_ids"]
        assert result["job_availability"] == dict.fromkeys(identifiers, False)
        if status == "failed":
            assert result["attempted_index"] == 2
            assert result["attempted_job_id"] == identifiers[2]
            assert result["items"] == batch["items"]
    assert calls == []


def test_ipp_alias_label_sizes_and_custom_print(tmp_path, monkeypatch):
    from server.ipp.upstream import PWG, Upstream

    caps = MockBackend(tmp_path).capabilities(COLOR_NAME)
    caps["custom_size_range_mm"] = ((10, 20), (297, 1000))
    monkeypatch.setattr(Upstream, "capabilities", lambda self: ({}, caps))
    monkeypatch.setattr(Upstream, "formats", property(lambda self: [PWG]))
    monkeypatch.setattr(Upstream, "resolve_advanced", lambda *args, **kwargs: [])
    monkeypatch.setattr(Upstream, "sheet", lambda self, settings, landscape: Sheet(
        *settings.custom_size_mm, Rect(0, 0, *settings.custom_size_mm)))
    monkeypatch.setattr(Upstream, "render_submit", lambda *args: [])
    config = Config(upload_dir=tmp_path, backend="mock", ipp_upstreams={COLOR_NAME: "ipp://127.0.0.1/ipp/print"})
    with TestClient(create_app(config)) as client:
        assert any(p.get("custom") for p in client.get("/api/printers/" + COLOR_NAME + " (IPP)/label-sizes").json())
        response = client.post("/api/v1/labels/print", json={"printer": COLOR_NAME + " (IPP)", "label": template()})
        assert response.status_code == 200, response.text


def test_ipp_pdf_only_rejects_label(tmp_path, monkeypatch):
    from server.ipp.upstream import PDF, Upstream

    caps = MockBackend(tmp_path).capabilities(COLOR_NAME)
    monkeypatch.setattr(Upstream, "capabilities", lambda self: ({}, caps))
    monkeypatch.setattr(Upstream, "formats", property(lambda self: [PDF]))
    upstream = Upstream("ipp://127.0.0.1/ipp/print")
    doc = LabelDocument(Label.model_validate(template()), {}, lambda _: b"")
    with pytest.raises(PrinterError, match="PWG Raster"):
        upstream.render_submit(doc, [1], DeviceSettings(paper_id=9), "label")


def test_registered_custom_form_query_uses_original_settings():
    from server.backends.win32_values import paper_mode_candidates
    source = Path(__file__).resolve().parents[1] / "server/backends/win32.py"
    tree = ast.parse(source.read_text())
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Win32Backend")
    method = next(node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name == "_checked_mode")
    module = ast.fix_missing_locations(ast.Module(body=[method], type_ignores=[]))
    seen = []

    @contextmanager
    def dc(name, mode):
        yield "dc"

    def mode(handle, name, settings, *args, **kwargs):
        candidate = kwargs["paper_mode"]
        seen.append(candidate)
        if candidate[1] is None:
            raise PrinterError("驱动拒绝")
        return candidate

    namespace = {"_mode": mode, "_dc": dc, "paper_mode_candidates": paper_mode_candidates,
                 "_checked_geometry": lambda h, c, s, l: ("sheet",),
                 "pywintypes": type("P", (), {"error": OSError}), "PrinterError": PrinterError,
                 "log": __import__("logging").getLogger(__name__)}
    exec(compile(module, str(source), "exec"), namespace)
    settings = DeviceSettings(paper_id=300)
    caps = {"papers": [{"id": 300, "width_mm": 150, "height_mm": 200}]}
    mode, geometry, _ = namespace["_checked_mode"](object(), None, "printer", settings, False, caps, 1, None, None)
    assert geometry == ("sheet",) and mode == (300, (150, 200))
    assert seen == [(300, None), (300, (150, 200))] and settings.custom_size_mm is None
    assert any(p["id"] == 300 for p in label_sizes({"papers": [
        {"id": 300, "name": "form", "width_mm": 150, "height_mm": 200}]}))


@pytest.mark.parametrize("size", [(40, 30), (50, 30), (60, 40), (100, 150)])
def test_win32_continuous_label_media_selects_user_form(size):
    from server.backends.win32_values import geometry_matches, paper_mode_candidates
    from server.labels.paper import label_stock
    caps = {"papers": [{"id": 2050, "width_mm": 108, "height_mm": 174.8}],
            "defaults": {"paper_id": 2050}, "custom_size_range_mm": ((25.4, 8), (108, 1117.6))}
    assert label_stock(*size, caps) == (2050, size)
    assert paper_mode_candidates(2050, size, caps) == [(256, size), (None, size)]
    assert geometry_matches((size[0] + 0.1, size[1] - 0.05), size, dpi=(203, 203))
    assert not geometry_matches((size[0] - 3, size[1]), size, dpi=(203, 203))


def test_lw_label_tape_discrete_widths_and_feed_orientation():
    from server.backends.win32_values import paper_mode_candidates
    from server.labels.paper import label_stock
    from server.layout import landscape_for
    caps = {"papers": [{"id": 259+i, "name": "tape", "width_mm": width, "height_mm": 100}
                       for i, width in enumerate((6, 9, 12, 18, 24, 36))],
            "defaults": {"paper_id": 262}, "custom_size_range_mm": ((6, 10), (36, 2300)),
            "custom_size_widths_mm": [6, 9, 12, 18, 24, 36]}
    for size in ((24, 40), (40, 24)):
        paper, feed = label_stock(*size, caps)
        assert (paper, feed) == (263, (24, 40))
        assert paper_mode_candidates(paper, feed, caps) == [(263, (24, 40))]
        assert landscape_for(size, DeviceSettings(paper_id=paper), feed) == (size[0] == 40)
    assert label_stock(36, 100, caps) == (264, None)
    assert label_sizes(caps)[-1]["widths_mm"] == [6, 9, 12, 18, 24, 36]
    for size in ((40, 30), (50, 30), (60, 40), (100, 150)):
        with pytest.raises(ValueError, match="色带范围"):
            label_stock(*size, caps)


def test_label_sizes_v1_matches_internal_contract(client):
    from urllib.parse import quote
    name = quote(MONO_NAME, safe="")
    internal = client.get(f"/api/printers/{name}/label-sizes")
    public = client.get(f"/api/v1/printers/{name}/label-sizes")
    assert public.status_code == internal.status_code == 200
    assert public.json() == internal.json()


def test_clipping_preview_print_and_adjustments(client):
    text = box("text", x_mm=0, y_mm=0, text="边缘")
    preview = client.post("/api/labels/render", json={"label": template([text]), "printer": COLOR_NAME})
    assert preview.status_code == 200
    assert "裁切" in " ".join(json.loads(unquote(preview.headers["x-label-warnings"])))
    code = box("barcode", x_mm=0, symbology="code128", data="123", show_text=False)
    response = client.post("/api/v1/labels/print", json={"printer": COLOR_NAME, "label": template([code])})
    assert response.status_code == 400 and "裁切" in response.json()["detail"]
    safe = box("text", x_mm=5, y_mm=5, text="文本")
    response = client.post("/api/v1/labels/print", json={"printer": COLOR_NAME, "label": template([safe]),
        "settings": {"duplex": "long", "advanced": {"psk:PageBorderless": True}}})
    assert response.status_code == 200, response.text
    assert response.json()["adjustments"][0]["name"] == "psk:PageBorderless"


def test_font_synthesis_overflow_and_missing_glyph(monkeypatch):
    import server.labels.render as renderer

    path = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
    if not path.exists():
        pytest.skip("需要可用的 DejaVu 常规字体")
    monkeypatch.setattr(renderer, "_font_paths", lambda family, bold: [path])
    normal = box("text", w_mm=40, h_mm=10, text="TEST", font_size_pt=18)
    bold = dict(normal, bold=True)
    with render_label(Label.model_validate(template([normal])), scale=10)[0] as a, \
            render_label(Label.model_validate(template([bold])), scale=10)[0] as b:
        assert sum(b.convert("L").histogram()[:128]) > sum(a.convert("L").histogram()[:128])
    tiny = box("text", w_mm=1, h_mm=1, text="ABCDEFGHI", shrink_to_fit=True, italic=True)
    _, warnings = render_label(Label.model_validate(template([tiny])), scale=8)
    assert any("超出" in warning for warning in warnings)
    unknown = box("text", text="\U0010ffff")
    _, warnings = render_label(Label.model_validate(template([unknown])), scale=8)
    assert any("无法显示" in warning for warning in warnings)


def test_text_wraps_words_and_keeps_combining_graphemes(monkeypatch):
    from PIL import ImageDraw

    calls = []
    original = ImageDraw.ImageDraw.text

    def observe(self, xy, text, *args, **kwargs):
        calls.append((text, xy[1]))
        return original(self, xy, text, *args, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", observe)
    text = box("text", w_mm=11, h_mm=20, text="one two A\u0301", font_size_pt=14)
    render_label(Label.model_validate(template([text])), scale=10)
    lines = {}
    for value, y in calls:
        lines.setdefault(y, []).append(value)
    assert any("".join(parts).strip() == "one" for parts in lines.values())
    assert any("".join(parts).strip() == "two" for parts in lines.values())
    assert any(value == "A\u0301" for value, _ in calls)


def test_token_boundary_and_openapi(tmp_path):
    with TestClient(create_app(Config(upload_dir=tmp_path, backend="mock", api_token="secret"))) as client:
        assert client.post("/api/labels/print", json={"printer": MONO_NAME, "label": template()}).status_code == 200
        assert client.post("/api/v1/labels/print", json={"printer": MONO_NAME, "label": template()}).status_code == 401
        spec = client.get("/openapi.json").json()
        op = spec["paths"]["/api/v1/labels/render"]["post"]
        assert "X-Label-Warnings" in op["responses"]["200"]["headers"]
        assert {"401", "413", "422", "502"} <= set(op["responses"])
        assert {} in op["security"] and {"HTTPBearer": []} in op["security"]
        schema = spec["components"]["schemas"]["LabelPrintRequest"]
        assert "printer" in schema["required"] and "allOf" in schema


def test_corrupt_template_and_empty_code39(client, tmp_path, caplog):
    good = client.post("/api/labels/templates", json=template()).json()["id"]
    bad = "a" * 32
    (tmp_path / "labels" / f"{bad}.json").write_text("{broken", encoding="utf-8")
    assert [item["id"] for item in client.get("/api/labels/templates").json() if not item["builtin"]] == [good]
    assert bad in caplog.text
    response = client.get(f"/api/labels/templates/{bad}")
    assert response.status_code == 400 and "损坏" in response.json()["detail"]
    code = box("barcode", symbology="code39", data="", show_text=False)
    response = client.post("/api/labels/render", json={"label": template([code])})
    assert response.status_code == 400 and "不能为空" in response.json()["detail"]


@pytest.mark.parametrize(("name", "caps", "kind"), [
    ("EPSON TM-C3520 Ver2", {}, "label"), ("EPSON LW-1000P(Network)", {}, "label"),
    ("Deli DL-720C", {}, "label"), ("Zebra ZD420", {}, "label"),
    ("Brother TD-4550DNWB", {}, "label"), ("DYMO 450", {}, "label"),
    ("EPSON L15160 Series", {"custom_size_range_mm": ((10, 20), (300, 1000))}, "document"),
    ("EPSON SC-P700", {"custom_size_range_mm": ((10, 20), (300, 1000))}, "document"),
    ("Unknown", {"papers": [{"width_mm": 100, "height_mm": 150}]}, "label"),
    ("Unknown", {"papers": [{"width_mm": 210, "height_mm": 297}]}, "document"),
    ("Unknown", {"papers": [], "custom_size_range_mm": ((40, 20), (100, 1000))}, "label"),
])
def test_printer_kind(name, caps, kind):
    assert printer_kind(name, caps) == kind
