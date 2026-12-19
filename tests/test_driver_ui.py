import base64
import io
import time

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from starlette.websockets import WebSocketDisconnect

from server.app import create_app
from server.backends.mock import COLOR_NAME, MockBackend
from server.config import Config
from server.driver_ui.mock import MockDriver
from server.driver_ui.presets import PresetStore, merge_base_mode
from server.driver_ui.service import Controller, OpenDialog, map_coordinates


@pytest.fixture
def client(tmp_path):
    config = Config(backend="mock", upload_dir=tmp_path, password="test-password")
    with TestClient(create_app(config)) as test:
        yield test


def test_driver_websocket_and_preset_lifecycle(client, tmp_path):
    body = {"printer": COLOR_NAME, "name": "彩色照片"}
    query = {"printer": COLOR_NAME}
    assert client.post("/api/driver-ui", json=body).status_code == 401
    assert client.post("/api/login", json={"password": "test-password"}).is_success
    first = client.post("/api/driver-ui", json=body).json()
    route = f"/api/driver-ui/{first['session_id']}/ws"
    assert client.post("/api/driver-ui", json=body).status_code == 409
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(route, headers={"origin": "http://elsewhere"}):
        pass
    with client.websocket_connect(route, headers={"origin": "http://testserver"}) as ws:
        frame = ws.receive_json()["windows"][0]
        with Image.open(io.BytesIO(base64.b64decode(frame["jpeg"]))) as image:
            assert image.size == (320, 160)
        ws.send_json({"type": "click", "window": frame["id"], "x": -1, "y": 0.5})
        ws.send_json({"type": "text", "window": "unrecognized", "text": "ignore"})
        ws.send_json({"type": "click", "window": frame["id"], "x": 0.5, "y": 0.25})
        ws.send_json({"type": "text", "window": frame["id"], "text": "中文"})
        ws.send_json({"type": "wheel", "window": frame["id"], "x": 0.5, "y": 0.25, "delta": 120})
        ws.send_json({"type": "key", "window": frame["id"], "key": "Enter"})
        while (reply := ws.receive_json())["type"] == "windows":
            pass
        preset_id = reply["preset"]["id"]
    store = PresetStore(tmp_path / "presets")
    blob = store.resolve(COLOR_NAME, "mock-driver-v1", preset_id)
    assert b"[160, 40]" in blob and "中文".encode() in blob
    assert b"ignore" not in blob
    url = f"/api/driver-presets/{preset_id}"
    item = client.patch(url, params=query, json={"name": "重命名", "is_default": True}).json()
    assert item["is_default"] and item["name"] == "重命名"
    assert store.resolve(COLOR_NAME, "mock-driver-v1") == blob
    assert not store.list(COLOR_NAME, "different-driver")[0]["valid"]
    assert store.resolve(COLOR_NAME, "different-driver") is None
    with pytest.raises(ValueError, match="失效"):
        store.resolve(COLOR_NAME, "different-driver", preset_id)
    second = client.post("/api/driver-ui", json=body | {"base_preset_id": preset_id}).json()
    with client.websocket_connect(f"/api/driver-ui/{second['session_id']}/ws",
                                  headers={"origin": "http://testserver"}) as ws:
        frame = ws.receive_json()["windows"][0]
        ws.send_json({"type": "key", "window": frame["id"], "key": "Enter"})
        while (reply := ws.receive_json())["type"] == "windows":
            pass
        new_id = reply["preset"]["id"]
    assert store.resolve(COLOR_NAME, "mock-driver-v1", new_id) != blob
    assert client.delete(url, params=query).is_success


def test_driver_idle_releases_lock_and_does_not_create_preset(tmp_path):
    driver = MockDriver(MockBackend(tmp_path / "out"))
    store = PresetStore(tmp_path / "presets")
    controller = Controller(driver, store, idle=0.05)
    first = controller.start(OpenDialog(printer=COLOR_NAME, name="Timeout"))
    assert first.done.wait(2)
    assert first.result == {"type": "cancelled"} and not store.list(COLOR_NAME, "mock-driver-v1")
    second = controller.start(OpenDialog(printer=COLOR_NAME, name="Next"))
    controller.stop(second)
    assert second.done.wait(2)


def test_driver_mapping_and_base_overlay_order():
    assert map_coordinates(0.999, 0.25, 320, 160) == (319, 40)
    assert map_coordinates(1, 0, 320, 160) is None
    assert map_coordinates(float("nan"), 0, 320, 160) is None
    preset = {"private": True, "paper": "preset"}
    advanced = lambda mode: mode | {"paper": "advanced", "quality": "high"}
    mode = merge_base_mode({}, preset, advanced)
    final = mode | {"paper": "basic"}
    assert final == {"private": True, "paper": "basic", "quality": "high"}
    assert merge_base_mode({"default": True}, None, advanced)["default"]


def test_web_preview_and_print_receive_same_private_preset(client, tmp_path, monkeypatch):
    driver_data = b'{"saved":"bytes"}'
    store = PresetStore(tmp_path / "presets")
    created = store.create(COLOR_NAME, "mock-driver-v1", "Preset", driver_data)
    observations = []
    sheet = MockBackend.sheet
    run = MockBackend.print_document

    def preview(self, name, settings, landscape):
        observations.append(("preview", settings._driver_preset))
        return sheet(self, name, settings, landscape)

    def print_document(self, name, settings, document, pages, job_id, file_name):
        observations.append(("print", settings._driver_preset))
        return run(self, name, settings, document, pages, job_id, file_name)

    monkeypatch.setattr(MockBackend, "sheet", preview)
    monkeypatch.setattr(MockBackend, "print_document", print_document)
    assert client.post("/api/login", json={"password": "test-password"}).is_success
    buf = io.BytesIO()
    Image.new("RGB", (16, 32), "black").save(buf, "PNG")
    upload = client.post("/api/files", files={"file": ("sample.png", buf.getvalue())}).json()
    body = {"printer": COLOR_NAME, "file_id": upload["file_id"],
            "settings": {"paper_id": 9, "dpi": 300, "preset_id": created["id"]}}
    assert client.post("/api/preview", json=body).is_success
    assert client.post("/api/print", json=body).is_success
    assert observations[0] == ("preview", driver_data)
    assert ("print", driver_data) in observations
    body["settings"].pop("preset_id")
    assert client.post("/api/preview", json=body).is_success
    assert observations[-1] == ("preview", None)


def test_driver_preset_crud_without_password_keeps_origin_check(tmp_path):
    with TestClient(create_app(Config(backend="mock", upload_dir=tmp_path))) as client:
        query = {"printer": COLOR_NAME}
        reply = client.get("/api/driver-presets", params=query)
        assert reply.json() == {"supported": True, "presets": []}
        opened = client.post("/api/driver-ui", json={"printer": COLOR_NAME, "name": "Preset"})
        assert opened.is_success and not client.cookies
        path = f"/api/driver-ui/{opened.json()['session_id']}/ws"
        for headers in ({}, {"origin": "http://other"}):
            with pytest.raises(WebSocketDisconnect), client.websocket_connect(path, headers=headers):
                pass
        with client.websocket_connect(path, headers={"origin": "http://testserver"}) as ws:
            frame = ws.receive_json()["windows"][0]
            ws.send_json({"type": "key", "window": frame["id"], "key": "Enter"})
            while (reply := ws.receive_json())["type"] == "windows":
                pass
            assert reply["type"] == "saved"
        item = f"/api/driver-presets/{reply['preset']['id']}"
        assert client.patch(item, params=query, json={"name": "Renamed"}).json()["name"] == "Renamed"
        assert client.delete(item, params=query).is_success


def test_password_still_required_for_same_origin_driver_websocket(client):
    assert client.post("/api/login", json={"password": "test-password"}).is_success
    opened = client.post("/api/driver-ui", json={"printer": COLOR_NAME, "name": "Protected"})
    assert opened.is_success
    client.cookies.clear()
    path = f"/api/driver-ui/{opened.json()['session_id']}/ws"
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(path, headers={"origin": "http://testserver"}):
        pass


def test_driver_websocket_on_uvicorn(tmp_path):
    import json
    import socket
    from threading import Thread

    import httpx
    import uvicorn
    from websockets.sync.client import connect

    config = Config(backend="mock", upload_dir=tmp_path, password="test-password")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        http = f"http://127.0.0.1:{port}"
        server = uvicorn.Server(uvicorn.Config(create_app(config), log_level="warning"))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 3
            while not server.started and time.monotonic() < deadline:
                time.sleep(0.01)
            assert server.started
            with httpx.Client(base_url=http, timeout=3) as client:
                auth = client.post("/api/login", json={"password": "test-password"})
                auth.raise_for_status()
                opened = client.post("/api/driver-ui", json={"printer": COLOR_NAME, "name": "Loopback"})
                opened.raise_for_status()
                session_id = opened.json()["session_id"]
                cookie = "winprint_session=" + client.cookies["winprint_session"]
                with connect(f"ws://127.0.0.1:{port}/api/driver-ui/{session_id}/ws",
                             origin=http, additional_headers={"Cookie": cookie},
                             open_timeout=3, close_timeout=2) as connection:
                    frame = json.loads(connection.recv(timeout=3))["windows"][0]
                    connection.send(json.dumps({"type": "key", "window": frame["id"], "key": "Enter"}))
                    while (event := json.loads(connection.recv(timeout=3)))["type"] == "windows":
                        pass
                    assert event["type"] == "saved"
        finally:
            server.should_exit = True
            thread.join(timeout=4)


def test_unattached_driver_session_expires_before_idle(tmp_path):
    driver = MockDriver(MockBackend(tmp_path / "out"))
    controller = Controller(driver, PresetStore(tmp_path / "presets"), idle=30, connect_timeout=0.05)
    first = controller.start(OpenDialog(printer=COLOR_NAME, name="No connection"))
    assert first.done.wait(2)
    assert first.result == {"type": "cancelled"}
    assert controller.attach(first.id) is None
    second = controller.start(OpenDialog(printer=COLOR_NAME, name="Next session"))
    assert controller.attach(second.id) is second
    assert not second.done.wait(0.1)
    controller.stop(second)
    assert second.done.wait(2)


def test_driver_proxy_origin_and_scoped_drag(monkeypatch, tmp_path):
    from server.driver_ui.service import normalized_origin

    assert normalized_origin("HTTPS://HOST:443") == normalized_origin("https://host")
    assert normalized_origin("http://[::1]:80") == normalized_origin("http://[::1]")
    assert normalized_origin("http://host:invalid") is None
    assert normalized_origin("http://user@host") is None
    assert normalized_origin("https://host/other") is None
    monkeypatch.setenv("WINPRINT_DRIVER_UI_ORIGIN", "https://PRINT.EXAMPLE:443")
    monkeypatch.setattr(MockDriver, "desktop_state", lambda self: "locked", raising=False)
    input_event = MockDriver.input

    def input_notice(self, session, frame, event, point):
        input_event(self, session, frame, event, point)
        return "locked desktop" if event.type == "drag" else None

    monkeypatch.setattr(MockDriver, "input", input_notice)
    with TestClient(create_app(Config(backend="mock", upload_dir=tmp_path, password="password"))) as proxy:
        assert proxy.post("/api/login", json={"password": "password"}).is_success
        opened = proxy.post("/api/driver-ui", json={"printer": COLOR_NAME, "name": "Drag"}).json()
        assert opened["desktop_state"] == "locked"
        path = f"/api/driver-ui/{opened['session_id']}/ws"
        with pytest.raises(WebSocketDisconnect), proxy.websocket_connect(path, headers={"origin": "https://other"}):
            pass
        with proxy.websocket_connect(path, headers={"origin": "https://print.example"}) as ws:
            frame = ws.receive_json()["windows"][0]
            drag = {"type": "drag", "window": frame["id"], "x": 0.25, "y": 0.25, "end_y": 0.75}
            ws.send_json(drag | {"end_x": 1.5})
            ws.send_json(drag | {"end_x": 0.75})
            assert ws.receive_json() == {"type": "notice", "detail": "locked desktop"}
            ws.send_json({"type": "key", "window": frame["id"], "key": "Enter"})
            while (reply := ws.receive_json())["type"] in ("windows", "notice"):
                pass
            data = PresetStore(tmp_path / "presets").resolve(COLOR_NAME, "mock-driver-v1", reply["preset"]["id"])
            assert data.count(b'"drag"') == 1
            assert b"[[80, 40], [240, 120]]" in data


@pytest.mark.parametrize(("name", "event", "style", "action"), [
    ("Button", "click", 0, "notify-button"),
    ("BUTTON", "click", 3, "toggle-button"),
    ("Button", "click", 6, "toggle-button"),
    ("Button", "click", 9, "radio-button"),
    ("Button", "click", 7, "ignore"),
    ("Button", "click", 11, "click-button"),
    ("ComboBox", "click", 3, "open-combo"),
    ("ComboLBox", "click", 0, "select-combo"),
    ("Edit", "text", 0, "replace-selection"),
    ("SysTabControl32", "click", 0, "select-tab"),
    ("ScrollBar", "click", 1, "scroll"),
    ("VendorControl", "click", 0, None),
])
def test_driver_control_class_routes_without_desktop(name, event, style, action):
    from server.driver_ui.controls import control_action

    assert control_action(name, event, style) == action


def test_driver_scrollbar_click_semantics():
    from server.driver_ui.controls import scroll_click

    assert [scroll_click(x, 100, 200, 140, 160, 10) for x in
            (99, 101, 120, 150, 175, 195, 200)] == [None, 0, 2, None, 3, 1, None]


def test_windows_semantic_clicks_send_control_messages(monkeypatch):
    import ctypes
    import importlib.util
    import sys
    from pathlib import Path
    from types import SimpleNamespace
    from unittest.mock import Mock

    for name in ("pywintypes", "win32api", "win32con", "win32gui", "win32print", "win32process"):
        monkeypatch.setitem(sys.modules, name, SimpleNamespace())
    monkeypatch.setattr(ctypes, "WinDLL", lambda *args, **kwargs: Mock(), raising=False)
    path = Path(__file__).resolve().parents[1] / "server" / "driver_ui" / "win32.py"
    spec = importlib.util.spec_from_file_location("server.driver_ui._win32_test", path)
    windows = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(windows)

    driver = windows.WindowsDriver(None)
    session = object()
    driver._command = Mock()
    driver._combo_for_popup = Mock(return_value=11)
    driver._belongs = Mock(return_value=True)
    windows.con.BM_GETCHECK = 0x00F0
    messages = []

    def send(hwnd, message, wparam=0, lparam=0):
        messages.append((hwnd, message, wparam))
        return {0x00F0: 1, 0x01A9: 2, 0x0147: 0, 0x014E: 2, 0x014F: 1}.get(message, 0)

    windows.send_control = send
    driver._click_control(session, 12, "toggle-button", 3, (0, 0))
    driver._click_control(session, 13, "click-button", 11, (0, 0))
    driver._click_control(session, 11, "open-combo", 3, (0, 0))
    driver._click_control(session, 14, "select-combo", 0, (3, 4))
    assert messages == [
        (12, 0x00F0, 0), (12, 0x00F1, 0), (13, 0x00F5, 0),
        (11, 0x0157, 0), (11, 0x014F, 1), (14, 0x01A9, 0),
        (11, 0x0147, 0), (11, 0x014E, 2), (11, 0x014F, 0),
    ]
    assert [(call.args[1], call.args[2]) for call in driver._command.call_args_list] == [(12, 0), (11, 1)]


def test_related_windows_track_modal_and_external_processes_in_z_order():
    from server.driver_ui.windows import Window, WindowTracker, close_target

    processes = {1: (0, "pythonw.exe"), 5: (0, "e_yati123.exe"), 7: (0, "chrome.exe")}
    old_chrome = Window(70, 7, 7, 0, "Existing browser", "Chrome")
    owner = Window(10, 1, 1, 0, "", "Static", visible=False)
    main = Window(11, 1, 1, 10, "EPSON L15160 Series", "#32770")
    tracker = WindowTracker(1, 1, 10, main.title, [old_chrome], processes)
    assert [item.window.handle for item in tracker.update([main, owner, old_chrome], processes, 11)] == [11]
    from dataclasses import replace

    main = replace(main, enabled=False)
    epson = Window(50, 5, 5, 0, main.title + " 近似墨量", "#32770")
    browser = Window(80, 8, 8, 0, "EPSON 官网", "Chrome")
    leaf = Window(90, 9, 9, 0, "Driver child", "#32770")
    owned = Window(72, 72, 7, 11, "Owned browser", "Chrome")
    same_process = Window(12, 12, 1, 0, "Other driver thread", "#32770")
    processes |= {8: (9, "msedge.exe"), 9: (1, "helper.exe")}
    related = tracker.update([epson, browser, leaf, owned, same_process, old_chrome, main], processes, 50)
    assert [(item.window.handle, item.external) for item in related] == [
        (50, False), (80, True), (90, False), (72, True), (12, False), (11, False),
    ]
    assert close_target(related, popup_only=True).window == epson
    after = tracker.update([browser, leaf, main, old_chrome], processes, 90)
    assert close_target(after).window == leaf
    after = tracker.update([browser, replace(main, enabled=True), old_chrome], processes, 11)
    assert close_target(after).window.handle == 11
    assert close_target(after, popup_only=True) is None


def test_driver_websocket_external_notice_and_popup_close(client, monkeypatch):
    from dataclasses import replace

    from server.driver_ui.service import Frame

    frames = MockDriver.frames
    stage = {"popup": True, "external": True}

    def related(self, session):
        main = frames(self, session)[0]
        return ([replace(main, handle=2, identity=(2, 40, 40), popup=True)] if stage["popup"] else []) + [
            replace(main, enabled=not stage["popup"]),
        ] + ([Frame(3, "Epson help", 0, 0, b"private data", "msedge.exe", external=True)]
             if stage["external"] else [])

    def close_popup(self, session):
        stage["popup"] = False

    def close_external(self, session, frame):
        assert frame.handle == 3
        stage["external"] = False

    monkeypatch.setattr(MockDriver, "frames", related)
    monkeypatch.setattr(MockDriver, "close_popup", close_popup)
    monkeypatch.setattr(MockDriver, "close_external", close_external)
    assert client.post("/api/login", json={"password": "test-password"}).is_success
    opened = client.post("/api/driver-ui", json={"printer": COLOR_NAME, "name": "Modal"}).json()
    with client.websocket_connect(f"/api/driver-ui/{opened['session_id']}/ws",
                                  headers={"origin": "http://testserver"}) as ws:
        popup, main, external = ws.receive_json()["windows"]
        assert popup["popup"] and not main["enabled"]
        assert external["external"] and external["process"] == "msedge.exe" and "jpeg" not in external
        ws.send_json({"type": "click", "window": external["id"], "x": 0.5, "y": 0.5})
        ws.send_json({"type": "close_popup"})
        main, external = ws.receive_json()["windows"]
        assert main["enabled"]
        ws.send_json({"type": "close_external", "window": external["id"]})
        assert [item["id"] for item in ws.receive_json()["windows"]] == [main["id"]]
        ws.send_json({"type": "key", "window": main["id"], "key": "Enter"})
        while (reply := ws.receive_json())["type"] == "windows":
            pass
        assert reply["type"] == "saved"
