import ast
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import features

from server.app import create_app
from server.backends.mock import MONO_NAME, MockBackend
from server.config import Config
from server.jobs import Jobs
from server.labels.batches import BatchStore
from server.labels.models import Label
from server.labels.paper import printer_kind
from server.labels.render import LabelBatchDocument, LabelDocument, render_label, substitute
from server.layout import DeviceSettings, Rect, Sheet, rotated_printable_sheet


def label(elements=()):
    return {"version": 1, "name": "测试", "width_mm": 60, "height_mm": 40,
            "elements": list(elements)}


def ean(width=40, height=30, rotate=0):
    return {"id": "ean", "type": "barcode", "x_mm": 5, "y_mm": 5, "w_mm": width,
            "h_mm": height, "symbology": "ean13", "data": "123456789012",
            "show_text": False, "rotate": rotate}


def test_variable_expansion_and_layer_budgets(monkeypatch):
    import server.labels.render as renderer

    with pytest.raises(ValueError, match="文本过长"):
        substitute("{{x}}" * 2000, {"x": "a" * 10000}, [])
    monkeypatch.setattr(renderer, "MAX_LAYER_PIXELS", 500)
    rect = {"id": "r", "type": "rect", "x_mm": 1, "y_mm": 1, "w_mm": 10, "h_mm": 10}
    with pytest.raises(ValueError, match="元素渲染像素"):
        render_label(Label.model_validate(label([rect])), scale=10)
    rect["x_mm"] = -100
    with render_label(Label.model_validate(label([rect])), scale=10)[0]:
        pass
    monkeypatch.setattr(renderer, "MAX_BATCH_TEXT", 5)
    text = {"id": "t", "type": "text", "x_mm": 1, "y_mm": 1, "w_mm": 2, "h_mm": 2, "text": "abc"}
    budget = {"bytes": 0, "pixels": 0}
    monkeypatch.setattr(renderer, "MAX_LAYER_PIXELS", 5000)
    with render_label(Label.model_validate(label([text])), scale=5, batch_budget=budget)[0]:
        pass
    with pytest.raises(ValueError, match="批量标签文本"):
        render_label(Label.model_validate(label([text])), scale=5, batch_budget=budget)


@pytest.mark.parametrize(("dpi", "rotation", "short", "tall"), [
    ((300, 300), 0, 23, 24),
    ((203, 203), 0, 25, 27),
    ((203, 300), 90, 23, 24),
])
def test_ean_height_scales_with_real_modules(dpi, rotation, short, tall):
    width = 50 if dpi == (203, 203) else 40
    with pytest.raises(ValueError, match="高度过小"):
        render_label(Label.model_validate(label([ean(width, short, rotation)])), dpi=dpi)
    with render_label(Label.model_validate(label([ean(width, tall, rotation)])), dpi=dpi)[0]:
        pass


def test_preflight_uses_backend_device_dpi(tmp_path, monkeypatch):
    calls = []

    def device_plan(self, name, settings, landscape):
        return self.sheet(name, settings, landscape), 203, 203, []

    monkeypatch.setattr(MockBackend, "label_device_plan", device_plan)
    monkeypatch.setattr(MockBackend, "print_document", lambda *args: calls.append(args) or [])
    with TestClient(create_app(Config(upload_dir=tmp_path, backend="mock"))) as client:
        result = client.post("/api/v1/labels/print", json={
            "printer": MONO_NAME, "label": label([ean()]), "settings": {"dpi": 300}})
        assert result.status_code == 400 and "过窄" in result.json()["detail"]
        assert not calls


def windows_submit(**namespace):
    source = Path(__file__).resolve().parents[1] / "server/backends/win32.py"
    tree = ast.parse(source.read_text())
    method = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "_submit")
    module = ast.fix_missing_locations(ast.Module(body=[method], type_ignores=[]))
    namespace["rotated_printable_sheet"] = rotated_printable_sheet
    exec(compile(module, str(source), "exec"), namespace)
    return namespace["_submit"]


def test_windows_final_device_validation_before_startdoc():
    calls = []
    spool = type("Spool", (), {"StartDoc": lambda *args: calls.append("StartDoc")})
    submit = windows_submit(spool=spool)
    document = LabelDocument(Label.model_validate(label([ean()])), {}, lambda _: b"")
    sheet = Sheet(60, 40, Rect(0, 0, 60, 40))
    with pytest.raises(ValueError, match="过窄"):
        submit("dc", (sheet, 203, 203, 0, 0), DeviceSettings(paper_id=9),
               document, [1], "title", False, lambda _: False)
    assert not calls


def test_windows_label_batch_uses_one_spool_document():
    from types import SimpleNamespace
    from server.layout import render_content

    calls = []
    spool = SimpleNamespace(
        StartDoc=lambda *_: calls.append("StartDoc") or 42,
        StartPage=lambda *_: calls.append("StartPage"),
        EndPage=lambda *_: calls.append("EndPage"),
        EndDoc=lambda *_: calls.append("EndDoc"),
    )
    budget = {"bytes": 0, "pixels": 0, "output_pixels": 0}
    document = LabelBatchDocument(Label.model_validate(label()), [{}, {}, {}], 2,
                                  lambda _: b"", budget)
    sheet = Sheet(60, 40, Rect(0, 0, 60, 40))
    settings = DeviceSettings(paper_id=9, fit="actual")
    submit = windows_submit(spool=spool, render_content=render_content,
                            _draw=lambda *_: calls.append("Draw"))
    assert submit("dc", (sheet, 203, 203, 0, 0), settings,
                  document, range(1, 7), "title", False, lambda _: False) == 42
    assert calls == ["StartDoc"] + ["StartPage", "Draw", "EndPage"] * 6 + ["EndDoc"]
    assert budget["output_pixels"] == 6 * round(60 * 203 / 25.4) * round(40 * 203 / 25.4)


def test_batch_page_mapping_with_multiple_pages_per_record(monkeypatch):
    original = LabelDocument.__init__

    def multi_page_init(self, *args, **kwargs):
        original(self, *args, **kwargs)
        self.sizes = [(60, 40), (40, 60)]

    monkeypatch.setattr(LabelDocument, "__init__", multi_page_init)
    records = [{"name": "A"}, {"name": "B"}, {"name": "C"}]
    document = LabelBatchDocument(Label.model_validate(label()), records, 2, lambda _: b"", {})
    assert document.sizes == [(60, 40), (40, 60)] * 6
    assert [document._variables_for_page(page)["name"] for page in range(1, 13)] == [
        "A", "A", "B", "B", "C", "C", "A", "A", "B", "B", "C", "C"]


def test_batch_page_limit_before_render_and_submit(tmp_path, monkeypatch):
    import server.labels.render as renderer

    monkeypatch.setattr(renderer, "MAX_LABEL_BATCH_PAGES", 2)
    calls = []
    monkeypatch.setattr(MockBackend, "print_document", lambda *args: calls.append(args) or [])
    document = LabelBatchDocument(Label.model_validate(label()), [{}, {}], 1, lambda _: b"", {})
    assert len(document.sizes) == 2
    with TestClient(create_app(Config(upload_dir=tmp_path, backend="mock"))) as client:
        response = client.post("/api/v1/labels/print", json={
            "printer": MONO_NAME, "label": label(), "records": [{}, {}, {}]})
        assert response.status_code == 400
        assert response.json()["detail"] == "批量标签最多 2 页，请分批打印"
        assert client.get("/api/jobs").json() == []
    assert calls == []


def test_windows_plan_uses_native_copies_when_available():
    source = Path(__file__).resolve().parents[1] / "server/backends/win32.py"
    tree = ast.parse(source.read_text())
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Win32Backend")
    method = next(node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name == "label_device_plan")
    module = ast.fix_missing_locations(ast.Module(body=[method], type_ignores=[]))
    @contextmanager
    def handle(name):
        yield "handle"
    spool = type("Spool", (), {
        "GetPrinter": staticmethod(lambda *_: {"pPortName": "port"}),
        "DeviceCapabilities": staticmethod(lambda *args: 999 if args[-1] == 1 else 1)})
    class Rejected(Exception):
        pass
    namespace = {"printer_handle": handle, "spool": spool,
                 "con": type("Con", (), {"DC_COPIES": 1, "DC_COLLATE": 2}),
                 "DriverCopiesRejected": Rejected, "pywintypes": type("P", (), {"error": OSError})}
    exec(compile(module, str(source), "exec"), namespace)
    class Backend:
        _cached_caps = lambda *args: {}
        def _query_geometry(self, *args, copies=1):
            return ("sheet", 203 if copies > 1 else 300, 203, 0, 0)
    plan = namespace["label_device_plan"](Backend(), "printer", DeviceSettings(paper_id=9, copies=2), False)
    assert plan[1:3] == (203, 203)


def test_ipp_plan_selects_pwg_resolution_and_requests_attributes(monkeypatch, tmp_path):
    from server.ipp import codec as c
    from server.ipp.upstream import PWG, Upstream

    caps = MockBackend(tmp_path).capabilities(MONO_NAME)
    caps["resolutions"] = [[300, 300], [203, 203]]
    attrs = {
        "pwg-raster-document-resolution-supported": c.values(c.RESOLUTION, (203, 203, 3)),
        "printer-resolution-supported": c.values(c.RESOLUTION, (203, 203, 3), (300, 300, 3)),
        "job-creation-attributes-supported": c.values(c.KEYWORD, "printer-resolution", "print-scaling"),
        "print-scaling-supported": c.values(c.KEYWORD, "none"),
    }
    sheet = Sheet(60, 40, Rect(0, 0, 60, 40))
    monkeypatch.setattr(Upstream, "capabilities", lambda self: (attrs, caps))
    monkeypatch.setattr(Upstream, "formats", property(lambda self: [PWG]))
    monkeypatch.setattr(Upstream, "sheet", lambda self, settings, landscape: sheet)
    monkeypatch.setattr(Upstream, "_resolve_job", lambda *args, **kwargs: ({}, sheet, [], (60, 40)))
    monkeypatch.setattr("server.ipp.upstream.write_page", lambda *args, **kwargs: None)
    observed = {}
    def submit(self, stream, mime, operation, template):
        observed.update(template)
        return []
    monkeypatch.setattr(Upstream, "submit", submit)
    upstream = Upstream("ipp://127.0.0.1/ipp/print")
    settings = DeviceSettings(paper_id=9, dpi=300)
    assert upstream.label_device_plan(settings, False)[1:3] == (203, 203)
    doc = LabelDocument(Label.model_validate(label()), {}, lambda _: b"")
    upstream.render_submit(doc, [1], settings, "label")
    assert observed["printer-resolution"] == c.values(c.RESOLUTION, (203, 203, 3))
    assert observed["print-scaling"] == c.values(c.KEYWORD, "none")
    del attrs["print-scaling-supported"]
    assert "设备可能缩放" in upstream.label_device_plan(settings, False)[3][0]
    attrs["pwg-raster-document-resolution-supported"] = c.values(c.RESOLUTION, (203, 300, 3))
    attrs["printer-resolution-supported"] = c.values(c.RESOLUTION, (203, 300, 3))
    assert upstream.label_device_plan(settings, True)[1:3] == (300, 203)


def test_batch_cleanup_archives_uncertain_and_evicts_success(tmp_path, monkeypatch):
    import server.labels.batches as batches

    monkeypatch.setattr(batches, "MAX_RECORDS", 3)
    store = BatchStore(tmp_path)
    failed, _ = store.begin("uncertain", "f", ["j1"])
    failed.update(status="failed", attempted_index=0)
    store.save(failed)
    for key in ("first", "second", "third", "fourth"):
        batch, _ = store.begin(key, "f", ["j2"])
        batch.update(status="done", result={})
        store.save(batch)
    assert (tmp_path / "uncertain" / f"{failed['batch_id']}.json").exists()
    assert store.find("uncertain", "f")["status"] == "failed"
    assert len(list(tmp_path.glob("b_*.json"))) <= 3


def test_batch_ttl_distinguishes_keyed_and_unkeyed(tmp_path, monkeypatch):
    import server.labels.batches as batches

    clock = [1000.0]
    monkeypatch.setattr(batches.time, "time", lambda: clock[0])
    store = BatchStore(tmp_path)
    for key in ("keyed", None):
        batch, _ = store.begin(key, "f", ["j"])
        batch.update(status="done", result={})
        store.save(batch)
    clock[0] += batches.UNKEYED_TTL + 1
    store._cleanup()
    assert len(list(tmp_path.glob("b_*.json"))) == 1
    assert store.find("keyed", "f") is not None
    clock[0] += batches.KEY_TTL
    store._cleanup()
    assert store.find("keyed", "f") is None


def test_replay_marks_jobs_lost_after_restart(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(MockBackend, "print_document", lambda *args: calls.append(1) or [])
    config = Config(upload_dir=tmp_path, backend="mock")
    body = {"printer": MONO_NAME, "label": label()}
    headers = {"Idempotency-Key": "restart-test"}
    with TestClient(create_app(config)) as client:
        first = client.post("/api/v1/labels/print", json=body, headers=headers).json()
        job_id = first["job_ids"][0]
        assert first["job_availability"][job_id] is True
    with TestClient(create_app(config)) as client:
        response = client.post("/api/v1/labels/print", json=body, headers=headers)
        assert response.status_code == 200 and response.json()["job_availability"][job_id] is False
        assert client.get(f"/api/v1/jobs/{job_id}").status_code == 404
        assert calls == [1]


def test_reservation_failure_allows_safe_retry(tmp_path, monkeypatch):
    original = Jobs.reserve_batch
    calls = []
    def fail_once(self, batch):
        if not calls:
            calls.append(1)
            raise ValueError("队列暂满")
        return original(self, batch)
    monkeypatch.setattr(Jobs, "reserve_batch", fail_once)
    with TestClient(create_app(Config(upload_dir=tmp_path, backend="mock"))) as client:
        body = {"printer": MONO_NAME, "label": label()}
        headers = {"Idempotency-Key": "reserve"}
        assert client.post("/api/v1/labels/print", json=body, headers=headers).status_code == 400
        assert client.post("/api/v1/labels/print", json=body, headers=headers).status_code == 200


def test_text_uses_shaped_font_runs(monkeypatch):
    from PIL import ImageDraw
    import server.labels.render as renderer

    if not features.check_feature("raqm"):
        pytest.skip("需要 RAQM")
    font = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
    if not font.exists():
        pytest.skip("需要 DejaVu Sans")
    monkeypatch.setattr(renderer, "_font_paths", lambda family, bold: [font])
    observed = []
    original = ImageDraw.ImageDraw.text
    def spy(self, xy, text, *args, **kwargs):
        observed.append(text)
        return original(self, xy, text, *args, **kwargs)
    monkeypatch.setattr(ImageDraw.ImageDraw, "text", spy)
    text = {"id": "t", "type": "text", "x_mm": 1, "y_mm": 1, "w_mm": 50, "h_mm": 10,
            "text": "AV سلام", "font_size_pt": 14}
    with render_label(Label.model_validate(label([text])), scale=8)[0]:
        pass
    assert observed == ["AV سلام"]
    assert renderer._font_paths("serif", True)[0] == font


def test_windows_serif_prefers_simsun(monkeypatch):
    from server.labels.render import _font_paths
    monkeypatch.setenv("WINDIR", "C:/Windows")
    assert _font_paths("serif", True)[0].name == "simsun.ttc"


def test_unknown_document_printer_with_small_custom_range():
    caps = {"papers": [{"width_mm": 210, "height_mm": 297}],
            "custom_size_range_mm": ((40, 50), (330, 1000))}
    assert printer_kind("unknown photo printer", caps) == "document"
