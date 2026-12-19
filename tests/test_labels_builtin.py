import json
from pathlib import Path
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient

from server.app import create_app
from server.backends.mock import MONO_NAME
from server.config import Config
from server.labels.models import BuiltinTemplate, Label
from server.labels.render import VARIABLE
from server.labels.store import TemplateStore


# LW-1000P 色带宽 → 带宽方向每边可打印下限（mm，2026-12-19 实机测得）
LW_TAPE_MARGIN = {6: 0.75, 12: 1.0, 18: 1.5, 24: 2.0}
BUILTIN_DIR = Path(__file__).resolve().parents[1] / "server" / "labels" / "builtin"


def element_bounds(element):
    if element.type == "line":
        half = element.stroke_mm / 2
        return (min(element.x_mm, element.x2_mm) - half,
                min(element.y_mm, element.y2_mm) - half,
                max(element.x_mm, element.x2_mm) + half,
                max(element.y_mm, element.y2_mm) + half)
    width, height = ((element.h_mm, element.w_mm) if element.rotate in (90, 270)
                     else (element.w_mm, element.h_mm))
    left = element.x_mm + (element.w_mm - width) / 2
    top = element.y_mm + (element.h_mm - height) / 2
    return left, top, left + width, top + height


@pytest.mark.parametrize(("rotate", "bounds"), [
    (0, (5, 6, 25, 16)), (90, (10, 1, 20, 21)),
])
def test_builtin_frame_bounds(rotate, bounds):
    label = Label.model_validate({"name": "frame", "width_mm": 40, "height_mm": 30,
                                  "elements": [{"id": "border", "type": "frame",
                                                "x_mm": 5, "y_mm": 6, "w_mm": 20, "h_mm": 10,
                                                "rotate": rotate, "pattern": "dots"}]})
    assert element_bounds(label.elements[0]) == bounds


@pytest.fixture(scope="module")
def builtin_client(tmp_path_factory):
    with TestClient(create_app(Config(upload_dir=tmp_path_factory.mktemp("builtin"), backend="mock"))) as client:
        yield client


@pytest.mark.parametrize("path", sorted(BUILTIN_DIR.glob("*.json")), ids=lambda path: path.stem)
def test_builtin_library_contents(path, builtin_client):
    template = BuiltinTemplate.model_validate_json(path.read_text(encoding="utf-8"))
    assert template.id == path.stem, path.name
    data = template.label.model_dump(mode="json")
    identifier = f"builtin:{template.id}"
    listing = builtin_client.get("/api/labels/templates").json()
    entry = next(item for item in listing if item["id"] == identifier)
    assert entry["builtin"] and entry["sample_variables"] == template.sample_variables
    assert builtin_client.get(f"/api/labels/templates/{identifier}").json() == data
    used = set(VARIABLE.findall(json.dumps(data, ensure_ascii=False)))
    assert used <= template.sample_variables.keys(), f"{path.name}: 缺少示例变量 {used - template.sample_variables.keys()}"
    lw = any("LW-1000P" in name for name in template.recommended_printers)
    label_w, label_h = template.label.width_mm, template.label.height_mm
    short, long_ = sorted((label_w, label_h))
    # 只允许家里现有耗材（server/labels/builtin/README.md）
    for printer in template.recommended_printers:
        if "DL-720C" in printer:
            assert (short, long_) == (40, 50), f"{path.name}: DL-720C 只有 50×40 标签纸"
        elif "DL-750W" in printer:
            assert (short, long_) == (100, 100), f"{path.name}: DL-750W 只有 100×100 标签纸"
        elif "TM-C3520" in printer:
            assert 30 in (label_w, label_h) and 25 <= long_ <= 120, f"{path.name}: TM-C3520 是 30mm 连续纸"
        elif "LW-1000P" in printer:
            assert short in LW_TAPE_MARGIN and 10 <= long_ <= 2300, f"{path.name}: LW 只有 6/12/18/24mm 色带"
        else:
            raise AssertionError(f"{path.name}: 未知推荐打印机 {printer}")
    for element in template.label.elements:
        assert element.type != "image", f"{path.name}: 不允许内置图片"
        if element.type == "text":
            assert element.font_size_pt >= 6, f"{path.name}: {element.id} 字号小于 6pt"
        left, top, right, bottom = element_bounds(element)
        required = 3 if element.type in ("barcode", "qrcode") else 2
        tape = LW_TAPE_MARGIN.get(short) if lw else None
        horizontal = tape if tape is not None and label_w <= label_h else required
        vertical = tape if tape is not None and label_h < label_w else required
        assert (left >= horizontal - 1e-8 and top >= vertical - 1e-8
                and right <= template.label.width_mm - horizontal + 1e-8
                and bottom <= template.label.height_mm - vertical + 1e-8), (
                    f"{path.name}: {element.id} 距标签边不足")
    response = builtin_client.post("/api/labels/render", json={
        "label": data, "variables": template.sample_variables})
    assert response.status_code == 200, f"{path.name}: {response.text}"
    warnings = json.loads(unquote(response.headers["x-label-warnings"]))
    assert all(warning.startswith("条码") and "仅为预览" in warning for warning in warnings), (
        f"{path.name}: {warnings}")
    response = builtin_client.post("/api/v1/labels/render", json={
        "template_id": identifier, "variables": template.sample_variables})
    assert response.status_code == 200, f"{path.name}: {response.text}"
    response = builtin_client.post("/api/labels/render", json={
        "template_id": identifier, "variables": template.sample_variables})
    assert response.status_code == 200, f"{path.name}: {response.text}"


def test_builtin_template_routes_and_read_only(tmp_path, monkeypatch, caplog):
    builtin_dir = tmp_path / "builtin"
    builtin_dir.mkdir()
    label = {"version": 1, "name": "内置", "width_mm": 50, "height_mm": 30, "elements": [
        {"id": "name", "type": "text", "x_mm": 5, "y_mm": 5,
         "w_mm": 35, "h_mm": 10, "text": "{{name}}"}]}
    item = {"id": "test-label", "category": "通用", "description": "测试",
            "recommended_printers": ["测试机"], "sample_variables": {"name": "示例"}, "label": label}
    path = builtin_dir / "test-label.json"
    path.write_text(json.dumps(item, ensure_ascii=False), encoding="utf-8")
    (builtin_dir / "invalid.json").write_text("{", encoding="utf-8")
    (builtin_dir / "wrong-name.json").write_text(json.dumps(item, ensure_ascii=False), encoding="utf-8")
    invalid_label = item | {"id": "bad-label", "label": label | {"width_mm": -1}}
    (builtin_dir / "bad-label.json").write_text(json.dumps(invalid_label, ensure_ascii=False), encoding="utf-8")
    initialize = TemplateStore.__init__
    monkeypatch.setattr(TemplateStore, "__init__", lambda self, root: initialize(self, root, builtin_dir))
    config = Config(upload_dir=tmp_path / "data", backend="mock", api_token="secret")
    with TestClient(create_app(config)) as client:
        headers = {"Authorization": "Bearer secret"}
        builtin_id = "builtin:test-label"
        user_id = client.post("/api/labels/templates", json=label).json()["id"]
        rows = client.get("/api/labels/templates").json()
        assert [row["id"] for row in rows] == [user_id, builtin_id]
        assert rows[0]["builtin"] is False
        assert rows[1] == {
            "id": builtin_id, "name": "内置", "width_mm": 50, "height_mm": 30,
            "updated_at": rows[1]["updated_at"], "builtin": True, "category": "通用",
            "description": "测试", "recommended_printers": ["测试机"], "recommended_printer_names": [],
            "sample_variables": {"name": "示例"}}
        assert client.get("/api/v1/labels/templates").status_code == 401
        assert client.get("/api/v1/labels/templates", headers=headers).json() == rows
        v1_id = client.post("/api/v1/labels/templates", headers=headers, json=label).json()["id"]
        assert client.put(f"/api/v1/labels/templates/{v1_id}", headers=headers, json=label).status_code == 200
        assert client.delete(f"/api/v1/labels/templates/{v1_id}", headers=headers).status_code == 200
        for prefix, auth in (("/api/labels", {}), ("/api/v1/labels", headers)):
            endpoint = f"{prefix}/templates/{builtin_id}"
            assert client.get(endpoint, headers=auth).json()["name"] == "内置"
            for response in (client.put(endpoint, headers=auth, json=label), client.delete(endpoint, headers=auth)):
                assert response.status_code == 403 and response.json()["detail"] == "内置模板不可修改"
            assert client.get(f"{prefix}/templates/builtin:missing", headers=auth).status_code == 404
        render = client.post("/api/v1/labels/render", headers=headers,
                             json={"template_id": builtin_id, "variables": {"name": "示例"}})
        assert render.status_code == 200
        assert client.post("/api/labels/render", json={
            "template_id": user_id, "variables": {"name": "示例"}}).status_code == 200
        assert client.post("/api/labels/render", json={"label": label, "template_id": builtin_id}).status_code == 422
        result = client.post("/api/v1/labels/print", headers=headers,
                             json={"printer": MONO_NAME, "template_id": builtin_id,
                                   "variables": {"name": "示例"}})
        assert result.status_code == 200, result.text
        assert json.loads(path.read_text(encoding="utf-8")) == item
        assert list((tmp_path / "data" / "labels").glob("*.json")) == [
            tmp_path / "data" / "labels" / f"{user_id}.json"]
    assert all(name in caplog.text for name in ("invalid.json", "wrong-name.json", "bad-label.json"))


def test_builtin_recommendations_resolve_renamed_queues(tmp_path, monkeypatch):
    from server.backends.mock import MockBackend

    queues = [
        ("小标签打印机", "Deli DL-720C"),
        ("大标签打印机", "Deli DL-750W"),
        ("彩色标签打印机", "EPSON TM-C3520 Ver2"),
        ("色带标签打印机", "EPSON LW-1000P(Network)"),
    ]
    monkeypatch.setattr(MockBackend, "printers", lambda self: [
        {"name": name, "driver": driver, "default": False, "status": "ready"}
        for name, driver in queues
    ])
    with TestClient(create_app(Config(backend="mock", upload_dir=tmp_path))) as client:
        for path in ("/api/labels/templates", "/api/v1/labels/templates"):
            templates = client.get(path).json()
            for queue, model in queues:
                matches = [item for item in templates if model in item.get("recommended_printers", [])]
                assert matches
                assert all(queue in item["recommended_printer_names"] for item in matches)
                assert not any(queue in item["recommended_printer_names"] for item in templates
                               if item not in matches)
