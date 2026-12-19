import io
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from fastapi.testclient import TestClient
from PIL import Image

from server.app import create_app
from server.backends.base import software_runs
from server.backends.mock import COLOR_NAME, MockBackend
from server.backends.win32_values import paper_sizes, printer_status, resolutions, supported_default
from server.config import Config, prioritize_printers
from server.ipp.printer import selected_printers, slug
from server.layout import Rect, Settings, Sheet, landscape_for, rotated_origin, rotated_printable_sheet


def test_windows_capability_values_and_defaults():
    papers = paper_sizes([9, 310, 44], ["A4\0", "roll", "invalid"], [
        {"x": 2100, "y": 2970}, {"x": 40, "y": 2100}, {"x": 0, "y": 0},
    ])
    assert [p["id"] for p in papers] == [9, 310] and papers[-1]["width_mm"] == 4
    assert resolutions([{"xdpi": 203, "ydpi": 300}, {"xdpi": 0, "ydpi": 300}]) == [[203, 300]]
    assert supported_default(310, papers) == 310
    assert supported_default(999, papers, 9) == 9
    assert supported_default(999, []) is None
    assert printer_status(0, 0x400) == "offline"
    assert printer_status(0) == "ready"


def test_duplex_copies_and_rotation():
    settings = Settings(paper_id=9, duplex="long", copies=2, collate=False)
    assert list(software_runs([1, 2, 3, 4, 5], settings)) == [
        [1, 2, 1, 2], [3, 4, 3, 4], [5], [5],
    ]
    collated = settings.model_copy(update={"collate": True})
    assert list(software_runs([1, 2, 3], collated)) == [[1, 2, 3], [1, 2, 3]]
    sheet = Sheet(210, 297, Rect(5, 4, 199, 283))
    view = rotated_printable_sheet(sheet)
    assert view == Sheet(297, 210, Rect(10, 5, 283, 199))
    assert rotated_origin(10, 5, 283, 297) == (5, 4)
    assert landscape_for((80, 20), settings, (80, 30)) is False
    assert landscape_for((20, 80), settings, (80, 30)) is True


def _image(format="PNG"):
    file = io.BytesIO()
    with Image.new("RGB", (12, 16), "red") as first:
        if format == "MPO":
            with Image.new("RGB", (16, 12), "blue") as second:
                first.save(file, format, save_all=True, append_images=[second])
        else:
            first.save(file, format)
    return file.getvalue()


def test_mpo_upload(tmp_path):
    with TestClient(create_app(Config(backend="mock", upload_dir=tmp_path))) as client:
        response = client.post("/api/files", files={"file": ("portrait.jpeg", _image("MPO"))})
        assert response.status_code == 200 and response.json()["pages"] == 1


def test_print_holds_only_its_file_lease(tmp_path, monkeypatch):
    started, proceed = Event(), Event()

    def slow_print(*args):
        started.set()
        assert proceed.wait(5)
        return []

    monkeypatch.setattr(MockBackend, "print_document", slow_print)
    with TestClient(create_app(Config(backend="mock", upload_dir=tmp_path))) as client:
        first, second = [
            client.post("/api/files", files={"file": (f"{i}.png", _image())}).json()["file_id"]
            for i in range(2)
        ]
        body = {"file_id": first, "printer": COLOR_NAME, "settings": {"paper_id": 9, "dpi": 300}}
        with ThreadPoolExecutor() as executor:
            future = executor.submit(client.post, "/api/print", json=body)
            assert started.wait(3)
            try:
                assert executor.submit(client.delete, f"/api/files/{second}").result(timeout=2).status_code == 200
                assert client.delete(f"/api/files/{first}").status_code == 409
            finally:
                proceed.set()
            assert future.result(timeout=2).status_code == 200
        assert client.delete(f"/api/files/{first}").status_code == 200


def test_prefers_epson_without_exposing_virtual_printers(monkeypatch, tmp_path):
    names = ("Microsoft Print to PDF", "Epson L15160 Series", "Label")
    printers = [dict(name=name, default=i == 0, status="ready", comment="", location="", jobs=0)
                for i, name in enumerate(names)]
    monkeypatch.setattr(MockBackend, "printers", lambda self: printers)
    with TestClient(create_app(Config(backend="mock", upload_dir=tmp_path))) as client:
        actual = client.get("/api/printers").json()
    assert actual[0]["name"] == names[1] and actual[0]["default"]
    assert sum(item["default"] for item in actual) == 1
    backend = MockBackend(tmp_path)
    assert list(selected_printers(backend, None, "L15160")) == [slug(names[1]), slug(names[2])]
    assert list(selected_printers(backend, (names[2],), "L15160")) == [slug(names[2])]
    assert prioritize_printers(printers, "unavailable") == printers


def test_windows_devmode_fallback_and_driver_normalization():
    from types import SimpleNamespace

    from server.backends.win32_values import driver_devmode, merged_fields

    def factory(extra=0):
        return SimpleNamespace(Size=220, DriverExtra=extra, Fields=1, PrintQuality=-4)

    allocated = []

    def populate(mode):
        allocated.append(mode)
        return 1

    current = factory(32)
    assert driver_devmode(current, 252, factory, populate) is current
    assert not allocated
    assert driver_devmode(None, 252, factory, populate).DriverExtra == 32
    assert driver_devmode(current, 280, factory, populate).DriverExtra == 60
    assert merged_fields(current, [("PrintQuality", 1, 600), ("YResolution", 2, 600)]) == [
        ("PrintQuality", 1, 600), ("YResolution", 2, 600),
    ]


def test_extremely_long_stock_is_rendered_in_bands():
    from server.layout import render_bands

    class ImageDocument:
        sizes = [(8, 10)]

        def render_page(self, page, dpi, max_pixels):
            return Image.new("RGB", (8, 10), "red")

    sheet = Sheet(8, 6000, Rect(1, 1, 6, 5998))
    settings = Settings(paper_id=9, fit="actual", align="top-left")
    height = 0
    for strip in render_bands(ImageDocument(), 1, sheet, settings, 72, 72):
        assert strip.width == 23 and strip.height <= 256
        if height == 0:
            assert strip.getpixel((5, 5)) == (255, 0, 0)
            assert strip.getpixel((0, 0)) == (255, 255, 255)
        height += strip.height
    assert height == round(6000*72/25.4)


def test_geometry_tolerance_and_feed_direction():
    from server.backends.win32_values import geometry_matches
    assert geometry_matches((104.5, 154.9), (101.6, 152.4))
    assert not geometry_matches((152.4, 101.6), (101.6, 152.4))
    assert not geometry_matches((215.9, 279.4), (210, 297))


def test_capability_refresh_invalidates_geometry(tmp_path, monkeypatch):
    calls = []
    original = MockBackend.sheet

    def counted(self, *args):
        calls.append(args)
        return original(self, *args)

    monkeypatch.setattr(MockBackend, "sheet", counted)
    with TestClient(create_app(Config(backend="mock", upload_dir=tmp_path))) as client:
        file = client.post("/api/files", files={"file": ("photo.png", _image())}).json()["file_id"]
        body = {"file_id": file, "printer": COLOR_NAME, "settings": {"paper_id": 9}}
        assert client.post("/api/preview", json=body).is_success
        assert client.post("/api/preview", json=body).is_success
        assert len(calls) == 1
        assert client.get(f"/api/printers/{COLOR_NAME}/capabilities?refresh=1").is_success
        assert client.post("/api/preview", json=body).is_success
        assert len(calls) == 2
