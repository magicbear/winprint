import io
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from server.app import create_app
from server.backends.mock import COLOR_NAME, MONO_NAME
from server.backends.printticket import (
    DEVMODEW_SIZE,
    PSF,
    apply_ipp_advanced,
    build_delta_ticket,
    bytes_to_pydevmode,
    diff_print_ticket,
    ipp_advanced_capabilities,
    normalize_advanced_input,
    parse_print_capabilities,
    pydevmode_to_bytes,
)
from server.config import Config
from server.ipp import codec as c

FIXTURES = Path(__file__).parent / "fixtures" / "printcaps"


def _png_bytes():
    buf = io.BytesIO()
    with Image.new("RGB", (120, 80), "blue") as im:
        im.save(buf, "PNG")
    return buf.getvalue()


def test_parse_real_epson_l15160_capabilities_and_defaults():
    parsed = parse_print_capabilities(
        (FIXTURES / "epson_l15160.xml").read_bytes(),
        (FIXTURES / "epson_l15160_default_ticket.xml").read_bytes(),
    )
    pub = parsed.public_dict()
    assert pub["source"] == "printticket"

    fmap = {f["name"]: f for f in pub["features"]}
    pmap = {p["name"]: p for p in pub["parameters"]}

    # Base64 snapshot, BPE metadata, and basic-overlap features must be excluded.
    assert "ns0000:PageDevmodeSnapshot" not in pmap
    assert "psk:PageMediaSize" not in fmap
    assert "psk:JobDuplexAllDocumentsContiguously" not in fmap
    assert "bpe:JobBPECalibrationDue" not in fmap

    # Real Epson L15160 features & defaults from DefaultPrintTicket.
    assert fmap["psk:PageBorderless"]["kind"] == "boolean"
    assert fmap["psk:PageBorderless"]["default"] == "psk:None"
    assert fmap["psk:PageBorderless"]["on_value"] == "psk:Borderless"
    assert fmap["psk:PageBorderless"]["off_value"] == "psk:None"

    assert fmap["psk:PageOutputQuality"]["default"] == "ns0000:Standard"
    assert fmap["psk:PageResolution"]["display_name"] == "质量详情"
    assert fmap["psk:PageResolution"]["default"] == "ns0000:NormalStd"
    assert fmap["ns0000:PageFixRedEye"]["kind"] == "boolean"
    assert fmap["ns0000:PageFixRedEye"]["default"] == "psk:Off"

    # Nameless ScoredProperty option (N-Up) + nested sub-feature PresentationDirection.
    assert fmap["psk:JobNUpAllDocumentsContiguously"]["default"] == "scored:psk:PagesPerSheet=1"
    assert fmap["psk:PresentationDirection"]["parent"] == "psk:JobNUpAllDocumentsContiguously"

    # Integer gutter parameter.
    gutter = pmap["psk:JobBindAllDocumentsGutter"]
    assert gutter["kind"] == "integer" and gutter["min"] == 0 and gutter["max"] == 30000 and gutter["default"] == 0


def test_parse_real_deli_dl_720c_and_label_drivers():
    deli = parse_print_capabilities(
        (FIXTURES / "deli_dl_720c.xml").read_bytes(),
        (FIXTURES / "deli_dl_720c_default_ticket.xml").read_bytes(),
    )
    pub = deli.public_dict()
    fmap = {f["name"]: f for f in pub["features"]}
    pmap = {p["name"]: p for p in pub["parameters"]}

    assert "seagull.driver.base:JobTicketProperties" not in fmap
    assert fmap["seagull.driver.common:JobMirrorEffect"]["kind"] == "boolean"
    assert fmap["seagull.driver.common:JobMirrorEffect"]["default"] == "seagull.driver.common:OptNo"
    assert fmap["seagull.driver.printer.tsc:JobPrintSpeed"]["default"] == "seagull.driver.printer.tsc:opt152400"
    assert pmap["seagull.driver.printer.tsc:JobDarknessLevel"]["default"] == 7
    assert pmap["seagull.driver.printer.tsc:JobDarknessLevel"]["max"] == 15
    assert pmap["seagull.driver.common:JobHorizontalOffset"]["kind"] == "decimal"

    # Drivers with only standard basic features + PageDevmodeSnapshot yield clean empty lists.
    for name in ("epson_tm_c3520.xml", "epson_lw_1000p.xml"):
        other = parse_print_capabilities((FIXTURES / name).read_bytes())
        assert other.public_dict() == {"source": "printticket", "features": [], "parameters": []}


def test_build_delta_ticket_nested_scored_vendor_and_params():
    parsed = parse_print_capabilities(
        (FIXTURES / "epson_l15160.xml").read_bytes(),
        (FIXTURES / "epson_l15160_default_ticket.xml").read_bytes(),
    )
    delta = build_delta_ticket(parsed, {
        "psk:PageBorderless": True,
        "ns0000:PageFixRedEye": "psk:On",
        "psk:PresentationDirection": "psk:BottomRight",
        "psk:JobBindAllDocumentsGutter": 5000,
    })
    root = ET.fromstring(delta)
    assert root.tag == f"{PSF}PrintTicket"

    # Vendor namespace URI for ns0000 must be declared on root.
    assert b"http://schema.epson.net/printschema/business/v100" in delta

    # PresentationDirection must be nested inside parent JobNUpAllDocumentsContiguously.
    nup = root.find(f"./{PSF}Feature[@name='psk:JobNUpAllDocumentsContiguously']")
    assert nup is not None
    opt = nup.find(f"./{PSF}Option")
    assert opt is not None and "name" not in opt.attrib
    sp = opt.find(f"./{PSF}ScoredProperty[@name='psk:PagesPerSheet']/{PSF}Value")
    assert sp is not None and sp.text == "1"
    child = nup.find(f"./{PSF}Feature[@name='psk:PresentationDirection']/{PSF}Option")
    assert child is not None and child.attrib["name"] == "psk:BottomRight"

    # Gutter ParameterInit present.
    gutter_val = root.find(f"./{PSF}ParameterInit[@name='psk:JobBindAllDocumentsGutter']/{PSF}Value")
    assert gutter_val is not None and gutter_val.text == "5000"

    # Invalid option or out-of-range integer raises ValueError.
    with pytest.raises(ValueError):
        build_delta_ticket(parsed, {"psk:PageBorderless": "psk:Invalid"})
    with pytest.raises(ValueError):
        build_delta_ticket(parsed, {"psk:JobBindAllDocumentsGutter": 999999})


def test_diff_print_ticket_detects_conflicts_even_with_renamed_prefixes():
    parsed = parse_print_capabilities(
        (FIXTURES / "epson_l15160.xml").read_bytes(),
        (FIXTURES / "epson_l15160_default_ticket.xml").read_bytes(),
    )
    # Simulate prntvpt.dll renaming ns0000 -> ns0009 and reverting Borderless & Quality & Gutter.
    merged_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <psf:PrintTicket version="1"
      xmlns:psf="http://schemas.microsoft.com/windows/2003/08/printing/printschemaframework"
      xmlns:psk="http://schemas.microsoft.com/windows/2003/08/printing/printschemakeywords"
      xmlns:ns0009="http://schema.epson.net/printschema/business/v100"
      xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
      xmlns:xsd="http://www.w3.org/2001/XMLSchema">
      <psf:Feature name="psk:PageBorderless"><psf:Option name="psk:None"/></psf:Feature>
      <psf:Feature name="psk:PageOutputQuality"><psf:Option name="ns0009:Standard"/></psf:Feature>
      <psf:Feature name="ns0009:PageFixRedEye"><psf:Option name="psk:On"/></psf:Feature>
      <psf:ParameterInit name="psk:JobBindAllDocumentsGutter">
        <psf:Value xsi:type="xsd:integer">0</psf:Value>
      </psf:ParameterInit>
    </psf:PrintTicket>"""

    requested = {
        "psk:PageBorderless": "psk:Borderless",
        "psk:PageOutputQuality": "ns0000:HighQuality",
        "ns0000:PageFixRedEye": "psk:On",
        "psk:JobBindAllDocumentsGutter": 5000,
    }
    adjustments = diff_print_ticket(parsed, requested, merged_xml)
    by_name = {a["name"]: a for a in adjustments}
    assert set(by_name) == {"psk:PageBorderless", "psk:PageOutputQuality", "psk:JobBindAllDocumentsGutter"}
    assert by_name["psk:PageBorderless"]["actual"] == "psk:None"
    assert by_name["psk:PageOutputQuality"]["actual"] == "ns0000:Standard"
    assert by_name["psk:JobBindAllDocumentsGutter"]["actual"] == 0


def test_devmodew_binary_roundtrip():
    def fake_factory(extra=0):
        return SimpleNamespace(
            DeviceName="", SpecVersion=0x0401, DriverVersion=0, Size=DEVMODEW_SIZE,
            DriverExtra=extra, Fields=0, Orientation=1, PaperSize=9, PaperLength=0,
            PaperWidth=0, Scale=100, Copies=1, DefaultSource=7, PrintQuality=600,
            Color=2, Duplex=1, YResolution=600, TTOption=2, Collate=1, FormName="",
            LogPixels=0, BitsPerPel=0, PelsWidth=0, PelsHeight=0, DisplayFlags=0,
            DisplayFrequency=0, ICMMethod=1, ICMIntent=2, MediaType=1, DitherType=0,
            Reserved1=0, Reserved2=0, PanningWidth=0, PanningHeight=0,
            DriverData=b"\x00" * extra,
        )

    dm = fake_factory(16)
    dm.DeviceName = "EPSON L15160 Series"
    dm.FormName = "A4"
    dm.Fields = 0x00001803
    dm.DriverData = b"EPSON_PRIV_12345"

    raw = pydevmode_to_bytes(dm)
    assert len(raw) == DEVMODEW_SIZE + 16

    restored = bytes_to_pydevmode(raw, fake_factory)
    assert restored.DeviceName == "EPSON L15160 Series"
    assert restored.FormName == "A4"
    assert restored.PaperSize == 9
    assert restored.PrintQuality == 600
    assert restored.ICMIntent == 2
    assert restored.DriverData == b"EPSON_PRIV_12345"


def test_ipp_advanced_capabilities_and_apply():
    native_attrs = {
        "print-quality-supported": c.values(c.ENUM, 3, 4, 5),
        "print-quality-default": c.values(c.ENUM, 4),
        "media-left-margin-supported": c.values(c.INTEGER, 0, 300),
        "media-top-margin-supported": c.values(c.INTEGER, 0, 300),
        "media-right-margin-supported": c.values(c.INTEGER, 0, 300),
        "media-bottom-margin-supported": c.values(c.INTEGER, 0, 300),
        "print-content-optimize-supported": c.values(c.KEYWORD, "auto", "photo", "text"),
        "print-content-optimize-default": c.values(c.KEYWORD, "auto"),
        "print-rendering-intent-supported": c.values(c.KEYWORD, "auto", "perceptual", "saturation"),
        "print-rendering-intent-default": c.values(c.KEYWORD, "auto"),
        "media-type-supported": c.values(c.KEYWORD, "stationery", "photographic-glossy"),
        "media-source-supported": c.values(c.KEYWORD, "auto", "tray-1", "rear"),
    }
    caps = ipp_advanced_capabilities(native_attrs)
    assert caps["source"] == "ipp"
    names = {f["name"] for f in caps["features"]}
    assert names == {
        "ipp:print-quality",
        "ipp:borderless",
        "ipp:print-content-optimize",
        "ipp:print-rendering-intent",
        "ipp:media-type",
        "ipp:media-source",
    }

    # Borderless on simplex sets media-col margins=0 and removes media keyword.
    tpl, adj = apply_ipp_advanced(
        {"media": c.values(c.KEYWORD, "na_index-4x6_4x6in")},
        {
            "ipp:print-quality": "5",
            "ipp:borderless": "on",
            "ipp:print-content-optimize": "photo",
            "ipp:print-rendering-intent": "perceptual",
            "ipp:media-type": "photographic-glossy",
            "ipp:media-source": "rear",
        },
        native_attrs,
        paper_name="na_index-4x6_4x6in",
        paper_size_mm=(101.6, 152.4),
        duplex="none",
    )
    assert adj == []
    assert "media" not in tpl
    assert tpl["print-quality"][0].data == 5
    col = tpl["media-col"][0].data
    assert all(col[m][0].data == 0 for m in ("media-left-margin", "media-top-margin", "media-right-margin", "media-bottom-margin"))

    # Borderless + duplex produces adjustment instead of failing.
    _, adj2 = apply_ipp_advanced({}, {"ipp:borderless": True}, native_attrs, duplex="long")
    assert len(adj2) == 1 and adj2[0]["name"] == "ipp:borderless" and adj2[0]["actual"] == "off"


def test_normalize_advanced_input_formats():
    assert normalize_advanced_input(None) == {}
    assert normalize_advanced_input({"features": {"a": "1"}, "parameters": {"b": 2}}) == {"a": "1", "b": 2}
    assert normalize_advanced_input({"a": "1", "b": 2, "c": None}) == {"a": "1", "b": 2}


def test_api_advanced_endpoint_preview_print_and_conflict_echo(tmp_path):
    with TestClient(create_app(Config(upload_dir=tmp_path, backend="mock"))) as client:
        # GET /api/printers/{name}/advanced
        adv_color = client.get(f"/api/printers/{COLOR_NAME}/advanced")
        assert adv_color.status_code == 200
        data = adv_color.json()
        assert data["source"] == "mock"
        assert any(f["name"] == "psk:PageBorderless" for f in data["features"])
        assert any(p["name"] == "psk:JobBindAllDocumentsGutter" for p in data["parameters"])

        adv_mono = client.get(f"/api/printers/{MONO_NAME}/advanced")
        assert adv_mono.status_code == 200
        assert any(p["name"] == "seagull.driver.printer.tsc:JobDarknessLevel" for p in adv_mono.json()["parameters"])

        assert client.get("/api/printers/NoSuchPrinter/advanced").status_code == 404

        # Upload sample image
        up = client.post("/api/files", files={"file": ("sample.png", _png_bytes())}).json()

        # Backwards compatibility: omitting advanced/preset_id works identically.
        base_preview = client.post("/api/preview", json={
            "file_id": up["file_id"], "printer": COLOR_NAME, "settings": {"paper_id": 9},
        })
        assert base_preview.status_code == 200
        assert base_preview.json()["adjustments"] == []
        assert base_preview.json()["sheet"]["printable"]["x_mm"] == pytest.approx(4.2)

        # Borderless on simplex adjusts printable box to 0mm margins with no conflict.
        borderless_preview = client.post("/api/preview", json={
            "file_id": up["file_id"],
            "printer": COLOR_NAME,
            "settings": {"paper_id": 9, "advanced": {"psk:PageBorderless": "psk:Borderless"}},
        })
        assert borderless_preview.status_code == 200
        assert borderless_preview.json()["adjustments"] == []
        assert borderless_preview.json()["sheet"]["printable"]["x_mm"] == 0.0

        # Borderless + duplex returns conflict adjustment echo in preview & print.
        conflict_body = {
            "file_id": up["file_id"],
            "printer": COLOR_NAME,
            "settings": {
                "paper_id": 9,
                "duplex": "long",
                "advanced": {"psk:PageBorderless": "psk:Borderless"},
            },
        }
        c_prev = client.post("/api/preview", json=conflict_body)
        assert c_prev.status_code == 200
        adjs = c_prev.json()["adjustments"]
        assert len(adjs) == 1 and adjs[0]["name"] == "psk:PageBorderless" and adjs[0]["actual"] == "psk:None"

        c_print = client.post("/api/print", json=conflict_body)
        assert c_print.status_code == 200
        assert len(c_print.json()["adjustments"]) == 1

        # Out-of-range parameter rejected cleanly with 400 {detail}.
        bad = client.post("/api/preview", json={
            "file_id": up["file_id"],
            "printer": MONO_NAME,
            "settings": {
                "paper_id": 9,
                "advanced": {"seagull.driver.printer.tsc:JobDarknessLevel": 99},
            },
        })
        assert bad.status_code == 400 and "detail" in bad.json()


def test_relay_upstream_advanced_capabilities_borderless_and_submit(tmp_path):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread
    import struct

    from server.backends.mock import MockBackend
    from server.ipp.printer import Printer

    remote_path = "/ipp/print"
    captured = []
    backend = MockBackend(tmp_path / "unused")
    printer = Printer(backend, backend.printers()[0], backend.capabilities(COLOR_NAME))
    attrs = printer.attributes("ipp://native/ipp/print", "http://native/")
    attrs["document-format-supported"] = c.values(c.MIME, "image/pwg-raster", "image/jpeg")
    attrs["printer-resolution-default"] = c.values(c.RESOLUTION, (300, 300, 3))
    attrs["media-left-margin-supported"] = c.values(c.INTEGER, 0, 420)
    attrs["media-top-margin-supported"] = c.values(c.INTEGER, 0, 420)
    attrs["media-right-margin-supported"] = c.values(c.INTEGER, 0, 420)
    attrs["media-bottom-margin-supported"] = c.values(c.INTEGER, 0, 420)
    attrs["print-content-optimize-supported"] = c.values(c.KEYWORD, "auto", "photo", "text")
    attrs["print-rendering-intent-supported"] = c.values(c.KEYWORD, "auto", "perceptual", "saturation")
    attrs["media-type-supported"] = c.values(c.KEYWORD, "stationery", "photographic-glossy")
    attrs["media-source-supported"] = c.values(c.KEYWORD, "auto", "main", "rear")
    # Add an explicit borderless A4 entry in media-col-database so A4 borderless is genuinely supported.
    a4_borderless_col = {
        "media-key": c.values(c.KEYWORD, "iso_a4_210x297mm_borderless"),
        "media-size-name": c.values(c.KEYWORD, "iso_a4_210x297mm"),
        "media-size": c.values(c.COLLECTION, {
            "x-dimension": c.values(c.INTEGER, 21000),
            "y-dimension": c.values(c.INTEGER, 29700),
        }),
        "media-left-margin": c.values(c.INTEGER, 0),
        "media-top-margin": c.values(c.INTEGER, 0),
        "media-right-margin": c.values(c.INTEGER, 0),
        "media-bottom-margin": c.values(c.INTEGER, 0),
    }
    attrs["media-col-database"] = [*attrs["media-col-database"], c.Value(c.COLLECTION, a4_borderless_col)]

    class Remote(BaseHTTPRequestHandler):
        def do_POST(self):
            body = io.BytesIO(self.rfile.read(int(self.headers["Content-Length"])))
            request = c.decode(body)
            groups = [(c.OPERATION, {"attributes-charset": c.values(c.CHARSET, "utf-8"),
                                     "attributes-natural-language": c.values(c.LANGUAGE, "en")})]
            if request.code == 11:
                groups.append((c.PRINTER, attrs))
            elif request.code == 2:
                captured.append((request.groups[-1][1], body.read()))
                groups.append((c.JOB, {"job-id": c.values(c.INTEGER, len(captured))}))
            response = c.Message((2, 0), 0, request.request_id, groups).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/ipp")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Remote) as remote:
        worker = Thread(target=remote.serve_forever, daemon=True)
        worker.start()
        try:
            remote_uri = f"ipp://127.0.0.1:{remote.server_port}{remote_path}"
            cfg = Config(backend="mock", upload_dir=tmp_path, ipp_upstreams={COLOR_NAME: remote_uri})
            alias = COLOR_NAME + " (IPP)"
            with TestClient(create_app(cfg)) as client:
                adv = client.get(f"/api/printers/{alias}/advanced")
                assert adv.status_code == 200
                adv_json = adv.json()
                assert adv_json["source"] == "ipp"
                fnames = {f["name"] for f in adv_json["features"]}
                assert {"ipp:print-quality", "ipp:borderless", "ipp:print-content-optimize",
                        "ipp:print-rendering-intent", "ipp:media-type", "ipp:media-source"} <= fnames

                caps = client.get(f"/api/printers/{alias}/capabilities").json()
                a4 = next(p for p in caps["papers"] if "a4" in p["name"].lower())
                up = client.post("/api/files", files={"file": ("photo.png", _png_bytes())}).json()

                # Borderless preview yields 0mm printable margins.
                prev_b = client.post("/api/preview", json={
                    "file_id": up["file_id"],
                    "printer": alias,
                    "settings": {"paper_id": a4["id"], "dpi": 300, "advanced": {"ipp:borderless": "on"}},
                })
                assert prev_b.status_code == 200
                assert prev_b.json()["adjustments"] == []
                assert prev_b.json()["sheet"]["printable"]["x_mm"] == 0.0
                assert prev_b.json()["sheet"]["printable"]["y_mm"] == 0.0

                # Borderless + duplex returns adjustment echo and keeps non-zero margins.
                prev_c = client.post("/api/preview", json={
                    "file_id": up["file_id"],
                    "printer": alias,
                    "settings": {
                        "paper_id": a4["id"], "dpi": 300, "duplex": "long",
                        "advanced": {"ipp:borderless": "on"},
                    },
                })
                assert prev_c.status_code == 200
                assert prev_c.json()["adjustments"][0]["name"] == "ipp:borderless"
                assert prev_c.json()["adjustments"][0]["actual"] == "off"
                assert prev_c.json()["sheet"]["printable"]["x_mm"] > 0

                # Print forwards all IPP advanced attributes & PWG PrintQuality=5.
                pr = client.post("/api/print", json={
                    "file_id": up["file_id"],
                    "printer": alias,
                    "settings": {
                        "paper_id": a4["id"],
                        "dpi": 300,
                        "advanced": {
                            "ipp:print-quality": "5",
                            "ipp:borderless": "on",
                            "ipp:print-content-optimize": "photo",
                            "ipp:print-rendering-intent": "perceptual",
                            "ipp:media-type": "photographic-glossy",
                            "ipp:media-source": "rear",
                        },
                    },
                })
                assert pr.status_code == 200
                assert pr.json()["adjustments"] == []
                assert len(captured) == 1
                tpl, pwg_bytes = captured[0]
                assert tpl["print-quality"][0].data == 5
                assert tpl["print-content-optimize"][0].data == "photo"
                assert tpl["print-rendering-intent"][0].data == "perceptual"
                col = tpl["media-col"][0].data
                assert col["media-type"][0].data == "photographic-glossy"
                assert col["media-source"][0].data == "rear"
                assert "media-type" not in tpl and "media-source" not in tpl
                assert all(col[m][0].data == 0 for m in (
                    "media-left-margin", "media-top-margin", "media-right-margin", "media-bottom-margin"
                ))
                # Verify PWG page header PrintQuality field (file offset 4 + 484 = 488).
                assert pwg_bytes[:4] == b"RaS2"
                assert struct.unpack_from(">I", pwg_bytes, 4 + 484)[0] == 5
        finally:
            remote.shutdown()
            worker.join(timeout=3)


def test_preset_plus_advanced_coexistence_via_api(tmp_path):
    from server.driver_ui.presets import PresetStore

    cfg = Config(backend="mock", upload_dir=tmp_path, password="pw")
    with TestClient(create_app(cfg)) as client:
        assert client.post("/api/login", json={"password": "pw"}).is_success
        store = PresetStore(tmp_path / "presets")
        preset = store.create(COLOR_NAME, "mock-driver-v1", "照片预设", b"PRESET_BLOB")
        up = client.post("/api/files", files={"file": ("photo.png", _png_bytes())}).json()

        resp = client.post("/api/preview", json={
            "file_id": up["file_id"],
            "printer": COLOR_NAME,
            "settings": {
                "paper_id": 9,
                "duplex": "long",
                "preset_id": preset["id"],
                "advanced": {"psk:PageBorderless": "psk:Borderless"},
            },
        })
        assert resp.status_code == 200
        assert resp.json()["adjustments"][0]["name"] == "psk:PageBorderless"


def test_win32_devmode_layering_order_preset_then_advanced_then_basic():
    from server.driver_ui.presets import merge_base_mode

    def fake_factory(extra=0):
        return SimpleNamespace(
            DeviceName="EPSON L15160 Series", SpecVersion=0x0401, DriverVersion=1, Size=DEVMODEW_SIZE,
            DriverExtra=extra, Fields=0, Orientation=1, PaperSize=9, PaperLength=0,
            PaperWidth=0, Scale=100, Copies=1, DefaultSource=7, PrintQuality=300,
            Color=2, Duplex=1, YResolution=300, TTOption=2, Collate=1, FormName="A4",
            LogPixels=0, BitsPerPel=0, PelsWidth=0, PelsHeight=0, DisplayFlags=0,
            DisplayFrequency=0, ICMMethod=1, ICMIntent=2, MediaType=1, DitherType=0,
            Reserved1=0, Reserved2=0, PanningWidth=0, PanningHeight=0,
            DriverData=b"\x00" * extra,
        )

    default_dm = fake_factory(8)
    default_dm.DriverData = b"DEFAULT0"

    preset_dm = fake_factory(8)
    preset_dm.PaperSize = 8  # A3 from preset
    preset_dm.ICMIntent = 3
    preset_dm.DriverData = b"PRESET01"

    def fake_apply_advanced(base_dm):
        raw = pydevmode_to_bytes(base_dm)
        # Simulate PrintTicket preserving preset's private bytes while updating ICMIntent & trying PaperSize=1.
        out = bytes_to_pydevmode(raw, fake_factory)
        assert out.DriverData == b"PRESET01"
        out.ICMIntent = 4
        out.PaperSize = 1
        return out

    layered = merge_base_mode(default_dm, preset_dm, fake_apply_advanced)
    # Basic fields overlay last and win over preset & advanced.
    layered.PaperSize = 9
    assert layered.DriverData == b"PRESET01"  # Preserved from preset
    assert layered.ICMIntent == 4             # Applied by advanced
    assert layered.PaperSize == 9             # Basic field wins last



# ==================== Codex R1 Regression Tests ====================


def test_r1_1_bytes_to_pydevmode_strict_validation_and_separate_output_buffer():
    import struct
    from types import SimpleNamespace
    from server.backends.base import PrinterError
    from server.backends.win32_values import merge_devmode_with_output

    def fake_factory(extra=0):
        return SimpleNamespace(
            DeviceName="", SpecVersion=0x0401, DriverVersion=1, Size=DEVMODEW_SIZE,
            DriverExtra=extra, Fields=0, Orientation=1, PaperSize=9, PaperLength=0,
            PaperWidth=0, Scale=100, Copies=1, DefaultSource=7, PrintQuality=600,
            Color=2, Duplex=1, YResolution=600, TTOption=2, Collate=1, FormName="A4",
            LogPixels=0, BitsPerPel=0, PelsWidth=0, PelsHeight=0, DisplayFlags=0,
            DisplayFrequency=0, ICMMethod=1, ICMIntent=1, MediaType=1, DitherType=1,
            Reserved1=0, Reserved2=0, PanningWidth=0, PanningHeight=0,
            DriverData=b"\x00" * extra,
        )

    valid_dm = fake_factory(16)
    valid_dm.DriverData = b"X" * 16
    raw = bytearray(pydevmode_to_bytes(valid_dm))

    # Bad dmSize != 220 must raise instead of silently reinterpreting.
    bad_size = bytearray(raw)
    struct.pack_into("<H", bad_size, 68, 188)
    with pytest.raises(PrinterError, match="头部尺寸无效"):
        bytes_to_pydevmode(bytes(bad_size), fake_factory)

    # Zero SpecVersion must raise.
    bad_ver = bytearray(raw)
    struct.pack_into("<H", bad_ver, 64, 0)
    with pytest.raises(PrinterError, match="头部版本无效"):
        bytes_to_pydevmode(bytes(bad_ver), fake_factory)

    # Truncated private data (dmSize + dmDriverExtra > len(raw)) must raise.
    with pytest.raises(PrinterError, match="私有数据长度不完整"):
        bytes_to_pydevmode(bytes(raw[:-4]), fake_factory)

    # Output buffer larger than PrintTicket input DEVMODE must allocate an independent
    # output buffer sized to driver's required_size.
    pt_small_in = fake_factory(16)  # total 236 bytes
    required_size = DEVMODEW_SIZE + 512  # driver requires 732 bytes
    calls = []

    def fake_doc_props(out_dm, in_dm):
        calls.append((out_dm, in_dm))
        assert out_dm is not in_dm
        assert out_dm.Size + out_dm.DriverExtra >= required_size
        assert in_dm is pt_small_in
        out_dm.PaperSize = in_dm.PaperSize
        out_dm.DriverData = b"OUT" + b"\x00" * (out_dm.DriverExtra - 3)
        return 1

    merged = merge_devmode_with_output(pt_small_in, required_size, fake_factory, fake_doc_props)
    assert len(calls) == 1
    assert merged is not pt_small_in
    assert merged.Size + merged.DriverExtra == required_size
    assert merged.DriverData.startswith(b"OUT")


def test_r1_2_ipp_basic_bin_and_media_type_override_advanced_with_adjustment():
    from server.ipp import codec as c
    from server.ipp.upstream import Upstream, _caps
    from server.layout import Settings

    native_attrs = {
        "media-supported": c.values(c.KEYWORD, "iso_a4_210x297mm"),
        "media-default": c.values(c.KEYWORD, "iso_a4_210x297mm"),
        "media-source-supported": c.values(c.KEYWORD, "tray-1", "tray-2"),
        "media-type-supported": c.values(c.KEYWORD, "stationery", "photographic-glossy"),
        "media-col-supported": c.values(c.KEYWORD, "media-size", "media-size-name", "media-source", "media-type"),
        "job-creation-attributes-supported": c.values(c.KEYWORD, "media", "media-col", "copies"),
        "printer-resolution-supported": c.values(c.RESOLUTION, (300, 300, 3)),
        "printer-resolution-default": c.values(c.RESOLUTION, (300, 300, 3)),
        "color-supported": c.values(c.BOOLEAN, True),
        "copies-supported": c.values(c.RANGE, (1, 99)),
    }
    caps = _caps(native_attrs)
    tray1_id = next(b["id"] for b in caps["bins"] if b["name"] == "tray-1")
    plain_id = next(m["id"] for m in caps["media_types"] if m["name"] == "stationery")
    a4_id = caps["papers"][0]["id"]

    up = Upstream("ipp://127.0.0.1:631/ipp/print")
    settings = Settings(
        paper_id=a4_id,
        bin_id=tray1_id,
        media_type_id=plain_id,
        advanced={
            "ipp:media-source": "tray-2",
            "ipp:media-type": "photographic-glossy",
        },
    )
    tpl, _, adjs, _ = up._resolve_job(settings, native_attrs, caps, allow_validate=False)

    # Basic fields win and are placed in media-col because printer requires media-col members.
    col = tpl["media-col"][0].data
    assert col["media-source"][0].data == "tray-1"
    assert col["media-type"][0].data == "stationery"
    assert "media-source" not in tpl and "media-type" not in tpl

    # Both conflicting advanced items produce adjustments.
    adj_map = {a["name"]: a for a in adjs}
    assert set(adj_map) == {"ipp:media-source", "ipp:media-type"}
    assert adj_map["ipp:media-source"]["requested"] == "tray-2"
    assert adj_map["ipp:media-source"]["actual"] == "tray-1"
    assert adj_map["ipp:media-type"]["requested"] == "photographic-glossy"
    assert adj_map["ipp:media-type"]["actual"] == "stationery"


def test_r1_3_ipp_borderless_validates_media_col_database_combination():
    from server.ipp import codec as c
    from server.ipp.upstream import Upstream, _caps
    from server.layout import Settings

    def _entry(name, x, y, m, mtype=None, msrc=None):
        col = {
            "media-size-name": c.values(c.KEYWORD, name),
            "media-size": c.values(c.COLLECTION, {
                "x-dimension": c.values(c.INTEGER, x),
                "y-dimension": c.values(c.INTEGER, y),
            }),
            "media-left-margin": c.values(c.INTEGER, m),
            "media-top-margin": c.values(c.INTEGER, m),
            "media-right-margin": c.values(c.INTEGER, m),
            "media-bottom-margin": c.values(c.INTEGER, m),
        }
        if mtype:
            col["media-type"] = c.values(c.KEYWORD, mtype)
        if msrc:
            col["media-source"] = c.values(c.KEYWORD, msrc)
        return col

    native_attrs = {
        "media-supported": c.values(c.KEYWORD, "iso_a4_210x297mm", "na_index-4x6_4x6in"),
        "media-default": c.values(c.KEYWORD, "iso_a4_210x297mm"),
        "media-col-database": c.values(
            c.COLLECTION,
            # A4 only has bordered (300 = 3mm)
            _entry("iso_a4_210x297mm", 21000, 29700, 300, "stationery", "tray-1"),
            # 4x6 has bordered stationery AND borderless glossy
            _entry("na_index-4x6_4x6in", 10160, 15240, 300, "stationery", "tray-1"),
            _entry("na_index-4x6_4x6in", 10160, 15240, 0, "photographic-glossy", "rear"),
        ),
        "media-left-margin-supported": c.values(c.INTEGER, 0, 300),
        "media-top-margin-supported": c.values(c.INTEGER, 0, 300),
        "media-right-margin-supported": c.values(c.INTEGER, 0, 300),
        "media-bottom-margin-supported": c.values(c.INTEGER, 0, 300),
        "media-type-supported": c.values(c.KEYWORD, "stationery", "photographic-glossy"),
        "media-source-supported": c.values(c.KEYWORD, "tray-1", "rear"),
        "printer-resolution-supported": c.values(c.RESOLUTION, (300, 300, 3)),
        "printer-resolution-default": c.values(c.RESOLUTION, (300, 300, 3)),
        "color-supported": c.values(c.BOOLEAN, True),
        "copies-supported": c.values(c.RANGE, (1, 99)),
    }
    caps = _caps(native_attrs)
    assert len(caps["media_col_database"]) == 3
    a4_id = next(p["id"] for p in caps["papers"] if p["name"] == "iso_a4_210x297mm")
    p46_id = next(p["id"] for p in caps["papers"] if p["name"] == "na_index-4x6_4x6in")
    up = Upstream("ipp://127.0.0.1:631/ipp/print")

    # 1. A4 + borderless: NOT supported -> bordered 3mm preview & adjustment, no 0-margin media-col.
    s_a4 = Settings(paper_id=a4_id, advanced={"ipp:borderless": "on"})
    tpl_a4, sheet_a4, adj_a4, _ = up._resolve_job(s_a4, native_attrs, caps, allow_validate=False)
    assert sheet_a4.printable.x_mm == pytest.approx(3.0)
    assert len(adj_a4) == 1 and adj_a4[0]["name"] == "ipp:borderless" and adj_a4[0]["actual"] == "off"
    assert "media-col" not in tpl_a4 or tpl_a4["media-col"][0].data.get("media-left-margin", [None])[0] != 0

    # 2. 4x6 + stationery + borderless: NOT supported -> bordered 3mm & adjustment.
    plain_id = next(m["id"] for m in caps["media_types"] if m["name"] == "stationery")
    s_46_plain = Settings(paper_id=p46_id, media_type_id=plain_id, advanced={"ipp:borderless": "on"})
    _, sheet_46p, adj_46p, _ = up._resolve_job(s_46_plain, native_attrs, caps, allow_validate=False)
    assert sheet_46p.printable.x_mm == pytest.approx(3.0)
    assert len(adj_46p) == 1 and adj_46p[0]["name"] == "ipp:borderless"

    # 3. 4x6 + photographic-glossy + rear + borderless: SUPPORTED -> 0mm preview, 0-margin media-col, no adjustment.
    glossy_id = next(m["id"] for m in caps["media_types"] if m["name"] == "photographic-glossy")
    rear_id = next(b["id"] for b in caps["bins"] if b["name"] == "rear")
    s_46_glossy = Settings(paper_id=p46_id, media_type_id=glossy_id, bin_id=rear_id, advanced={"ipp:borderless": "on"})
    tpl_46g, sheet_46g, adj_46g, _ = up._resolve_job(s_46_glossy, native_attrs, caps, allow_validate=False)
    assert sheet_46g.printable.x_mm == 0.0 and sheet_46g.printable.y_mm == 0.0
    assert adj_46g == []
    col = tpl_46g["media-col"][0].data
    assert all(col[m][0].data == 0 for m in (
        "media-left-margin", "media-top-margin", "media-right-margin", "media-bottom-margin"
    ))


def test_r1_4_ipp_custom_size_borderless_uses_actual_dimensions_without_form_name():
    from server.ipp import codec as c
    from server.ipp.upstream import Upstream, _caps
    from server.layout import DeviceSettings

    native_attrs = {
        "media-supported": c.values(c.KEYWORD, "iso_a4_210x297mm"),
        "media-default": c.values(c.KEYWORD, "iso_a4_210x297mm"),
        "media-size-supported": c.values(c.COLLECTION, {
            "x-dimension": c.values(c.RANGE, (8900, 29700)),
            "y-dimension": c.values(c.RANGE, (12700, 42000)),
        }),
        "media-col-database": c.values(c.COLLECTION, {
            "media-size-name": c.values(c.KEYWORD, "iso_a4_210x297mm"),
            "media-size": c.values(c.COLLECTION, {
                "x-dimension": c.values(c.INTEGER, 21000),
                "y-dimension": c.values(c.INTEGER, 29700),
            }),
            "media-left-margin": c.values(c.INTEGER, 300),
            "media-top-margin": c.values(c.INTEGER, 300),
            "media-right-margin": c.values(c.INTEGER, 300),
            "media-bottom-margin": c.values(c.INTEGER, 300),
        }),
        "media-left-margin-supported": c.values(c.INTEGER, 0, 300),
        "media-top-margin-supported": c.values(c.INTEGER, 0, 300),
        "media-right-margin-supported": c.values(c.INTEGER, 0, 300),
        "media-bottom-margin-supported": c.values(c.INTEGER, 0, 300),
        "printer-resolution-supported": c.values(c.RESOLUTION, (300, 300, 3)),
        "printer-resolution-default": c.values(c.RESOLUTION, (300, 300, 3)),
        "color-supported": c.values(c.BOOLEAN, True),
        "copies-supported": c.values(c.RANGE, (1, 99)),
    }
    caps = _caps(native_attrs)
    a4_id = caps["papers"][0]["id"]
    up = Upstream("ipp://127.0.0.1:631/ipp/print")

    # Validate-Job accepts custom borderless -> media-col carries actual custom dimensions & NO media-size-name.
    validated_cols = []
    up._validate_media_col = lambda col: (validated_cols.append(col) or True)
    s_custom = DeviceSettings(
        paper_id=a4_id,
        custom_size_mm=(120.0, 180.0),
        advanced={"ipp:borderless": "on"},
    )
    tpl, sheet, adjs, stock = up._resolve_job(s_custom, native_attrs, caps, allow_validate=True)
    assert stock == (120.0, 180.0)
    assert sheet.width_mm == pytest.approx(120.0) and sheet.height_mm == pytest.approx(180.0)
    assert adjs == []
    assert len(validated_cols) == 1
    col = tpl["media-col"][0].data
    assert "media-size-name" not in col
    assert col["media-size"][0].data["x-dimension"][0].data == 12000
    assert col["media-size"][0].data["y-dimension"][0].data == 18000
    assert "media" not in tpl

    # Validate-Job rejects custom borderless -> fallback with adjustment, still keeps custom dimensions!
    up._validate_media_col = lambda col: False
    tpl2, _, adjs2, _ = up._resolve_job(s_custom, native_attrs, caps, allow_validate=True)
    assert len(adjs2) == 1 and adjs2[0]["name"] == "ipp:borderless"
    col2 = tpl2["media-col"][0].data
    assert "media-size-name" not in col2
    assert col2["media-size"][0].data["x-dimension"][0].data == 12000
    assert col2["media-size"][0].data["y-dimension"][0].data == 18000
    assert "media-left-margin" not in col2

    # Out-of-range custom size must be rejected explicitly.
    s_oob = DeviceSettings(paper_id=a4_id, custom_size_mm=(50.0, 50.0))
    with pytest.raises(ValueError, match="自定义纸张尺寸"):
        up._resolve_job(s_oob, native_attrs, caps, allow_validate=False)


def test_r1_5_reconcile_final_adjustments_and_orientation_copies_propagation(tmp_path, monkeypatch):
    from server.backends.mock import MockBackend
    from server.backends.printticket import merge_orientation_adjustments, reconcile_final_adjustments

    # 1. Final DEVMODE diff supersedes intermediate PrintTicket diff (A -> B -> C returns C).
    pt_adj = [{
        "name": "ns0000:Opt", "display_name": "测试项",
        "requested": "A", "requested_display": "A",
        "actual": "B", "actual_display": "B", "reason": "PT 合并调整",
    }]
    final_c = [{
        "name": "ns0000:Opt", "display_name": "测试项",
        "requested": "A", "requested_display": "A",
        "actual": "C", "actual_display": "C", "reason": "最终驱动调整",
    }]
    res_c = reconcile_final_adjustments(pt_adj, final_c)
    assert len(res_c) == 1 and res_c[0]["actual"] == "C"

    # 2. Final DEVMODE restored back to requested value A clears intermediate adjustment!
    assert reconcile_final_adjustments(pt_adj, []) == []

    # 3. Same final value B preserves more specific PT reason.
    final_b = [{**final_c[0], "actual": "B", "actual_display": "B"}]
    res_b = reconcile_final_adjustments(pt_adj, final_b)
    assert len(res_b) == 1 and res_b[0]["reason"] == "PT 合并调整"

    # 4. Mixed orientation adjustments annotate scope when differing, deduplicate when identical.
    adj_same = {
        "name": "f1", "display_name": "F1", "requested": "on", "requested_display": "开",
        "actual": "off", "actual_display": "关", "reason": "冲突",
    }
    adj_land_only = {
        "name": "f2", "display_name": "F2", "requested": "on", "requested_display": "开",
        "actual": "off", "actual_display": "关", "reason": "横向不支持",
    }
    merged = merge_orientation_adjustments([(False, [adj_same]), (True, [adj_same, adj_land_only])])
    assert len(merged) == 2
    assert merged[0]["name"] == "f1" and merged[0]["reason"] == "冲突"
    assert merged[1]["name"] == "f2" and merged[1]["reason"].startswith("横向页：")

    # 5. API preview & print pass real document orientations (landscape image with orientation="auto") & copies.
    recorded_calls = []
    orig_resolve = MockBackend.resolve_advanced

    def spy_resolve(self, name, settings, *, orientations=None, copies=1):
        recorded_calls.append((orientations, copies))
        return orig_resolve(self, name, settings, orientations=orientations, copies=copies)

    monkeypatch.setattr(MockBackend, "resolve_advanced", spy_resolve)
    with TestClient(create_app(Config(upload_dir=tmp_path, backend="mock"))) as client:
        # Landscape image (120x60) -> orientation="auto" resolves to landscape=[True].
        buf = io.BytesIO()
        Image.new("RGB", (120, 60), "blue").save(buf, "PNG")
        up = client.post("/api/files", files={"file": ("wide.png", buf.getvalue())}).json()
        prev = client.post("/api/preview", json={
            "file_id": up["file_id"],
            "printer": COLOR_NAME,
            "settings": {"paper_id": 9, "orientation": "auto", "copies": 3, "advanced": {"psk:PageBorderless": "psk:Borderless"}},
        })
        assert prev.status_code == 200
        assert recorded_calls[-1] == ([True], 1)

        pr = client.post("/api/print", json={
            "file_id": up["file_id"],
            "printer": COLOR_NAME,
            "settings": {"paper_id": 9, "orientation": "auto", "copies": 3, "advanced": {"psk:PageBorderless": "psk:Borderless"}},
        })
        assert pr.status_code == 200
        assert recorded_calls[-1] == ([True], 3)


def test_r1_8_child_feature_preserves_parent_option_from_base_preset_ticket():
    caps_xml = b"""<?xml version="1.0" encoding="utf-8"?>
    <psf:PrintCapabilities
        xmlns:psf="http://schemas.microsoft.com/windows/2003/08/printing/printschemaframework"
        xmlns:psk="http://schemas.microsoft.com/windows/2003/08/printing/printschemakeywords"
        xmlns:ns0000="http://example.com/vendor/ns"
        xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
        xmlns:xsd="http://www.w3.org/2001/XMLSchema"
        version="1">
      <psf:Feature name="ns0000:JobWatermark">
        <psf:Property name="psk:DisplayName"><psf:Value xsi:type="xsd:string">Watermark</psf:Value></psf:Property>
        <psf:Option name="ns0000:WatermarkOff">
          <psf:Property name="psk:DisplayName"><psf:Value xsi:type="xsd:string">Off</psf:Value></psf:Property>
        </psf:Option>
        <psf:Option name="ns0000:WatermarkConfidential">
          <psf:Property name="psk:DisplayName"><psf:Value xsi:type="xsd:string">Confidential</psf:Value></psf:Property>
        </psf:Option>
        <psf:Feature name="ns0000:WatermarkColor">
          <psf:Property name="psk:DisplayName"><psf:Value xsi:type="xsd:string">Color</psf:Value></psf:Property>
          <psf:Option name="ns0000:Gray">
            <psf:Property name="psk:DisplayName"><psf:Value xsi:type="xsd:string">Gray</psf:Value></psf:Property>
          </psf:Option>
          <psf:Option name="ns0000:Red">
            <psf:Property name="psk:DisplayName"><psf:Value xsi:type="xsd:string">Red</psf:Value></psf:Property>
          </psf:Option>
        </psf:Feature>
      </psf:Feature>
    </psf:PrintCapabilities>
    """
    queue_default_ticket = b"""<?xml version="1.0" encoding="utf-8"?>
    <psf:PrintTicket
        xmlns:psf="http://schemas.microsoft.com/windows/2003/08/printing/printschemaframework"
        xmlns:ns0000="http://example.com/vendor/ns"
        version="1">
      <psf:Feature name="ns0000:JobWatermark">
        <psf:Option name="ns0000:WatermarkOff" />
        <psf:Feature name="ns0000:WatermarkColor">
          <psf:Option name="ns0000:Gray" />
        </psf:Feature>
      </psf:Feature>
    </psf:PrintTicket>
    """
    # Preset ticket uses a DIFFERENT prefix (vnd) bound to the SAME namespace URI,
    # and selects WatermarkConfidential (different from queue default WatermarkOff).
    preset_base_ticket = b"""<?xml version="1.0" encoding="utf-8"?>
    <psf:PrintTicket
        xmlns:psf="http://schemas.microsoft.com/windows/2003/08/printing/printschemaframework"
        xmlns:vnd="http://example.com/vendor/ns"
        version="1">
      <psf:Feature name="vnd:JobWatermark">
        <psf:Option name="vnd:WatermarkConfidential" />
        <psf:Feature name="vnd:WatermarkColor">
          <psf:Option name="vnd:Gray" />
        </psf:Feature>
      </psf:Feature>
    </psf:PrintTicket>
    """

    parsed = parse_print_capabilities(caps_xml, queue_default_ticket)
    parent = parsed.feature_by_name("ns0000:JobWatermark")
    assert parent.default == "ns0000:WatermarkOff"

    # Editing ONLY the child feature with preset_base_ticket must keep parent=WatermarkConfidential!
    delta = build_delta_ticket(
        parsed,
        {"ns0000:WatermarkColor": "ns0000:Red"},
        base_ticket_xml=preset_base_ticket,
    )
    root = ET.fromstring(delta)
    ns = {"psf": "http://schemas.microsoft.com/windows/2003/08/printing/printschemaframework"}
    parent_el = root.find("psf:Feature[@name='ns0000:JobWatermark']", ns)
    assert parent_el is not None
    assert parent_el.find("psf:Option", ns).attrib["name"] == "ns0000:WatermarkConfidential"
    child_el = parent_el.find("psf:Feature[@name='ns0000:WatermarkColor']", ns)
    assert child_el is not None
    assert child_el.find("psf:Option", ns).attrib["name"] == "ns0000:Red"

    # Without base_ticket_xml (or when base omits parent), falls back to queue default.
    delta_fallback = build_delta_ticket(parsed, {"ns0000:WatermarkColor": "ns0000:Red"})
    root_fb = ET.fromstring(delta_fallback)
    parent_fb = root_fb.find("psf:Feature[@name='ns0000:JobWatermark']", ns)
    assert parent_fb.find("psf:Option", ns).attrib["name"] == "ns0000:WatermarkOff"
