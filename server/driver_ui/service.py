import asyncio
import base64
import hashlib
import logging
import math
import os
import secrets
import time
from dataclasses import dataclass, field
from threading import Event, Lock, Thread
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field, ValidationError
from starlette.concurrency import run_in_threadpool

log = logging.getLogger(__name__)
IDLE_SECONDS = 300
CONNECT_SECONDS = 15
KEYS = {"Tab", "Enter", "Escape", "Backspace", "Delete", "ArrowLeft", "ArrowRight",
        "ArrowUp", "ArrowDown", "Home", "End", "PageUp", "PageDown", "Space"}


def normalized_origin(value):
    try:
        parts = urlsplit(value or "")
        if (parts.scheme not in ("http", "https") or not parts.hostname
                or parts.username is not None or parts.path or parts.query or parts.fragment):
            return None
        port = parts.port
        return parts.scheme, parts.hostname.lower(), port if port is not None else (
            443 if parts.scheme == "https" else 80)
    except ValueError:
        return None


def map_coordinates(x, y, width, height):
    if x is None or y is None or not math.isfinite(x) or not math.isfinite(y):
        return None
    if not (0 <= x < 1 and 0 <= y < 1 and width > 0 and height > 0):
        return None
    return min(width-1, int(x*width)), min(height-1, int(y*height))


@dataclass(frozen=True)
class Frame:
    handle: int
    title: str
    width: int
    height: int
    jpeg: bytes
    process: str = ""
    external: bool = False
    popup: bool = False
    enabled: bool = True
    identity: tuple | None = None


class DriverInput(BaseModel):
    type: Literal["click", "drag", "wheel", "text", "key", "cancel", "close_popup", "close_external"]
    window: str = ""
    x: float | None = None
    y: float | None = None
    end_x: float | None = None
    end_y: float | None = None
    delta: int = Field(default=0, ge=-1200, le=1200)
    text: str = Field(default="", max_length=256)
    key: str = ""


class OpenDialog(BaseModel):
    printer: str
    name: str = Field(min_length=1, max_length=100)
    base_preset_id: str | None = None


class EditPreset(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    is_default: bool | None = None


@dataclass
class Session:
    id: str
    printer: str
    title: str
    signature: str
    base: bytes | None
    stop: Event = field(default_factory=Event)
    done: Event = field(default_factory=Event)
    lock: Lock = field(default_factory=Lock)
    touched: float = field(default_factory=time.monotonic)
    result: dict | None = None
    connected: bool = False
    windows: dict = field(default_factory=dict)
    tracking_lock: Lock = field(default_factory=Lock)
    tracker: object | None = None
    related: dict = field(default_factory=dict)
    focus: dict = field(default_factory=dict)
    thread_id: int | None = None
    owner: int | None = None
    desktop_state: str = "unknown"
    notice: str = ""
    input_buffers: list = field(default_factory=list)
    cancel_window: int | None = None
    cancel_attempt: int = 0


class Controller:
    def __init__(self, driver, store, idle=IDLE_SECONDS, connect_timeout=CONNECT_SECONDS):
        self.driver = driver
        self.store = store
        self.idle = idle
        self.connect_timeout = connect_timeout
        self.lock = Lock()
        self.session = None

    def start(self, body):
        signature = self.driver.signature(body.printer)
        title = body.name.strip()
        if not title:
            raise ValueError("预设名称不能为空")
        base = self.store.resolve(body.printer, signature, body.base_preset_id, use_default=False)
        with self.lock:
            if self.session and not self.session.done.is_set():
                raise HTTPException(409, "已有驱动对话框打开")
            session = Session(secrets.token_urlsafe(24), body.printer, title, signature, base)
            probe_desktop = getattr(self.driver, "desktop_state", None)
            if probe_desktop:
                session.desktop_state = probe_desktop()
            self.session = session
            Thread(target=self._run, args=(session,), name="driver-dialog", daemon=True).start()
            Thread(target=self._watch, args=(session,), name="driver-dialog-watchdog", daemon=True).start()
            return session

    def _run(self, session):
        try:
            data = self.driver.open(session)
            with session.lock:
                if data and not session.stop.is_set():
                    if self.driver.signature(session.printer) != session.signature:
                        raise ValueError("驱动版本已改变，无法保存预设")
                    preset = self.store.create(session.printer, session.signature, session.title, data)
                    session.result = {"type": "saved", "preset": preset}
                else:
                    session.result = {"type": "cancelled"}
        except Exception as exc:
            log.exception("Driver UI failed")
            session.result = {"type": "error", "detail": str(exc)[:240]}
        finally:
            session.done.set()

    def stop(self, session):
        with session.lock:
            session.stop.set()

    def _watch(self, session):
        while not session.done.wait(min(0.5, self.idle, self.connect_timeout)):
            with session.lock:
                timeout = self.idle if session.connected else min(self.idle, self.connect_timeout)
                if time.monotonic() - session.touched >= timeout:
                    session.stop.set()
            if session.stop.is_set():
                try:
                    self.driver.cancel(session)
                except Exception:
                    log.debug("Cannot yet close driver dialog", exc_info=True)

    def attach(self, identifier):
        with self.lock:
            session = self.session
            if session is None or not secrets.compare_digest(session.id, identifier) or session.connected:
                return None
            with session.lock:
                if session.stop.is_set():
                    return None
                session.connected = True
                session.touched = time.monotonic()
            return session

    def frames(self, session):
        frames = self.driver.frames(session)
        with session.lock:
            previous = {frame.identity or frame.handle: token for token, frame in session.windows.items()}
            session.windows = {previous.get(f.identity or f.handle) or secrets.token_hex(8): f for f in frames}
            return list(session.windows.items())

    def input(self, session, event):
        with session.lock:
            if session.done.is_set() or session.stop.is_set():
                return
            if event.type == "cancel":
                session.stop.set()
                return
            if event.type == "close_popup":
                session.notice = self.driver.close_popup(session) or ""
                session.touched = time.monotonic()
                return
            frame = session.windows.get(event.window)
            if frame is None:
                return
            if event.type == "close_external":
                if frame.external:
                    session.notice = self.driver.close_external(session, frame) or ""
                    session.touched = time.monotonic()
                return
            if frame.external or not frame.enabled:
                return
            point = None
            if event.type in ("click", "drag", "wheel"):
                point = map_coordinates(event.x, event.y, frame.width, frame.height)
                if point is None:
                    return
                if event.type == "drag":
                    end = map_coordinates(event.end_x, event.end_y, frame.width, frame.height)
                    if end is None:
                        return
                    point = (point, end)
            elif event.type == "key" and event.key not in KEYS:
                return
            elif event.type == "text" and (not event.text or not event.text.isprintable()):
                return
            session.notice = self.driver.input(session, frame, event, point) or ""
            session.touched = time.monotonic()


def router(controller, cookie_name, cookie_secret, require_password):
    api = APIRouter(prefix="/api")
    reverse_proxy_origin = normalized_origin(os.getenv("WINPRINT_DRIVER_UI_ORIGIN"))

    def signature(printer):
        return controller.driver.signature(printer)

    @api.get("/driver-presets")
    def presets(printer: str):
        if not controller.driver.supports(printer):
            return {"supported": False, "presets": []}
        return {"supported": True, "presets": controller.store.list(printer, signature(printer))}

    @api.patch("/driver-presets/{preset_id}")
    def edit(preset_id: str, printer: str, body: EditPreset):
        try:
            return controller.store.edit(printer, signature(printer), preset_id, body.name, body.is_default)
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc

    @api.delete("/driver-presets/{preset_id}")
    def remove(preset_id: str, printer: str):
        try:
            controller.store.delete(printer, preset_id)
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {"ok": True}

    @api.post("/driver-ui")
    def open_dialog(body: OpenDialog):
        try:
            session = controller.start(body)
            return {"session_id": session.id, "desktop_state": session.desktop_state}
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc

    @api.websocket("/driver-ui/{session_id}/ws")
    async def websocket(ws: WebSocket, session_id: str):
        scheme = "https" if ws.url.scheme == "wss" else "http"
        direct = normalized_origin(f"{scheme}://{ws.headers.get('host', '')}")
        origin = normalized_origin(ws.headers.get("origin"))
        cookie = ws.cookies.get(cookie_name, "").encode("utf-8")
        if (origin is None or origin not in (direct, reverse_proxy_origin)
                or require_password and not secrets.compare_digest(cookie, cookie_secret.encode())):
            await ws.close(code=1008)
            return
        session = controller.attach(session_id)
        if session is None:
            await ws.close(code=1008)
            return
        try:
            await ws.accept()
        except Exception:
            controller.stop(session)
            raise
        previous = {}

        async def send_frames():
            nonlocal previous
            notice = ""
            while not session.done.is_set():
                windows = []
                current = {}
                try:
                    frames = await run_in_threadpool(controller.frames, session)
                except Exception:
                    log.debug("Cannot capture driver windows", exc_info=True)
                    frames = []
                for token, frame in frames:
                    fingerprint = (frame.title, frame.width, frame.height, frame.process, frame.external,
                                   frame.popup, frame.enabled, hashlib.sha256(frame.jpeg).digest())
                    current[token] = fingerprint
                    window = {"id": token, "title": frame.title, "width": frame.width, "height": frame.height,
                              "process": frame.process, "external": frame.external, "popup": frame.popup,
                              "enabled": frame.enabled, "has_frame": bool(frame.jpeg) and not frame.external}
                    if frame.jpeg and not frame.external and previous.get(token) != fingerprint:
                        window["jpeg"] = base64.b64encode(frame.jpeg).decode("ascii")
                    windows.append(window)
                if notice != session.notice:
                    notice = session.notice
                    await ws.send_json({"type": "notice", "detail": notice})
                if previous != current or list(previous) != list(current):
                    await ws.send_json({"type": "windows", "windows": windows})
                    previous = current
                await asyncio.sleep(0.2)
            await ws.send_json(session.result)
            await ws.close()

        async def receive_inputs():
            while True:
                raw = await ws.receive_text()
                if len(raw) > 4096:
                    await ws.close(code=1009)
                    return
                try:
                    event = DriverInput.model_validate_json(raw)
                except ValidationError:
                    continue
                await run_in_threadpool(controller.input, session, event)

        tasks = [asyncio.create_task(send_frames()), asyncio.create_task(receive_inputs())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if not session.done.is_set():
                controller.stop(session)

    return api
