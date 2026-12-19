import io
import struct

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from server.app import create_app, listener_app
from server.backends.mock import COLOR_NAME
from server.config import Config
from server.ipp import codec as c
from server.ipp.printer import FORMATS, slug

IPP = "http://testserver:8631"
WEB = "http://testserver:8000"
PATH = "/ipp/print/" + slug(COLOR_NAME)
URI = "ipp://testserver:8631" + PATH


@pytest.fixture
def client(tmp_path):
    config = Config(backend="mock", ipp_enabled=True, upload_dir=tmp_path)
    app = create_app(config)
    with TestClient(listener_app(app, app.state.ipp, config.ipp_port)) as client:
        yield client


def call(client, code, operation=None, attrs=None, data=b"", path=PATH):
    group = {"attributes-charset": c.values(c.CHARSET, "utf-8"),
             "attributes-natural-language": c.values(c.LANGUAGE, "en"),
             "printer-uri": c.values(c.URI, URI)}
    groups = [(c.OPERATION, group | (operation or {}))]
    if attrs is not None:
        groups.append((c.JOB, attrs))
    wire = c.Message((2, 0), code, 42, groups).encode()
    response = client.post(IPP + path, content=wire + data,
                           headers={"Content-Type": "application/ipp"})
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/ipp"
    reply = c.decode(io.BytesIO(response.content))
    assert reply.request_id == 42 and reply.version == (2, 0)
    return reply


def media(width=2000, height=3000):
    return c.values(c.COLLECTION, {
        "media-size": c.values(c.COLLECTION, {
            "x-dimension": c.values(c.INTEGER, width),
            "y-dimension": c.values(c.INTEGER, height),
        })
    })


def test_printer_attributes(client):
    reply = call(client, 11)
    assert reply.code == 0
    printer = reply.groups[1][1]
    assert {v.data for v in printer["document-format-supported"]} >= set(FORMATS)
    assert printer["printer-uri-supported"][0].data == URI
    assert "media-col-database" in printer and "media-col-ready" in printer
    assert printer["media-col-default"][0].data["media-size"][0].data["x-dimension"][0].data == 21000
    assert printer["media-size-supported"][-1].data["x-dimension"][0].data == (1000, 29700)
    reply = call(client, 11, {"requested-attributes": c.values(c.KEYWORD, "sides-supported")})
    assert set(reply.groups[1][1]) == {"sides-supported"}
    assert client.get(IPP + "/api/printers").status_code == 404
    assert client.post(WEB + PATH, content=b"foo").status_code in (404, 405)


def raster(mime):
    # Row repeats twice. Literal RGB pixels followed by clear-to-white.
    width, height, dpi = 4, 2, 300
    pixels = b"\x01\xff\xff\x00\x00\x00\xff\x00\x80"
    if mime == "image/urf":
        header = bytearray(32)
        header[:2] = b"\x18\x01"
        struct.pack_into(">III", header, 12, width, height, dpi)
        return b"UNIRAST\0" + struct.pack(">I", 1) + header + pixels
    header = bytearray(1796)
    header[:9] = b"PwgRaster"
    struct.pack_into(">II", header, 276, dpi, dpi)
    struct.pack_into(">8I", header, 372, width, height, 0, 8, 24, width*3, 0, 19)
    return b"RaS2" + header + pixels


def document(mime):
    if mime in ("image/urf", "image/pwg-raster"):
        return raster(mime)
    stream = io.BytesIO()
    with Image.new("RGB", (64, 96), "red") as image:
        image.save(stream, "PDF" if mime == "application/pdf" else "JPEG")
    return stream.getvalue()


@pytest.mark.parametrize("mime", FORMATS)
def test_print_formats(client, tmp_path, mime):
    reply = call(client, 2, {"document-format": c.values(c.MIME, mime),
                             "job-name": c.values(c.NAME, "Print sample")},
                 {"media-col": media(), "printer-resolution": c.values(c.RESOLUTION, (300, 300, 3)),
                  "print-color-mode": c.values(c.KEYWORD, "monochrome")}, document(mime))
    assert reply.code == 0, reply.groups
    assert reply.groups[-1][1]["job-state"][0].data == 9
    job, = client.get(WEB + "/api/jobs").json()
    assert job["file_name"] == "[airprint/ipp] Print sample"
    with Image.open(tmp_path / "out" / job["job_id"] / "000001.png") as page:
        assert page.mode == "L"
        assert sorted(page.size) == [236, 354]


def test_create_send_list_get_cancel(client):
    pending = call(client, 5, attrs={"copies": c.values(c.INTEGER, 2)})
    attrs = pending.groups[-1][1]
    job_id = attrs["job-id"]
    assert attrs["job-state"][0].data == 4
    assert call(client, 10).groups[1][1]["job-id"] == job_id
    assert call(client, 8, {"job-id": job_id}).code == 0
    query = call(client, 9, {"job-id": job_id})
    assert query.groups[-1][1]["job-state"][0].data == 7
    late = call(client, 6, {"job-id": job_id, "last-document": c.values(c.BOOLEAN, True)},
                data=document("image/jpeg"))
    assert late.code == 0x0508
    pending = call(client, 5)
    job_uri = pending.groups[-1][1]["job-uri"]
    send = call(client, 6, {"job-uri": job_uri, "last-document": c.values(c.BOOLEAN, True)},
                data=document("image/jpeg"), path=PATH + "/jobs/" + job_uri[0].data.rsplit("/", 1)[-1])
    assert send.code == 0 and send.groups[-1][1]["job-state"][0].data == 9


def test_validate_invalid_and_identify(client):
    assert call(client, 4, attrs={"media-col": media()}).code == 0
    invalid = {"media-col": media(500, 600)}
    ignored = call(client, 4, attrs=invalid)
    assert ignored.code == 1 and ignored.groups[1] == (c.UNSUPPORTED, invalid)
    assert call(client, 4, {"ipp-attribute-fidelity": c.values(c.BOOLEAN, True)}, invalid).code == 0x040B
    assert call(client, 4, {"document-format": c.values(c.MIME, "text/plain")}).code == 0x040A
    assert call(client, 0x3C).code == 0
    bad = call(client, 2, {"document-format": c.values(c.MIME, "image/urf")}, data=b"UNIRAST\0")
    assert bad.code == 0x0411


def test_upstream_forward_and_pdf_fallback(tmp_path):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    from server.backends.mock import MockBackend
    from server.ipp.printer import Printer
    from server.ipp.raster import decode_raster

    remote_path = "/ipp/print"
    captured, active = [], set()
    backend = MockBackend(tmp_path / "unused")
    printer = Printer(backend, backend.printers()[0], backend.capabilities(COLOR_NAME))
    attrs = printer.attributes("ipp://native/ipp/print", "http://native/")
    attrs["document-format-supported"] = c.values(c.MIME, "image/urf", "image/pwg-raster", "image/jpeg")
    attrs["printer-resolution-default"] = c.values(c.RESOLUTION, (300, 300, 3))

    class Remote(BaseHTTPRequestHandler):
        def do_POST(self):
            assert self.path == remote_path
            body = io.BytesIO(self.rfile.read(int(self.headers["Content-Length"])))
            request = c.decode(body)
            op = request.groups[0][1]
            assert op["printer-uri"][0].data.endswith(remote_path)
            groups = [(c.OPERATION, {"attributes-charset": c.values(c.CHARSET, "utf-8"),
                                     "attributes-natural-language": c.values(c.LANGUAGE, "en")})]
            code = 0
            if request.code == 11:
                groups.append((c.PRINTER, attrs))
            elif request.code == 2:
                captured.append((op["document-format"][0].data, request.groups[-1][1], body.read()))
                active.add(len(captured))
                groups.append((c.JOB, {"job-id": c.values(c.INTEGER, len(captured))}))
            elif request.code == 10:
                if op["which-jobs"][0].data == "not-completed":
                    groups.extend((c.JOB, {"job-id": c.values(c.INTEGER, job_id),
                                           "job-state": c.values(c.ENUM, 5)}) for job_id in active)
                else:
                    code = 0x040B
            elif request.code == 8:
                assert op["requesting-user-name"] == c.values(c.NAME, "alice")
                active.discard(op["job-id"][0].data)
            response = c.Message((2, 0), code, request.request_id, groups).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/ipp")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

    with ThreadingHTTPServer(("127.0.0.1", 0), Remote) as remote:
        worker = Thread(target=remote.serve_forever, daemon=True)
        worker.start()
        try:
            remote_uri = f"ipp://127.0.0.1:{remote.server_port}{remote_path}"
            config = Config(backend="mock", ipp_enabled=True, upload_dir=tmp_path,
                            ipp_upstreams={COLOR_NAME: remote_uri}, ipp_relay_mode="upstream",
                            show_ipp_aliases=True)
            app = create_app(config)
            with TestClient(listener_app(app, app.state.ipp, config.ipp_port)) as client:
                reply = call(client, 11)
                assert reply.groups[1][1]["printer-uri-supported"][0].data == URI
                assert "application/pdf" in {item.data for item in reply.groups[1][1]["document-format-supported"]}
                template = {"media": c.values(c.KEYWORD, "na_index-4x6_4x6in")}
                urf = document("image/urf")
                reply = call(client, 2, {"document-format": c.values(c.MIME, "image/urf"),
                                         "requesting-user-name": c.values(c.NAME, "alice")}, template, urf)
                assert reply.code == 0, reply.groups
                assert captured[0] == ("image/urf", template, urf)
                local_id = reply.groups[-1][1]["job-id"]
                assert call(client, 9, {"job-id": local_id}).groups[-1][1]["job-state"][0].data == 5
                assert call(client, 8, {"job-id": local_id}).code == 0
                fallback = call(client, 2, {"document-format": c.values(c.MIME, "application/pdf")},
                                template | {"page-ranges": c.values(c.RANGE, (1, 1))},
                                document("application/pdf"))
                assert fallback.code == 0, fallback.groups
                assert captured[1][0] == "image/pwg-raster" and "page-ranges" not in captured[1][1]
                decoded = decode_raster(io.BytesIO(captured[1][2]), captured[1][0], tmp_path)
                assert decoded.sizes[0] == pytest.approx((101.6, 152.4), abs=0.1)

                alias = COLOR_NAME + " (IPP)"
                listed = client.get(WEB + "/api/printers").json()
                assert alias in {p["name"] for p in listed}
                caps = client.get(WEB + "/api/printers/" + alias + "/capabilities").json()
                photo = next(item for item in caps["papers"] if item["name"] == "na_index-4x6_4x6in")
                file = client.post(WEB + "/api/files", files={"file": ("sample.jpg", document("image/jpeg"))}).json()
                body = {"file_id": file["file_id"], "printer": alias, "settings": {"paper_id": photo["id"], "dpi": 300}}
                assert client.post(WEB + "/api/preview", json=body).status_code == 200
                assert client.post(WEB + "/api/print", json=body).status_code == 200
                assert captured[2][0] == "image/pwg-raster"
        finally:
            remote.shutdown()
            worker.join(timeout=3)


def test_binary_request_and_compressed_job(client):
    import gzip

    # Raw binary fixture independently specifies the RFC 8010 header, names and tags.
    data = bytes.fromhex(
        "0200000b0000002a01"
        "470012617474726962757465732d6368617273657400057574662d38"
        "48001b617474726962757465732d6e61747572616c2d6c616e67756167650002656e"
        "45000b7072696e7465722d757269"
    ) + struct.pack(">H", len(URI)) + URI.encode() + b"\x03"
    reply = client.post(IPP + PATH, headers={"Content-Type": "application/ipp"}, content=data)
    assert c.decode(io.BytesIO(reply.content)).code == 0

    attrs = {"media-col": media()}
    op = {"compression": c.values(c.KEYWORD, "gzip"), "document-format": c.values(c.MIME, "image/jpeg")}
    response = call(client, 2, op, attrs, gzip.compress(document("image/jpeg")))
    assert response.code == 0
    assert call(client, 2, op, attrs, b"broken").code == 0x0410
    job_id = response.groups[-1][1]["job-id"]
    assert call(client, 0x3B, {"job-id": job_id}).code == 0
    assert call(client, 10, {"job-ids": job_id, "which-jobs": c.values(c.KEYWORD, "all")}).groups[-1][1]["job-id"] == job_id


def test_discovery_txt_and_canonical_subtype_ptrs(tmp_path, monkeypatch):
    import threading

    import zeroconf

    from server.backends.mock import MockBackend
    from server.ipp.discovery import _advertise_zeroconf, properties, txt_bytes
    from server.ipp.printer import Printer

    registered = []
    stop = threading.Event()

    class Responder:
        def __init__(self, **kwargs):
            assert kwargs["interfaces"] == ["192.0.2.17"]

        def register_service(self, info, cooperating_responders):
            registered.append(info.dns_pointer())
            if len(registered) == 3:
                stop.set()
            assert cooperating_responders

        def close(self):
            pass

    monkeypatch.setattr(zeroconf, "Zeroconf", Responder)
    backend = MockBackend(tmp_path)
    printer = Printer(backend, backend.printers()[0], backend.capabilities(COLOR_NAME))
    config = Config(ipp_enabled=True, ipp_address="192.0.2.17")
    attrs = properties(printer, config, config.ipp_address)
    assert attrs["priority"] == "0" and attrs["rp"] == PATH.lstrip("/")
    assert attrs["PaperMax"] == "tabloid-A3" and "image/urf" in attrs["pdl"]
    assert "TLS" not in attrs and "mopria-certified" not in attrs
    assert b"txtvers=1" in txt_bytes(attrs)
    _advertise_zeroconf([printer], config, config.ipp_address, stop)
    assert [ptr.name for ptr in registered] == [
        "_ipp._tcp.local.", "_universal._sub._ipp._tcp.local.", "_print._sub._ipp._tcp.local.",
    ]
    assert len({ptr.alias for ptr in registered}) == 1


def test_real_http_separate_listeners(tmp_path):
    import http.client
    import socket
    import time
    from threading import Thread

    import uvicorn

    with socket.socket() as web_socket, socket.socket() as ipp_socket:
        web_socket.bind(("127.0.0.1", 0))
        ipp_socket.bind(("127.0.0.1", 0))
        web_port, ipp_port = web_socket.getsockname()[1], ipp_socket.getsockname()[1]
        config = Config(backend="mock", ipp_enabled=True, port=web_port, ipp_port=ipp_port,
                        upload_dir=tmp_path, password="local")
        web = create_app(config)
        dispatcher = listener_app(web, web.state.ipp, ipp_port)
        server = uvicorn.Server(uvicorn.Config(dispatcher, interface="asgi3", lifespan="on",
                                               log_level="warning", proxy_headers=False))
        thread = Thread(target=server.run, kwargs={"sockets": [web_socket, ipp_socket]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 4
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert server.started
            uri = f"ipp://127.0.0.1:{ipp_port}{PATH}"
            payload = c.Message((2, 0), 11, 1, [(c.OPERATION, {
                "attributes-charset": c.values(c.CHARSET, "utf-8"),
                "attributes-natural-language": c.values(c.LANGUAGE, "en"),
                "printer-uri": c.values(c.URI, uri),
            })]).encode()
            for port in (web_port, ipp_port):
                connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                try:
                    if port == web_port:
                        connection.request("GET", "/api/printers")
                        assert connection.getresponse().status == 401
                    else:
                        connection.request("POST", PATH, payload, {"Content-Type": "application/ipp"})
                        response = connection.getresponse()
                        assert response.status == 200
                        assert c.decode(io.BytesIO(response.read())).code == 0
                finally:
                    connection.close()
        finally:
            server.should_exit = True
            thread.join(timeout=5)


def test_mdns_config_and_advertised_uri(tmp_path, monkeypatch):
    monkeypatch.setenv("WINPRINT_BACKEND", "mock")
    monkeypatch.setenv("WINPRINT_IPP_ENABLED", "1")
    monkeypatch.setenv("WINPRINT_IPP_ADDRESS", "0.0.0.0")
    monkeypatch.setenv("WINPRINT_IPP_PORT", "8631")
    monkeypatch.setenv("WINPRINT_MDNS_INTERFACES", '["192.0.2.17"]')
    monkeypatch.setenv("WINPRINT_ADVERTISE_HOST", "192.0.2.17")
    monkeypatch.setenv("WINPRINT_UPLOAD_DIR", str(tmp_path))
    config = Config.from_env()
    assert config.mdns_interfaces == ("192.0.2.17",)
    assert config.public_host("198.51.100.1") == "192.0.2.17"
    app = create_app(config)
    with TestClient(listener_app(app, app.state.ipp, config.ipp_port)) as client:
        assert call(client, 11).groups[1][1]["printer-uri-supported"][0].data == (
            "ipp://192.0.2.17:8631" + PATH
        )


def test_zeroconf_shared_multicast_socket():
    import socket
    import uuid

    from zeroconf import IPVersion, ServiceInfo, Zeroconf

    address = "127.0.0.1"
    kind = "_ipp._tcp.local."
    name = f"winprint-test-{uuid.uuid4().hex}.{kind}"
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as incumbent:
        incumbent.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        incumbent.bind(("", 5353))
        incumbent.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                             socket.inet_aton("224.0.0.251") + socket.inet_aton(address))
        with Zeroconf(interfaces=[address], ip_version=IPVersion.V4Only) as responder:
            responder.register_service(ServiceInfo(kind, name, addresses=[socket.inet_aton(address)],
                                                  port=8631, server=f"{name.split('.')[0]}.local."))
            with Zeroconf(interfaces=[address], ip_version=IPVersion.V4Only) as client:
                found = client.get_service_info(kind, name, timeout=2500)
                assert found is not None
                assert found.parsed_addresses() == [address] and found.port == 8631


def test_localized_name_is_forwardable():
    localized = c.Message((2, 0), 2, 42, [(c.OPERATION, {
        "job-name": c.values(0x36, b"\x00\x02en\x00\x05print"),
    })])
    first = c.decode(io.BytesIO(localized.encode()))
    assert first.groups[0][1]["job-name"] == c.values(c.NAME, "print")
    assert c.decode(io.BytesIO(first.encode())) == first


def test_landscape_pwg_has_feed_dimensions_and_rotated_pixels(tmp_path):
    from server.ipp.pwg import write_page
    from server.ipp.raster import decode_raster
    from server.layout import Rect, Sheet, Settings

    class Landscape:
        sizes = [(60, 30)]

        def render_page(self, *args):
            image = Image.new("RGB", (60, 30), "blue")
            image.paste((255, 0, 0), (0, 0, 30, 30))
            return image

    data = io.BytesIO(b"RaS2")
    data.seek(0, 2)
    write_page(data, Landscape(), 1, Sheet(30, 60, Rect(0, 0, 30, 60)),
               Settings(paper_id=9), 254, 254, 1, rotate=True)
    data.seek(0)
    result = decode_raster(data, "image/pwg-raster", tmp_path)
    assert result.sizes == [(30, 60)]
    with Image.open(result.paths[0]) as output:
        assert output.getpixel((150, 100)) == (0, 0, 255)
        assert output.getpixel((150, 500)) == (255, 0, 0)


def test_pdf_fallback_imports_multiple_rendered_pages(tmp_path):
    import pypdfium2 as pdfium
    from server.ipp.upstream import Upstream
    from server.layout import Rect, Settings, Sheet

    class Sample:
        sizes = [(25.4, 50.8), (25.4, 50.8)]

        def render_page(self, page, dpi, max_pixels):
            return Image.new("RGB", (25, 50), "blue" if page == 1 else "red")

    upstream = Upstream("ipp://127.0.0.1/ipp/print")
    upstream.sheet = lambda settings, landscape: Sheet(25.4, 50.8, Rect(0, 0, 25.4, 50.8))
    output = io.BytesIO()
    upstream._render_pdf(output, Sample(), [1, 2], Settings(paper_id=1), (25.4, 50.8), 300)
    with pdfium.PdfDocument(output.getvalue()) as pdf:
        assert len(pdf) == 2
        assert pdf.get_page_size(0) == pytest.approx((72, 144))


def test_wrong_bitness_native_discovery_falls_back(tmp_path, monkeypatch):
    from server.ipp import discovery

    wrong = tmp_path / "dnssd.dll"
    wrong.touch()
    monkeypatch.setenv("WINPRINT_BONJOUR_DLL", str(wrong))
    monkeypatch.setenv("SystemRoot", str(tmp_path))
    for name in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
        monkeypatch.delenv(name, raising=False)

    def wrong_architecture(path):
        error = OSError("wrong architecture")
        error.winerror = 193
        raise error

    monkeypatch.setattr(discovery.ct, "WinDLL", wrong_architecture, raising=False)
    assert discovery._bonjour_library() is None


def test_upstream_426_replays_document_once_over_tls(monkeypatch):
    from server.ipp.upstream import Upstream

    requests = []

    class Response(io.BytesIO):
        def __init__(self, status):
            super().__init__(c.Message((2, 0), 0, 1, [(c.JOB, {"job-id": c.values(c.INTEGER, 8)})]).encode())
            self.status = status

        def getheader(self, key, default=None):
            return "application/ipp"

    class Connection:
        def __init__(self, encrypted):
            self.encrypted = encrypted

        def connect(self):
            pass

        def request(self, method, path, body, headers):
            wire = io.BytesIO(b"".join(body))
            attrs = c.decode(wire).groups[0][1]
            requests.append((self.encrypted, attrs["printer-uri"][0].data, wire.read()))

        def getresponse(self):
            return Response(200 if self.encrypted else 426)

        def close(self):
            pass

    import http.client
    import ssl
    monkeypatch.setattr(http.client, "HTTPConnection", lambda *a, **k: Connection(False))

    def https(*args, context, **kwargs):
        assert context.verify_mode == ssl.CERT_NONE
        return Connection(True)

    monkeypatch.setattr(http.client, "HTTPSConnection", https)
    upstream = Upstream("ipp://printer.test/ipp/print")
    payload = io.BytesIO(b"skip%PDF-test")
    payload.seek(4)
    assert upstream.submit(payload, "application/pdf", {}, {}) == [8]
    assert requests == [(False, "ipp://printer.test/ipp/print", b"%PDF-test"),
                        (True, "ipps://printer.test/ipp/print", b"%PDF-test")]
    assert upstream.submit(io.BytesIO(b"second"), "application/pdf", {}, {}) == [8]
    assert requests[-1] == (True, "ipps://printer.test/ipp/print", b"second")
    direct = Upstream("ipps://printer.test/ipp/print")
    assert direct.submit(io.BytesIO(b"direct"), "application/pdf", {}, {}) == [8]


def test_failed_upstream_visible_then_recovers(tmp_path, monkeypatch):
    from server.backends.base import PrinterError
    from server.backends.mock import MockBackend
    from server.ipp.printer import Printer
    from server.ipp.upstream import RelayBackend

    mock = MockBackend(tmp_path)
    info = mock.printers()[0]
    relay = RelayBackend(mock, {COLOR_NAME: "ipps://printer.test/ipp/print"}, verify=True)
    upstream = relay.upstreams[COLOR_NAME]
    assert upstream.verify
    attrs = Printer(mock, info, mock.capabilities(COLOR_NAME)).attributes(URI, WEB)
    replies = iter([PrinterError("TLS test failure"), c.Message((2, 0), 0, 1, [(c.PRINTER, attrs)])])

    def request(*args):
        reply = next(replies)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(upstream, "request", request)
    relay.probe_upstreams()
    alias = relay.printers()[-1]
    assert alias["status"] == "error" and "TLS test failure" in alias["comment"]
    upstream._retry_at = 0
    relay.probe_upstreams()
    assert relay.printers()[-1]["status"] != "error"
    assert relay.capabilities(alias["name"])["papers"]


def test_ipps_self_signed_endpoint_and_strict_verification(tmp_path):
    import shutil
    import ssl
    import subprocess
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    from server.backends.base import PrinterError
    from server.ipp.upstream import Upstream

    openssl = shutil.which("openssl")
    if not openssl:
        pytest.skip("openssl unavailable")
    cert = tmp_path / "cert.pem"
    key = tmp_path / "key.pem"
    subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                    "-subj", "/CN=localhost", "-days", "1", "-keyout", str(key),
                    "-out", str(cert)], check=True, capture_output=True)

    class PrinterEndpoint(BaseHTTPRequestHandler):
        def do_POST(self):
            request = c.decode(io.BytesIO(self.rfile.read(int(self.headers["Content-Length"]))))
            response = c.Message((2, 0), 0, request.request_id,
                                 [(c.JOB, {"job-id": c.values(c.INTEGER, 7)})]).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/ipp")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

    with ThreadingHTTPServer(("127.0.0.1", 0), PrinterEndpoint) as server:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            uri = f"ipps://127.0.0.1:{server.server_port}/ipp/print"
            assert Upstream(uri).submit(io.BytesIO(b"test"), "application/pdf", {}, {}) == [7]
            with pytest.raises(PrinterError) as exc:
                Upstream(uri, verify=True).request(11)
            assert isinstance(exc.value.__cause__, ssl.SSLCertVerificationError)
        finally:
            server.shutdown()
            worker.join(timeout=3)


def test_preferred_upstream_fallback_keeps_identity_and_pending_route(tmp_path, monkeypatch):
    from server.backends.base import PrinterError
    from server.backends.cache import CachedBackend
    from server.backends.mock import MockBackend
    from server.ipp.discovery import properties
    from server.ipp.printer import Printer
    from server.ipp.service import IppService
    from server.ipp.upstream import NativePrinter, RelayBackend
    from server.jobs import Jobs

    mock = MockBackend(tmp_path)
    config = Config(backend="mock", preferred_printer=COLOR_NAME, upload_dir=tmp_path,
                    ipp_relay_mode="upstream")
    relay = RelayBackend(mock, {COLOR_NAME: "ipps://printer.test/ipp/print"})
    backend = CachedBackend(relay)
    service = IppService(config, backend, Jobs(backend))
    upstream = relay.upstreams[COLOR_NAME]
    attrs = Printer(mock, mock.printers()[0], mock.capabilities(COLOR_NAME)).attributes(URI, WEB)
    recovered = False

    def request(code, *args, **kwargs):
        if not recovered:
            raise PrinterError("TLS unavailable")
        return c.Message((2, 0), 0, 1, [(c.PRINTER, attrs)])

    monkeypatch.setattr(upstream, "request", request)
    queue = slug(COLOR_NAME)
    fallback = service.printer(queue)
    before = properties(fallback, config, "192.0.2.17")
    other_queue = next(key for key in service.printers() if key != queue)
    assert before["priority"] == "0"
    assert int(before["priority"]) < int(properties(service.printer(other_queue), config, "192.0.2.17")["priority"])
    assert not isinstance(fallback, NativePrinter)
    record = service._register(fallback, {}, fallback.settings({}), "image/jpeg", {})
    assert record.job.printer == COLOR_NAME

    recovered = True
    upstream.refresh()
    relay.probe_upstreams()
    native = service.printer(queue)
    assert isinstance(native, NativePrinter)
    after = properties(native, config, "192.0.2.17")
    assert all(before[key] == after[key] for key in ("UUID", "rp", "priority"))
    assert record.printer is fallback and record.job.printer == COLOR_NAME
    assert service._register(native, {}, None, "image/jpeg", {}).job.printer == COLOR_NAME + " (IPP)"


def test_send_document_stages_then_closes(client):
    reply = call(client, 5)
    target = {"job-id": reply.groups[-1][1]["job-id"]}
    data = document("image/urf")
    first = target | {"document-format": c.values(c.MIME, "image/urf"),
                      "last-document": c.values(c.BOOLEAN, False)}
    held = call(client, 6, first, data=data)
    assert held.code == 0
    assert held.groups[-1][1]["job-state-reasons"] == c.values(c.KEYWORD, "job-incoming")
    final = target | {"last-document": c.values(c.BOOLEAN, True)}
    assert call(client, 6, final, data=data).code == 0x0509
    done = call(client, 6, final)
    assert done.code == 0 and done.groups[-1][1]["job-state"] == c.values(c.ENUM, 9)
    assert done.groups[-1][1]["job-impressions"] == c.values(c.INTEGER, 1)


def test_send_failure_logs_traceback_and_aborts(client, caplog, monkeypatch):
    from server.ipp.service import IppService

    def fail(*args):
        raise RuntimeError("test transport crash")

    monkeypatch.setattr(IppService, "_send", fail)
    target = {"job-id": call(client, 5).groups[-1][1]["job-id"]}
    reply = call(client, 6, target | {"last-document": c.values(c.BOOLEAN, True)},
                 data=document("image/urf"))
    assert reply.code == 0x0500
    attrs = call(client, 9, target).groups[-1][1]
    assert attrs["job-state"] == c.values(c.ENUM, 8)
    assert attrs["job-state-reasons"] == c.values(c.KEYWORD, "aborted-by-system")
    assert attrs["job-state-message"] == c.values(c.TEXT, "test transport crash")
    assert client.get(WEB + "/api/jobs").json()[0]["status"] == "error"
    assert any("IPP submission failed" in entry.message and entry.exc_info for entry in caplog.records)


def test_default_relay_mode_submits_to_windows_queue(tmp_path, monkeypatch):
    from server.ipp.upstream import Upstream

    monkeypatch.delenv("WINPRINT_IPP_RELAY_MODE", raising=False)
    assert Config.from_env().ipp_relay_mode == "windows"
    monkeypatch.setenv("WINPRINT_IPP_RELAY_MODE", "upstream")
    assert Config.from_env().ipp_relay_mode == "upstream"
    monkeypatch.setenv("WINPRINT_IPP_RELAY_MODE", "invalid")
    with pytest.raises(ValueError, match="WINPRINT_IPP_RELAY_MODE"):
        Config.from_env()

    def offline(*args):
        pytest.fail("AirPrint in windows mode should not issue IPP Print-Job")

    monkeypatch.setattr(Upstream, "submit", offline)
    config = Config(backend="mock", ipp_enabled=True, upload_dir=tmp_path,
                    ipp_upstreams={COLOR_NAME: "ipps://127.0.0.1:1/ipp/print"})
    app = create_app(config)
    with TestClient(listener_app(app, app.state.ipp, config.ipp_port)) as client:
        reply = call(client, 2, {"document-format": c.values(c.MIME, "image/urf")},
                     data=document("image/urf"))
        assert reply.code == 0
        jobs = client.get(WEB + "/api/jobs").json()
        assert jobs[0]["printer"] == COLOR_NAME
        assert all(printer["name"] != COLOR_NAME + " (IPP)"
                   for printer in client.get(WEB + "/api/printers").json())


@pytest.mark.parametrize("staged", [False, True], ids=["final-urf", "staged-gzip-urf"])
def test_ipptool_chunked_send_document_to_self_signed_ipps(tmp_path, staged):
    import shutil
    import socket
    import ssl
    import subprocess
    import time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    import uvicorn

    from server.backends.mock import MockBackend
    from server.ipp.printer import Printer

    ipptool = shutil.which("ipptool")
    openssl = shutil.which("openssl")
    if not ipptool or not openssl:
        pytest.skip("ipptool and openssl are required")
    cert = tmp_path / "cert.pem"
    key = tmp_path / "key.pem"
    subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                    "-subj", "/CN=localhost", "-days", "1", "-keyout", str(key),
                    "-out", str(cert)], check=True, capture_output=True)
    mock = MockBackend(tmp_path)
    attrs = Printer(mock, mock.printers()[0], mock.capabilities(COLOR_NAME)).attributes(URI, WEB)
    attrs["printer-state-reasons"] = c.values(c.KEYWORD, "media-empty-report", "marker-waste-almost-full-report")
    captures = []
    polled = []
    rejected = []

    class Endpoint(BaseHTTPRequestHandler):
        def do_POST(self):
            body = io.BytesIO(self.rfile.read(int(self.headers["Content-Length"])))
            request = c.decode(body)
            operation = request.groups[0][1]
            groups = [(c.OPERATION, {"attributes-charset": c.values(c.CHARSET, "utf-8"),
                                     "attributes-natural-language": c.values(c.LANGUAGE, "en")})]
            code = 0
            if request.code == 11:
                groups.append((c.PRINTER, attrs))
            elif request.code == 2:
                if operation.get("job-name") == c.values(c.NAME, "relay-reject-test"):
                    rejected.append(body.read())
                    code = 0x0504
                    groups[0][1]["status-message"] = c.values(c.TEXT, "test device unavailable")
                else:
                    captures.append((operation, body.read()))
                    groups.append((c.JOB, {"job-id": c.values(c.INTEGER, 23)}))
            elif request.code in (9, 10):
                polled.append(request.code)
                groups.append((c.JOB, {"job-id": c.values(c.INTEGER, 23),
                                       "job-state": c.values(c.ENUM, 9)}))
            elif request.code != 4:
                raise AssertionError(request.code)
            reply = c.Message((2, 0), code, request.request_id, groups).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/ipp")
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

    def step(name, operation, payload, status="successful-ok"):
        return f'''{{
          NAME "{name}"
          OPERATION {operation}
          GROUP operation-attributes-tag
          ATTR charset attributes-charset utf-8
          ATTR language attributes-natural-language en
          ATTR uri printer-uri $uri
          STATUS {status}
          {payload}
        }}
        '''

    send = '''ATTR integer job-id $gateway_job
              ATTR mimeMediaType document-format image/urf'''
    urf = tmp_path / "single.urf"
    urf.write_bytes(document("image/urf"))
    script = tmp_path / "airprint.test"
    script.write_text(
        step("Informational printer reports", "Get-Printer-Attributes",
             'EXPECT printer-state-reasons WITH-VALUE none COUNT 1')
        + step("Validate URF", "Validate-Job", "ATTR mimeMediaType document-format image/urf")
        + step("Reserve local job", "Create-Job", 'EXPECT job-id DEFINE-VALUE gateway_job')
        + step("Upload URF", "Send-Document", send + (
            "\nATTR boolean last-document false\nATTR keyword compression gzip\nCOMPRESSION gzip\nFILE $filename"
            if staged else "\nATTR boolean last-document true\nFILE $filename"))
        + (step("Finish the staged document", "Send-Document",
                "ATTR integer job-id $gateway_job\nATTR boolean last-document true") if staged else "")
        + step("Poll for completion", "Get-Job-Attributes",
               "ATTR integer job-id $gateway_job\nEXPECT job-state WITH-VALUE 9 REPEAT-NO-MATCH REPEAT-LIMIT 5")
        + step("Reserve job for upstream rejection", "Create-Job",
               'ATTR name job-name relay-reject-test\nEXPECT job-id DEFINE-VALUE gateway_job')
        + step("Return upstream rejection", "Send-Document",
               send + "\nATTR boolean last-document true\nFILE $filename", "server-error-device-error")
        + step("Report aborted job", "Get-Job-Attributes",
               'ATTR integer job-id $gateway_job\nEXPECT job-state WITH-VALUE 8\n'
               'EXPECT job-state-message WITH-VALUE "/test device unavailable/"'),
        encoding="utf-8",
    )

    with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as endpoint, socket.socket() as listener:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        endpoint.socket = context.wrap_socket(endpoint.socket, server_side=True)
        upstream = Thread(target=endpoint.serve_forever, daemon=True)
        upstream.start()
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        uri = f"ipps://127.0.0.1:{endpoint.server_port}/ipp/print"
        config = Config(backend="mock", ipp_enabled=True, ipp_port=port, ipp_relay_mode="upstream",
                        upload_dir=tmp_path, ipp_upstreams={COLOR_NAME: uri})
        app = create_app(config)
        gateway = uvicorn.Server(uvicorn.Config(app.state.ipp, lifespan="off", log_level="warning"))
        worker = Thread(target=gateway.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            deadline = time.monotonic() + 5
            while not gateway.started and time.monotonic() < deadline:
                time.sleep(0.01)
            assert gateway.started
            result = subprocess.run([ipptool, "-C", "-t", "-V", "2.0", "-T", "5", "-f", str(urf),
                                     f"ipp://127.0.0.1:{port}{PATH}", str(script)],
                                    capture_output=True, text=True, timeout=20)
            assert result.returncode == 0, result.stdout + result.stderr
            assert len(captures) == 1 and polled
            operation, payload = captures[0]
            assert operation["document-format"] == c.values(c.MIME, "image/urf")
            assert operation["compression"] == c.values(c.KEYWORD, "none")
            assert payload == urf.read_bytes()
            assert rejected == [payload]
        finally:
            gateway.should_exit = True
            worker.join(timeout=5)
            endpoint.shutdown()
            upstream.join(timeout=5)


def test_invalid_send_preserves_staged_job(client):
    target = {"job-id": call(client, 5).groups[-1][1]["job-id"]}
    last = {"last-document": c.values(c.BOOLEAN, True)}
    first = target | {"last-document": c.values(c.BOOLEAN, False)}
    urf = document("image/urf")
    assert call(client, 6, first, data=urf).code == 0
    assert call(client, 6, target).code == 0x0400
    assert call(client, 6, target | last | {"compression": c.values(c.KEYWORD, "br")}).code == 0x040f
    assert call(client, 6, target | last | {"document-format": c.values(c.MIME, "text/plain")}).code == 0x040a
    assert call(client, 6, first).code == 0x0400
    assert call(client, 9, target).groups[-1][1]["job-state"] == c.values(c.ENUM, 4)
    assert call(client, 6, target | last).groups[-1][1]["job-state"] == c.values(c.ENUM, 9)


def test_cancel_during_staging_and_staging_capacity(tmp_path, monkeypatch):
    import shutil

    config = Config(backend="mock", ipp_enabled=True, upload_dir=tmp_path, max_upload_mb=1)
    app = create_app(config)
    with TestClient(listener_app(app, app.state.ipp, config.ipp_port)) as client:
        target = {"job-id": call(client, 5).groups[-1][1]["job-id"]}
        first = target | {"last-document": c.values(c.BOOLEAN, False)}
        copy = shutil.copyfileobj

        def cancel_then_copy(source, destination, *args, **kwargs):
            assert call(client, 8, target).code == 0
            copy(source, destination, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(shutil, "copyfileobj", cancel_then_copy)
            assert call(client, 6, first, data=b"test").code == 0x0508
        assert call(client, 9, target).groups[-1][1]["job-state"] == c.values(c.ENUM, 7)
        assert (tmp_path / "ipp-staging").is_dir()
        assert not list((tmp_path / "ipp-staging").iterdir())
        doc = b"x" * config.max_upload_bytes
        targets = [{"job-id": call(client, 5).groups[-1][1]["job-id"]} for _ in range(5)]
        pending = {"last-document": c.values(c.BOOLEAN, False)}
        for job in targets[:4]:
            assert call(client, 6, job | pending, data=doc).code == 0
        assert call(client, 6, targets[4] | pending, data=doc).code == 0x0507
        assert call(client, 8, targets[0]).code == 0
        assert call(client, 6, targets[4] | pending, data=doc).code == 0
        for job in targets[1:]:
            assert call(client, 8, job).code == 0


def test_mdns_auto_default_avoids_hardcoded_windows_host(monkeypatch):
    import sys

    monkeypatch.setattr(sys, "platform", "win32")
    for key in ("WINPRINT_IPP_ADDRESS", "WINPRINT_MDNS_INTERFACES", "WINPRINT_ADVERTISE_HOST"):
        monkeypatch.delenv(key, raising=False)
    config = Config.from_env()
    assert config.mdns_interfaces is None
    assert config.public_host("203.0.113.1") == "203.0.113.1"
    monkeypatch.setenv("WINPRINT_MDNS_INTERFACES", "[]")
    assert Config.from_env().mdns_interfaces == ()


def test_web_ipp_alias_visibility_and_orphan_does_not_break_gateway(tmp_path, monkeypatch, caplog):
    from server.backends.mock import MockBackend
    from server.ipp.upstream import Upstream

    calls = []
    def probe(upstream):
        calls.append(upstream.uri)
        return {}, {}

    monkeypatch.setattr(Upstream, "capabilities", probe)
    known = "ipp://127.0.0.1:8637/installed"
    stale = "ipp://127.0.0.1:8638/missing"
    config = Config(backend="mock", upload_dir=tmp_path, ipp_enabled=True, show_ipp_aliases=True,
                    ipp_upstreams={COLOR_NAME: known, "Renamed Queue": stale})
    app = create_app(config)
    with TestClient(listener_app(app, app.state.ipp, config.ipp_port)) as client:
        for prefix in ("/api", "/api/v1"):
            names = {item["name"] for item in client.get(WEB + prefix + "/printers").json()}
            assert COLOR_NAME + " (IPP)" in names and "Renamed Queue (IPP)" not in names
        assert client.get(WEB + "/api/printers/Renamed Queue (IPP)/capabilities").status_code == 404
        assert call(client, 11).code == 0
    assert known in calls and stale not in calls
    assert "Renamed Queue" in caplog.text

    # A stale key must not leave an old queue advertised in upstream mode.
    from server.ipp.upstream import RelayBackend
    relay = RelayBackend(MockBackend(tmp_path), {"Renamed Queue": stale})
    assert "Renamed Queue" not in {item["name"] for item in relay.ipp_catalog()}
    relay.probe_upstreams()
    assert stale not in calls


def test_show_ipp_aliases_env(monkeypatch):
    monkeypatch.delenv("WINPRINT_SHOW_IPP_ALIASES", raising=False)
    assert not Config.from_env().show_ipp_aliases
    monkeypatch.setenv("WINPRINT_SHOW_IPP_ALIASES", "1")
    assert Config.from_env().show_ipp_aliases
    monkeypatch.setenv("WINPRINT_SHOW_IPP_ALIASES", "invalid")
    with pytest.raises(ValueError, match="WINPRINT_SHOW_IPP_ALIASES"):
        Config.from_env()
