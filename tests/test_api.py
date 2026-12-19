import io
import os
import time

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from server.app import create_app
from server.backends.mock import COLOR_NAME, MONO_NAME
from server.config import Config, TTL_SECONDS


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(Config(upload_dir=tmp_path, backend="mock"))) as client:
        yield client


def image_bytes(fmt, size=(120, 60), **kwargs):
    buffer = io.BytesIO()
    with Image.new("RGB", size, "red") as image:
        image.save(buffer, fmt, **kwargs)
    return buffer.getvalue()


def upload(client, name, data):
    return client.post("/api/files", files={"file": (name, data)})


def payload(metadata, printer=COLOR_NAME, **settings):
    return dict(file_id=metadata["file_id"], printer=printer, settings=dict(paper_id=9, **settings))


def test_printers(client):
    printers = client.get("/api/printers").json()
    assert [p["name"] for p in printers] == [COLOR_NAME, MONO_NAME]
    color = client.get(f"/api/printers/{COLOR_NAME}/capabilities").json()
    mono = client.get(f"/api/printers/{MONO_NAME}/capabilities").json()
    assert color["duplex"] and color["color"]
    assert {p["name"] for p in color["papers"]} == {"A4", "A3", "Letter", "4x6"}
    assert len(color["bins"]) > 1
    assert not mono["duplex"] and not mono["color"]
    assert client.get("/api/printers/missing/capabilities").status_code == 404


def test_exif_mono_preview_and_mock_print(client, tmp_path):
    exif = Image.Exif()
    exif[274] = 6
    response = upload(client, "photo.jpg", image_bytes("JPEG", dpi=(100, 200), exif=exif))
    assert response.status_code == 200, response.text
    metadata = response.json()
    assert metadata["page_sizes_mm"][0] == pytest.approx([7.62, 30.48])
    body = payload(metadata, dpi=300, color="mono", copies=2, fit="fill")
    response = client.post("/api/preview", json=body)
    assert response.status_code == 200, response.text
    preview = response.json()
    page, = preview["pages"]
    assert page["landscape"] is False
    with Image.open(io.BytesIO(client.get(page["url"]).content)) as image:
        assert image.mode == "L"
        assert image.size == (909, 1286)
        assert image.getpixel((0, 0)) == 255
        preview_center = image.getpixel((image.width // 2, image.height // 2))
        assert preview_center < 255
    response = client.post("/api/print", json=body)
    assert response.status_code == 200, response.text
    job_id = response.json()["job_id"]
    assert response.json()["spool_job_ids"] == []
    output = sorted((tmp_path / "out" / job_id).glob("*.png"))
    assert len(output) == 2
    with Image.open(output[0]) as image:
        assert image.size == (2480, 3508)
        assert image.getpixel((image.width // 2, image.height // 2)) == preview_center
    job, = client.get("/api/jobs").json()
    assert job["job_id"] == job_id and job["status"] == "done" and job["pages"] == 1
    assert client.delete(f"/api/jobs/{job_id}").status_code == 409
    assert client.delete(f"/api/files/{metadata['file_id']}").status_code == 200
    assert client.post("/api/preview", json=body).status_code == 404


def test_pdf_with_mixed_orientation_and_page_selection(client):
    buffer = io.BytesIO()
    with Image.new("RGB", (72, 144), "red") as portrait, Image.new("RGB", (144, 72), "blue") as landscape:
        portrait.save(buffer, "PDF", save_all=True, append_images=[landscape])
    response = upload(client, "mixed.pdf", buffer.getvalue())
    assert response.status_code == 200, response.text
    metadata = response.json()
    assert metadata["kind"] == "pdf"
    assert metadata["page_sizes_mm"][1] == pytest.approx([50.8, 25.4])
    response = client.post("/api/preview", json=payload(metadata, page_ranges="1-2"))
    assert response.status_code == 200, response.text
    preview = response.json()
    assert preview["sheet"]["height_mm"] == 297
    assert [page["landscape"] for page in preview["pages"]] == [False, True]
    response = client.post("/api/preview", json=payload(metadata, page_ranges="2"))
    assert response.json()["pages"][0]["index"] == 2
    assert response.json()["sheet"]["width_mm"] == 297
    bad = client.post("/api/print", json=payload(metadata, printer=MONO_NAME, duplex="long"))
    assert bad.status_code == 400 and "双面" in bad.json()["detail"]


def test_heic_and_invalid_files(client):
    response = upload(client, "photo.heic", image_bytes("HEIF"))
    assert response.status_code == 200, response.text
    assert response.json()["page_sizes_mm"][0] == pytest.approx([10.16, 5.08])
    assert upload(client, "invalid.png", b"broken").status_code == 400
    assert upload(client, "invalid.pdf", b"broken").status_code == 400
    assert upload(client, "invalid.txt", b"broken").status_code == 415


def test_login_limit_and_cleanup(tmp_path):
    config = Config(upload_dir=tmp_path, backend="mock", password="打印", max_upload_mb=1)
    with TestClient(create_app(config)) as client:
        assert client.get("/api/printers").status_code == 401
        assert client.post("/api/login", json={"password": "wrong"}).status_code == 401
        login = client.post("/api/login", json={"password": "打印"})
        assert login.json() == {"ok": True}
        assert "HttpOnly" in login.headers["set-cookie"]
        assert client.get("/api/printers").status_code == 200
        assert upload(client, "large.png", b"x" * (1024 * 1024 + 1)).status_code == 413
        assert upload(client, "large.png", b"x" * (1024 * 1024 + 65537)).status_code == 413
        metadata = upload(client, "photo.png", image_bytes("PNG")).json()
        preview = client.post("/api/preview", json=payload(metadata)).json()
        stale_dirs = [tmp_path / "files" / metadata["file_id"],
                      tmp_path / "previews" / preview["preview_id"]]
        expired = time.time() - TTL_SECONDS - 60
        for directory in stale_dirs:
            os.utime(directory, (expired, expired))
        assert client.get(preview["pages"][0]["url"]).status_code == 404
        assert client.post("/api/preview", json=payload(metadata)).status_code == 404
    with TestClient(create_app(config)):
        assert not any(directory.exists() for directory in stale_dirs)


def test_static_files_revalidate_with_no_cache(client):
    for path in ("/", "/index.html", "/app.js", "/style.css"):
        response = client.get(path)
        assert response.status_code == 200, path
        assert response.headers.get("cache-control") == "no-cache", path
        assert response.headers.get("etag"), path
        assert response.headers.get("last-modified"), path
    # 协商缓存仍然有效：带 ETag 重新请求返回 304，且仍声明 no-cache
    first = client.get("/app.js")
    etag = first.headers["etag"]
    revalidated = client.get("/app.js", headers={"If-None-Match": etag})
    assert revalidated.status_code == 304
    assert revalidated.headers.get("cache-control") == "no-cache"


def test_virtual_printers_hidden_from_web_api(client):
    from server.backends.mock import VIRTUAL_NAME
    from server.printer_filter import filter_printers, is_virtual_printer

    # 规则：名称/驱动/端口命中虚拟队列；原生 IPP 别名保留
    assert is_virtual_printer({"name": "Microsoft Print to PDF"})
    assert is_virtual_printer({"name": "Fax"})
    assert is_virtual_printer({"name": "Queue A", "driver": "Remote Desktop Easy Print"})
    assert is_virtual_printer({"name": "Queue B", "port": "PORTPROMPT:"})
    assert is_virtual_printer({"name": "Queue C", "port": "SHRFAX:"})
    assert is_virtual_printer({"name": "Queue D", "port": "nul:"})
    assert not is_virtual_printer({"name": "EPSON L15160 Series", "driver": "EPSON L15160 Series", "port": "192.0.2.10"})
    assert not is_virtual_printer({"name": "OneNote (IPP)"})
    assert [p["name"] for p in filter_printers([{"name": "Fax"}, {"name": "OneNote (IPP)"}])] == ["OneNote (IPP)"]

    names = [p["name"] for p in client.get("/api/printers").json()]
    assert names == [COLOR_NAME, MONO_NAME] and VIRTUAL_NAME not in names

    assert client.get(f"/api/printers/{VIRTUAL_NAME}/capabilities").status_code == 404
    assert client.get(f"/api/printers/{VIRTUAL_NAME}/advanced").status_code == 404
    metadata = upload(client, "virt.png", image_bytes("PNG")).json()
    body = payload(metadata, printer=VIRTUAL_NAME)
    assert client.post("/api/preview", json=body).status_code == 404
    assert client.post("/api/print", json=body).status_code == 404


def test_show_virtual_printers_flag_and_env(tmp_path, monkeypatch):
    from server.backends.mock import VIRTUAL_NAME

    config = Config(upload_dir=tmp_path, backend="mock", show_virtual_printers=True)
    with TestClient(create_app(config)) as show_client:
        names = [p["name"] for p in show_client.get("/api/printers").json()]
    assert VIRTUAL_NAME in names and COLOR_NAME in names

    monkeypatch.delenv("WINPRINT_SHOW_VIRTUAL_PRINTERS", raising=False)
    assert Config.from_env().show_virtual_printers is False
    monkeypatch.setenv("WINPRINT_SHOW_VIRTUAL_PRINTERS", "1")
    assert Config.from_env().show_virtual_printers is True
    monkeypatch.setenv("WINPRINT_SHOW_VIRTUAL_PRINTERS", "maybe")
    with pytest.raises(ValueError):
        Config.from_env()


def test_renamed_printer_preserves_job_history_and_returns_conflict(client, monkeypatch):
    from server.backends.base import PrinterNotFound
    from server.backends.mock import MockBackend

    state = {"name": COLOR_NAME, "result": "printing"}
    real_listing = MockBackend.printers
    real_caps = MockBackend.capabilities
    cancellations = []

    def listing(self):
        return [p | {"name": state["name"], "driver": "Deli DL-750W", "model": "DL-750W"}
                if p["name"] == COLOR_NAME else p for p in real_listing(self)]

    def capabilities(self, name):
        if name in (COLOR_NAME, "大标签打印机"):
            if name != state["name"]:
                raise PrinterNotFound("打印机不存在")
            name = COLOR_NAME
        return real_caps(self, name)

    def queue(self, name):
        if name != state["name"]:
            raise PrinterNotFound("打印机不存在")
        return {41: state["result"]}

    def cancel(self, name, spool_ids):
        if name != state["name"]:
            raise LookupError("打印机不存在")
        cancellations.append((name, spool_ids))
        return True

    monkeypatch.setattr(MockBackend, "printers", listing)
    monkeypatch.setattr(MockBackend, "capabilities", capabilities)
    monkeypatch.setattr(MockBackend, "queue", queue)
    monkeypatch.setattr(MockBackend, "cancel", cancel)
    monkeypatch.setattr(MockBackend, "print_document", lambda *args: [41])
    meta = upload(client, "rename.png", image_bytes("PNG")).json()
    job_id = client.post("/api/print", json=payload(meta)).json()["job_id"]
    assert client.get(f"/api/printers/{COLOR_NAME}/label-sizes").is_success
    assert client.get("/api/jobs").json()[0]["status"] == "printing"
    state["name"] = "大标签打印机"

    for prefix in ("/api", "/api/v1"):
        printers = client.get(f"{prefix}/printers").json()
        renamed = next(printer for printer in printers if printer["name"] == "大标签打印机")
        assert (renamed["driver"], renamed["model"]) == ("Deli DL-750W", "DL-750W")
        assert all(printer["name"] != COLOR_NAME for printer in printers)
        assert client.get(f"{prefix}/printers/{COLOR_NAME}/capabilities").status_code == 404
        assert client.get(f"{prefix}/printers/{COLOR_NAME}/label-sizes").status_code == 404
        assert client.get(f"{prefix}/printers/大标签打印机/label-sizes?refresh=1").is_success
        response = client.delete(f"{prefix}/jobs/{job_id}")
        assert response.status_code == 409
        assert response.json()["detail"] == "打印机已改名或不存在，无法取消"
        assert client.delete(f"{prefix}/jobs/j_missing").status_code == 404
    assert renamed["kind"] == "label"
    assert client.get("/api/jobs").json()[0]["status"] == "unknown"
    assert client.get(f"/api/v1/jobs/{job_id}").json()["status"] == "unknown"
    assert not cancellations

    state["name"] = COLOR_NAME
    assert client.get("/api/jobs").json()[0]["status"] == "printing"
    assert client.delete(f"/api/jobs/{job_id}").status_code == 200


def test_catalog_rename_invalidates_cached_capabilities_on_name_reuse():
    from server.backends.cache import CachedBackend

    class Backend:
        name = "old"
        driver = "Driver A"
        calls = 0

        def printers(self):
            return [{"name": self.name, "driver": self.driver}]

        def capabilities(self, name):
            self.calls += 1
            return self.calls

    raw = Backend()
    backend = CachedBackend(raw)
    backend.printers()
    assert backend.capabilities("old") == 1
    raw.name = "new"
    backend.printers()
    assert backend.capabilities("new") == 2
    raw.name = "old"
    backend.printers()
    assert backend.capabilities("old") == 3
    raw.driver = "Driver B"
    backend.printers()
    assert backend.capabilities("old") == 4
