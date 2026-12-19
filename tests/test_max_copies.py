import ast
import io
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from server.app import create_app, listener_app
from server.backends.mock import COLOR_NAME, MockBackend
from server.backends.win32_values import paper_sizes, resolutions, supported_default
from server.config import Config
from server.ipp import codec as c
from server.ipp.printer import Printer, slug
from server.ipp.upstream import Upstream, _caps


def image_bytes():
    stream = io.BytesIO()
    Image.new("RGB", (16, 16), "white").save(stream, "PNG")
    return stream.getvalue()


@pytest.mark.parametrize("value", ["0", "1000", "-1", "abc", ""])
def test_invalid_max_copies_config(monkeypatch, value):
    monkeypatch.setenv("WINPRINT_MAX_COPIES", value)
    with pytest.raises(ValueError, match="WINPRINT_MAX_COPIES"):
        Config.from_env()


def test_max_copies_config(monkeypatch):
    monkeypatch.delenv("WINPRINT_MAX_COPIES", raising=False)
    assert Config.from_env().max_copies == 10
    for limit in (1, 25, 999):
        monkeypatch.setenv("WINPRINT_MAX_COPIES", str(limit))
        assert Config.from_env().max_copies == limit
    with pytest.raises(ValueError, match="WINPRINT_MAX_COPIES"):
        Config(max_copies=0)


@pytest.mark.parametrize("limit", [1, 10, 25, 999])
def test_web_and_label_copy_limits(tmp_path, monkeypatch, limit):
    monkeypatch.setattr(MockBackend, "print_document", lambda *args: [])
    config = Config(upload_dir=tmp_path, backend="mock", max_copies=limit)
    with TestClient(create_app(config)) as client:
        for path in ("/api/printers", "/api/v1/printers"):
            assert client.get(path).status_code == 200
        for path in (f"/api/printers/{COLOR_NAME}/capabilities",
                     f"/api/v1/printers/{COLOR_NAME}/capabilities"):
            assert client.get(path).json()["max_copies"] == limit
        files = {"file": ("sample.png", image_bytes(), "image/png")}
        file_id = client.post("/api/files", files=files).json()["file_id"]
        body = {"file_id": file_id, "printer": COLOR_NAME, "settings": {"paper_id": 9, "copies": limit}}
        assert client.post("/api/print", json=body).status_code == 200
        body["settings"]["copies"] = limit + 1
        for path in ("/api/preview", "/api/print"):
            reply = client.post(path, json=body)
            assert reply.status_code in (400, 422)
            assert reply.json()["detail"] == f"份数最多 {limit} 份"
        reply = client.post("/api/v1/print", files=files,
                            data={"printer": COLOR_NAME, "settings": f'{{"copies":{limit + 1}}}'})
        assert reply.status_code == 400
        assert reply.json()["detail"] == f"份数最多 {limit} 份"

        label = {"version": 1, "name": "测试", "width_mm": 20, "height_mm": 20, "elements": []}
        label_body = {"printer": COLOR_NAME, "label": label, "copies": limit, "settings": {"dpi": 300}}
        if limit == 999:
            large_label = label | {"width_mm": 50, "height_mm": 30}
            reply = client.post("/api/v1/labels/print", json=label_body | {"label": large_label})
            assert reply.status_code == 400
            assert "批量标签渲染像素总数超过限制" in reply.json()["detail"]
        reply = client.post("/api/v1/labels/print", json=label_body)
        assert reply.status_code == 200, reply.text
        assert reply.json()["sheets"] == limit
        for path in ("/api/labels/print", "/api/v1/labels/print", "/api/v1/labels/render"):
            reply = client.post(path, json=label_body | {"copies": limit + 1})
            assert reply.status_code in (400, 422), (path, reply.text)
            assert reply.json()["detail"] == f"份数最多 {limit} 份"
            reply = client.post(path, json=label_body | {"settings": {"copies": limit + 1}})
            assert reply.status_code in (400, 422)
            assert reply.json()["detail"] == f"份数最多 {limit} 份"
        reply = client.post("/api/labels/render", json={
            "label": label, "settings": {"copies": limit + 1}})
        assert reply.status_code in (400, 422)
        assert reply.json()["detail"] == f"份数最多 {limit} 份"

        schema = client.get("/openapi.json").json()["components"]["schemas"]
        assert schema["Settings"]["properties"]["copies"]["maximum"] == limit
        assert schema["LabelPrintRequest"]["properties"]["copies"]["anyOf"][0]["maximum"] == limit
        assert schema["PrinterCapabilities"]["properties"]["max_copies"]["examples"] == [10]


def test_driver_limit_is_enforced_before_submit(tmp_path, monkeypatch):
    original = MockBackend.capabilities

    def limited(self, name):
        return original(self, name) | {"max_copies": 3}

    monkeypatch.setattr(MockBackend, "capabilities", limited)
    config = Config(upload_dir=tmp_path, backend="mock", max_copies=10)
    with TestClient(create_app(config)) as client:
        file_id = client.post("/api/files", files={"file": ("x.png", image_bytes())}).json()["file_id"]
        reply = client.post("/api/print", json={
            "file_id": file_id, "printer": COLOR_NAME, "settings": {"paper_id": 9, "copies": 4}})
        assert reply.status_code == 400 and reply.json()["detail"] == "份数最多 3 份"
        assert client.get("/api/jobs").json() == []


@pytest.mark.parametrize(("driver", "limit", "expected"), [(2, 10, 2), (99, 10, 10), (-1, 25, 25)])
def test_win32_reported_copy_limit(driver, limit, expected):
    source = Path(__file__).resolve().parents[1] / "server/backends/win32.py"
    tree = ast.parse(source.read_text())
    func = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "_capabilities")
    module = ast.fix_missing_locations(ast.Module(body=[func], type_ignores=[]))

    class Constants:
        def __getattr__(self, name):
            return name

    con = Constants()
    namespace = {
        "con": con,
        "spool": SimpleNamespace(DeviceCapabilities=lambda name, port, flag: driver if flag == con.DC_COPIES else -1),
        "pywintypes": SimpleNamespace(error=OSError),
        "paper_sizes": paper_sizes, "resolutions": resolutions, "supported_default": supported_default,
        "ORIENTATION": {True: 2, False: 1}, "DUPLEX": {"none": 1},
    }
    exec(compile(module, str(source), "exec"), namespace)
    caps = namespace["_capabilities"]("printer", {"pPortName": "", "pDevMode": None}, max_copies=limit)
    assert caps["max_copies"] == expected


def test_upstream_and_ipp_caps_and_reject_without_fidelity(tmp_path, monkeypatch):
    local = MockBackend(tmp_path / "out")
    attrs = Printer(local, local.printers()[0], local.capabilities(COLOR_NAME)).attributes(
        "ipp://example.test/ipp/print", "http://example.test/")
    attrs["copies-supported"] = c.values(c.RANGE, (1, 99))
    assert _caps(attrs, 3)["max_copies"] == 3
    attrs["copies-supported"] = c.values(c.RANGE, (1, 2))
    assert _caps(attrs, 10)["max_copies"] == 2
    attrs["copies-supported"] = c.values(c.RANGE, (1, 99))
    calls = []

    def request(self, code, *args, **kwargs):
        calls.append(code)
        assert code == 11, "excessive copy request was forwarded to the upstream"
        return c.Message((2, 0), 0, 1, [(c.PRINTER, attrs)])

    monkeypatch.setattr(Upstream, "request", request)
    monkeypatch.setattr(Upstream, "status", lambda self: {})
    config = Config(upload_dir=tmp_path, backend="mock", max_copies=3, ipp_enabled=True,
                    ipp_relay_mode="upstream", ipp_upstreams={COLOR_NAME: "ipp://example.test/ipp/print"})
    app = create_app(config)
    path = "/ipp/print/" + slug(COLOR_NAME)
    uri = "ipp://testserver:8631" + path

    def ipp(client, code, copies=None):
        operation = {"attributes-charset": c.values(c.CHARSET, "utf-8"),
                     "attributes-natural-language": c.values(c.LANGUAGE, "en"),
                     "printer-uri": c.values(c.URI, uri)}
        groups = [(c.OPERATION, operation)]
        if copies is not None:
            groups.append((c.JOB, {"copies": c.values(c.INTEGER, copies)}))
        wire = c.Message((2, 0), code, 42, groups).encode()
        response = client.post("http://testserver:8631" + path, content=wire,
                               headers={"Content-Type": "application/ipp"})
        return c.decode(io.BytesIO(response.content))

    with TestClient(listener_app(app, app.state.ipp, config.ipp_port)) as client:
        assert client.get(f"/api/printers/{COLOR_NAME} (IPP)/capabilities").json()["max_copies"] == 3
        attributes = ipp(client, 11).groups[1][1]
        assert attributes["copies-supported"][0].data == (1, 3)
        assert ipp(client, 2, copies=4).code == 0x040B
        assert ipp(client, 5, copies=4).code == 0x040B
        assert all(code == 11 for code in calls)
        assert client.get("/api/jobs").json() == []


def test_local_ipp_capabilities_reject_excess(tmp_path):
    config = Config(upload_dir=tmp_path, backend="mock", max_copies=3, ipp_enabled=True)
    app = create_app(config)
    path = "/ipp/print/" + slug(COLOR_NAME)
    operation = {"attributes-charset": c.values(c.CHARSET, "utf-8"),
                 "attributes-natural-language": c.values(c.LANGUAGE, "en"),
                 "printer-uri": c.values(c.URI, "ipp://testserver:8631" + path)}
    with TestClient(listener_app(app, app.state.ipp, config.ipp_port)) as client:
        def call(code, attrs=None):
            groups = [(c.OPERATION, operation)]
            if attrs:
                groups.append((c.JOB, attrs))
            wire = c.Message((2, 0), code, 42, groups).encode()
            response = client.post("http://testserver:8631" + path, content=wire,
                                   headers={"Content-Type": "application/ipp"})
            return c.decode(io.BytesIO(response.content))

        assert call(11).groups[1][1]["copies-supported"][0].data == (1, 3)
        assert call(4, {"copies": c.values(c.INTEGER, 3)}).code == 0
        assert call(2, {"copies": c.values(c.INTEGER, 4)}).code == 0x040B
        assert client.get("/api/jobs").json() == []
