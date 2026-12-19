import asyncio
import hashlib
import io
import json
import logging
import re
import secrets
import shutil
import sys
import time
from contextlib import asynccontextmanager, contextmanager
from dataclasses import asdict
from pathlib import Path
from threading import Lock
from types import SimpleNamespace
from urllib.parse import quote

import uvicorn
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.utils import get_openapi
from fastapi.responses import FileResponse, JSONResponse
from fastapi.security import HTTPBearer
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.formparsers import MultiPartException, MultiPartParser

from .backends.base import PrinterError, PrinterNotFound
from .config import Config, ROOT, TTL_SECONDS, prioritize_printers
from .documents import EXTENSIONS, Document, page_ranges
from .jobs import Job, JobNotFound, JobPrinterUnavailable, Jobs
from .layout import DeviceSettings, Settings, landscape_for, paper_size, place, render_sheet
from .labels.models import (CancelResult, ErrorResponse, JobInfo, Label, LabelPrintRequest, LabelSettings,
                            LabelPrintResult, LabelRenderRequest, PrinterCapabilities, PrinterInfo,
                            PrintResult, RenderRequest, TemplateInfo)
from .labels.batches import BatchStore
from .labels.paper import label_sizes, label_stock, printable_warnings, printer_kind
from .labels.render import MAX_IMAGE_BYTES, LabelDocument, render_label, validate_label_images
from .labels.store import TemplateStore
from .printer_filter import filter_printers, is_virtual_printer, recommended_queue_names

log = logging.getLogger(__name__)
COOKIE = "winprint_session"
PREVIEW_DPI = 110
ID_PATTERNS = {prefix: re.compile(rf"{prefix}_[0-9a-f]{{32}}") for prefix in ("f", "p")}
LABEL_BODY_LIMIT = 8 * 1024 * 1024


class LoginRequest(BaseModel):
    password: str


class NoCacheStaticFiles(StaticFiles):
    """静态资源（index.html / *.js / *.css）统一 no-cache：每次协商缓存，ETag/Last-Modified 保留，304 照常生效。"""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


class PrintRequest(BaseModel):
    file_id: str
    printer: str
    settings: Settings


class UploadTooLarge(MultiPartException):
    pass


def _id(prefix):
    return f"{prefix}_{secrets.token_hex(16)}"


def _directory(root, prefix, identifier):
    if ID_PATTERNS[prefix].fullmatch(identifier):
        path = root / identifier
        if path.is_dir() and time.time() - path.stat().st_mtime < TTL_SECONDS:
            return path
    raise HTTPException(404, "文件不存在或已过期" if prefix == "f" else "预览不存在或已过期")


def _save_upload(upload, root, limit):
    name = (upload.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    extension = Path(name).suffix.lower()
    if extension not in EXTENSIONS:
        raise HTTPException(415, "不支持该文件格式")
    file_id = _id("f")
    directory = root / file_id
    directory.mkdir()
    path = directory / "source"
    try:
        total = 0
        with path.open("wb") as target:
            while chunk := upload.file.read(1024 * 1024):
                total += len(chunk)
                if total > limit:
                    raise HTTPException(413, "上传文件超过大小限制")
                target.write(chunk)
        document = Document.inspect(path, EXTENSIONS[extension])
        metadata = dict(file_id=file_id, name=name, kind=document.kind,
                        pages=len(document.sizes), page_sizes_mm=document.sizes)
        (directory / "metadata.json").write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")
        return metadata
    except Exception:
        shutil.rmtree(directory, ignore_errors=True)
        raise


def create_app(config=None):
    config = config or Config.from_env()
    if config.backend == "mock":
        from .backends.mock import MockBackend
        backend = MockBackend(config.upload_dir / "out", max_copies=config.max_copies)
    elif config.backend == "win32" and sys.platform == "win32":
        from .backends.win32 import Win32Backend
        backend = Win32Backend(max_copies=config.max_copies)
    else:
        raise ValueError("WINPRINT_BACKEND 必须为 mock，或在 Windows 下使用 win32")

    if config.ipp_upstreams:
        from .ipp.upstream import RelayBackend
        backend = RelayBackend(backend, config.ipp_upstreams, verify=config.ipp_upstream_verify,
                               max_copies=config.max_copies)

    from .backends.cache import CachedBackend
    backend = CachedBackend(backend)

    files = config.upload_dir / "files"
    previews = config.upload_dir / "previews"
    jobs = Jobs(backend)
    data_lock = Lock()
    session = secrets.token_hex(32)
    from .driver_ui.presets import PresetStore
    from .driver_ui.service import Controller, router as driver_ui_router
    if config.backend == "win32":
        from .driver_ui.win32 import WindowsDriver
        driver = WindowsDriver(backend)
    else:
        from .driver_ui.mock import MockDriver
        driver = MockDriver(backend)
    preset_store = PresetStore(config.upload_dir / "presets")
    label_store = TemplateStore(config.upload_dir / "labels")
    batch_store = BatchStore(config.upload_dir / "label-batches")
    driver_ui = Controller(driver, preset_store)
    active_files = {}
    ipp_service = None
    if config.ipp_enabled:
        from .ipp.service import IppService, create_ipp_app
        ipp_service = IppService(config, backend, jobs)
        ipp_app = create_ipp_app(ipp_service)

    @contextmanager
    def lease_file(file_id):
        with data_lock:
            directory = _directory(files, "f", file_id)
            active_files[file_id] = active_files.get(file_id, 0) + 1
        try:
            yield directory
        finally:
            with data_lock:
                active_files[file_id] -= 1
                if not active_files[file_id]:
                    del active_files[file_id]

    def cleanup():
        cutoff = time.time() - TTL_SECONDS
        with data_lock:
            for root, prefix in ((files, "f"), (previews, "p")):
                for path in root.iterdir():
                    if (path.name not in active_files and ID_PATTERNS[prefix].fullmatch(path.name)
                            and path.is_dir()):
                        if path.stat().st_mtime <= cutoff:
                            shutil.rmtree(path)
        if ipp_service is not None:
            ipp_service.expire()

    async def cleanup_loop():
        while True:
            await asyncio.sleep(60)
            try:
                await run_in_threadpool(cleanup)
            except OSError:
                log.exception("清理过期文件失败")

    async def upstream_loop():
        while True:
            await run_in_threadpool(backend.probe_upstreams)
            await asyncio.sleep(10)

    @asynccontextmanager
    async def lifespan(app):
        files.mkdir(parents=True, exist_ok=True)
        previews.mkdir(parents=True, exist_ok=True)
        await run_in_threadpool(cleanup)
        tasks = [asyncio.create_task(cleanup_loop())]
        if config.ipp_upstreams:
            tasks.append(asyncio.create_task(upstream_loop()))
        discovery = None
        if ipp_service is not None and app.state.advertise_ipp:
            from .ipp.discovery import Discovery
            discovery = Discovery(ipp_service)
            discovery.start()
        try:
            yield
        finally:
            if driver_ui.session is not None:
                driver_ui.stop(driver_ui.session)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if discovery is not None:
                await run_in_threadpool(discovery.close)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.advertise_ipp = False
    app.state.ipp = ipp_app if ipp_service is not None else None

    @app.middleware("http")
    async def authorize(request, call_next):
        path = request.url.path
        if path == "/api" or path.startswith("/api/"):
            is_login = path == "/api/login" and request.method == "POST"
            cookie = request.cookies.get(COOKIE, "").encode("utf-8")
            is_v1 = path == "/api/v1" or path.startswith("/api/v1/")
            if is_v1 and config.api_token:
                auth = request.headers.get("authorization", "")
                scheme, _, token = auth.partition(" ")
                if scheme.lower() != "bearer" or not secrets.compare_digest(
                    token.encode("utf-8"), config.api_token.encode("utf-8")
                ):
                    return JSONResponse({"detail": "API 令牌无效或缺失"}, status_code=401,
                                        headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"})
            if not is_v1 and config.password and not is_login and not secrets.compare_digest(cookie, session.encode()):
                return JSONResponse({"detail": "请先登录"}, status_code=401)
            if request.method in ("POST", "PUT") and (
                path.startswith("/api/labels/") or path.startswith("/api/v1/labels/")
            ):
                chunks, total = [], 0
                async for chunk in request.stream():
                    total += len(chunk)
                    if total > LABEL_BODY_LIMIT:
                        return JSONResponse({"detail": "标签请求超过 8 MiB 限制"}, status_code=413,
                                            headers={"Cache-Control": "no-store"})
                    chunks.append(chunk)
                request._body = b"".join(chunks)
            try:
                response = await call_next(request)
            except Exception:
                log.exception("请求处理失败")
                response = JSONResponse({"detail": "服务器处理请求失败"}, status_code=500)
            response.headers["Cache-Control"] = "no-store"
            return response
        return await call_next(request)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request, exc):
        detail = {404: "资源不存在", 405: "请求方法不受支持"}.get(exc.status_code, "请求处理失败")
        if isinstance(exc, HTTPException) and isinstance(exc.detail, str):
            detail = exc.detail
        return JSONResponse({"detail": detail}, status_code=exc.status_code, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        parts = []
        for entry in exc.errors():
            field = ".".join(map(str, entry["loc"][1:]))
            # 模型级校验（如 label 与 template_id 互斥）没有字段路径，改用校验信息
            parts.append(field or str(entry.get("msg", "")).removeprefix("Value error, "))
        fields = "、".join(part for part in parts if part)
        detail = f"请求参数缺失或无效（{fields}）" if fields else "请求参数缺失或无效"
        return JSONResponse({"detail": detail}, status_code=422)

    @app.exception_handler(ValueError)
    @app.exception_handler(PrinterNotFound)
    @app.exception_handler(PrinterError)
    async def operation_error(request, exc):
        status = 404 if isinstance(exc, PrinterNotFound) else 502 if isinstance(exc, PrinterError) else 400
        return JSONResponse({"detail": str(exc)}, status_code=status)

    @app.post("/api/login")
    def login(body: LoginRequest, request: Request, response: Response):
        if config.password and not secrets.compare_digest(body.password.encode(), config.password.encode()):
            raise HTTPException(401, "口令错误")
        if config.password:
            response.set_cookie(COOKIE, session, httponly=True, samesite="lax",
                                secure=request.url.scheme == "https", path="/api")
        return {"ok": True}

    def ensure_printer_visible(name, *, allow_missing=False):
        printer = next((item for item in backend.printers() if item["name"] == name), None)
        if printer is None and not allow_missing:
            raise PrinterNotFound("打印机不存在")
        if printer and not config.show_virtual_printers and is_virtual_printer(printer):
            raise PrinterNotFound("打印机不存在")

    @app.get("/api/printers")
    def printers():
        visible = filter_printers(backend.printers(), config.show_virtual_printers)
        if not config.show_ipp_aliases:
            visible = [printer for printer in visible if not printer.get("native_ipp")]
        return prioritize_printers(visible, config.preferred_printer)

    @app.get("/api/printers/{name:path}/capabilities")
    def capabilities(name: str, refresh: bool = False):
        if refresh:
            backend.refresh(name)
            if ipp_service is not None:
                ipp_service.refresh(name.removesuffix(" (IPP)"))
        ensure_printer_visible(name)
        return backend.capabilities(name)

    @app.get("/api/printers/{name:path}/advanced")
    def advanced_capabilities(name: str, refresh: bool = False):
        if refresh:
            backend.refresh(name)
            if ipp_service is not None:
                ipp_service.refresh(name.removesuffix(" (IPP)"))
        ensure_printer_visible(name)
        return backend.advanced_capabilities(name)

    @app.post("/api/files")
    async def upload(request: Request):
        if request.headers.get("content-type", "").split(";", 1)[0].lower() != "multipart/form-data":
            raise HTTPException(415, "请用 multipart/form-data 上传文件")
        limit = config.max_upload_bytes
        envelope_limit = limit + 64 * 1024

        async def limited_stream():
            total = 0
            async for chunk in request.stream():
                total += len(chunk)
                if total > envelope_limit:
                    raise UploadTooLarge("上传文件超过大小限制")
                yield chunk

        parser = MultiPartParser(request.headers, limited_stream(), max_files=1,
                                 max_fields=0, max_part_size=64 * 1024)
        try:
            form = await parser.parse()
        except UploadTooLarge as exc:
            raise HTTPException(413, exc.message) from exc
        except (MultiPartException, ValueError) as exc:
            raise HTTPException(400, "上传格式无效，请提交一个 file 字段") from exc
        try:
            source = form.get("file")
            if not isinstance(source, UploadFile):
                raise HTTPException(400, "缺少上传文件 file")
            return await run_in_threadpool(_save_upload, source, files, limit)
        finally:
            await form.close()

    @app.delete("/api/files/{file_id}")
    def delete_file(file_id: str):
        with data_lock:
            if file_id in active_files:
                raise HTTPException(409, "文件正在处理，请稍后删除")
            shutil.rmtree(_directory(files, "f", file_id))
        return {"ok": True}

    def prepare_document(body, document, *, copies=1):
        body.settings.validate_copies(config.max_copies)
        ensure_printer_visible(body.printer)
        pages = page_ranges(body.settings.page_ranges, len(document.sizes))
        caps = backend.capabilities(body.printer)
        backend.validate(body.settings, caps)
        settings = body.settings if caps["color"] else body.settings.model_copy(update={"color": "mono"})
        if settings.preset_id or preset_store.has_default(body.printer):
            try:
                settings._driver_preset = preset_store.resolve(body.printer, driver.signature(body.printer),
                                                               settings.preset_id)
            except LookupError as exc:
                raise HTTPException(404, str(exc)) from exc
        sheets = {}
        stock = paper_size(settings, caps)
        first = landscape_for(document.sizes[pages[0] - 1], settings, stock)
        ordered_orientations = (
            [first] if settings.duplex != "none"
            else list(dict.fromkeys(landscape_for(document.sizes[page - 1], settings, stock) for page in pages))
        )
        adjustments = backend.resolve_advanced(
            body.printer, settings, orientations=ordered_orientations, copies=copies
        )
        for page in pages:
            size = document.sizes[page - 1]
            landscape = landscape_for(size, settings, stock)
            if landscape not in sheets:
                sheets[landscape] = backend.preview_sheet(body.printer, settings, landscape, first)
            place(size, sheets[landscape], settings)
        return document, pages, settings, sheets, stock, adjustments

    def prepare(body, directory, *, copies=1):
        metadata = json.loads((directory / "metadata.json").read_text(encoding="utf-8"))
        document = Document(directory / "source", metadata["kind"], metadata["page_sizes_mm"])
        return (metadata, *prepare_document(body, document, copies=copies))

    @app.post("/api/preview")
    def preview(body: PrintRequest):
        body.settings.validate_copies(config.max_copies)
        with lease_file(body.file_id) as directory:
            _, document, pages, settings, sheets, stock, adjustments = prepare(body, directory)
            preview_id = _id("p")
            directory = previews / preview_id
            directory.mkdir()
            result = []
            try:
                for page in pages:
                    rotated = landscape_for(document.sizes[page - 1], settings, stock)
                    sheet = sheets[rotated]
                    landscape = sheet.width_mm > sheet.height_mm
                    with render_sheet(document, page, sheet, settings, PREVIEW_DPI) as image:
                        image.save(directory / f"{page}.png")
                    result.append(dict(index=page, url=f"/api/preview/{preview_id}/{page}.png",
                                       landscape=landscape))
            except Exception:
                shutil.rmtree(directory, ignore_errors=True)
                raise
            return dict(preview_id=preview_id, sheet=asdict(next(iter(sheets.values()))),
                        pages=result, adjustments=adjustments)

    @app.get("/api/preview/{preview_id}/{page}.png")
    def preview_image(preview_id: str, page: int):
        path = _directory(previews, "p", preview_id) / f"{page}.png"
        if not path.is_file():
            raise HTTPException(404, "预览页不存在")
        return FileResponse(path, media_type="image/png")

    @app.post("/api/print")
    def print_file(body: PrintRequest):
        body.settings.validate_copies(config.max_copies)
        with lease_file(body.file_id) as directory:
            metadata, document, pages, settings, _, _, adjustments = prepare(
                body, directory, copies=body.settings.copies
            )
            job = Job(_id("j"), metadata["name"], body.printer, len(pages))
            ids = jobs.submit(job, document, pages, settings)
            final_adjustments = (
                settings._resolved_adjustments
                if settings._resolved_adjustments is not None
                else adjustments
            )
        return dict(job_id=job.job_id, spool_job_ids=ids, adjustments=final_adjustments)

    @app.get("/api/jobs")
    def list_jobs():
        return jobs.list()

    @app.delete("/api/jobs/{job_id}")
    def cancel_job(job_id: str):
        try:
            if not jobs.cancel(job_id):
                raise HTTPException(409, "作业已结束或当前无法取消")
        except JobNotFound as exc:
            raise HTTPException(404, str(exc)) from exc
        except JobPrinterUnavailable as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True}

    def load_label_image(file_id):
        with lease_file(file_id) as directory:
            metadata = json.loads((directory / "metadata.json").read_text(encoding="utf-8"))
            if metadata["kind"] != "image":
                raise ValueError("标签图片必须是图片文件")
            if (directory / "source").stat().st_size > MAX_IMAGE_BYTES:
                raise ValueError("标签图片超过 4 MiB")
            return (directory / "source").read_bytes()

    def png_response(label, variables, scale, extra_warnings=()):
        image, warnings = render_label(label, variables, scale=scale, image_loader=load_label_image)
        warnings.extend(warning for warning in extra_warnings if warning not in warnings)
        with image, io.BytesIO() as output:
            image.save(output, format="PNG")
            return Response(output.getvalue(), media_type="image/png",
                            headers={"X-Label-Warnings": quote(json.dumps(warnings, ensure_ascii=False))})

    def get_template(identifier):
        try:
            return label_store.get(identifier)
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.post("/api/labels/render", summary="渲染标签预览")
    def render_label_preview(body: RenderRequest):
        if body.settings is not None:
            LabelSettings.model_validate(body.settings).validate_copies(config.max_copies)
        label = body.label if body.label is not None else get_template(body.template_id)
        warnings = []
        if body.printer:
            print_body = LabelPrintRequest(printer=body.printer, label=label, settings=body.settings)
            _, _, _, resolved, sheets, stock, _ = label_plan(label, print_body)
            sheet = sheets[landscape_for((label.width_mm, label.height_mm),
                                         resolved, stock)]
            warnings = [message for _, message in printable_warnings(
                label, sheet, resolved.reverse_orientation)]
        return png_response(label, body.variables, body.scale or 8, warnings)

    @app.get("/api/labels/templates", summary="列出标签模板")
    def list_label_templates():
        try:
            queues = printers()
        except PrinterError:
            log.warning("暂时无法匹配标签模板推荐的打印机", exc_info=True)
            queues = []
        return [template | {"recommended_printer_names": recommended_queue_names(
            template.get("recommended_printers") or [], queues)} for template in label_store.list()]

    @app.post("/api/labels/templates", summary="创建标签模板")
    def create_label_template(label: Label):
        validate_label_images(label, load_label_image)
        return {"id": label_store.create(label)}

    @app.get("/api/labels/templates/{identifier}", summary="获取标签模板")
    def get_label_template(identifier: str):
        return get_template(identifier)

    @app.put("/api/labels/templates/{identifier}", summary="更新标签模板")
    def update_label_template(identifier: str, label: Label):
        try:
            label_store.ensure_writable(identifier)
            validate_label_images(label, load_label_image)
            label_store.put(identifier, label, existing=True)
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {"ok": True}

    @app.delete("/api/labels/templates/{identifier}", summary="删除标签模板")
    def delete_label_template(identifier: str):
        try:
            label_store.delete(identifier)
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {"ok": True}

    @app.get("/api/printers/{name:path}/label-sizes", summary="获取标签纸尺寸")
    def printer_label_sizes(name: str, refresh: bool = False):
        if refresh:
            backend.refresh(name)
        ensure_printer_visible(name)
        return label_sizes(backend.ipp_capabilities(name))

    v1 = APIRouter(prefix="/api/v1", dependencies=[Depends(HTTPBearer(auto_error=False))],
                   responses={code: {"model": ErrorResponse, "description": message} for code, message in {
                       400: "请求无效", 401: "API 令牌无效或缺失", 404: "资源不存在",
                       409: "作业或批次状态冲突", 413: "请求过大", 415: "文件格式不受支持",
                       422: "请求参数无效", 500: "服务器处理失败", 502: "打印设备或批次提交失败",
                   }.items()})

    v1.add_api_route("/labels/templates", list_label_templates, methods=["GET"],
                     response_model=list[TemplateInfo], response_model_exclude_none=True,
                     summary="列出标签模板")
    v1.add_api_route("/labels/templates", create_label_template, methods=["POST"],
                     summary="创建标签模板")
    v1.add_api_route("/labels/templates/{identifier}", get_label_template, methods=["GET"],
                     response_model=Label, summary="获取标签模板")
    v1.add_api_route("/labels/templates/{identifier}", update_label_template, methods=["PUT"],
                     responses={403: {"model": ErrorResponse, "description": "内置模板不可修改"}},
                     summary="更新标签模板")
    v1.add_api_route("/labels/templates/{identifier}", delete_label_template, methods=["DELETE"],
                     responses={403: {"model": ErrorResponse, "description": "内置模板不可修改"}},
                     summary="删除标签模板")

    @v1.get("/printers", response_model=list[PrinterInfo], summary="列出打印机",
            description="列出可见打印机，并根据队列名、驱动名和介质推断类型。")
    def v1_printers():
        result = printers()
        for printer in result:
            try:
                caps = backend.ipp_capabilities(printer["name"])
            except (PrinterError, PrinterNotFound, ValueError):
                log.warning("无法读取打印机 %s 的纸张能力，按名称推断类型", printer["name"], exc_info=True)
                caps = {}
            printer["kind"] = printer_kind(printer["name"], caps, printer.get("driver", ""))
        return result

    @v1.get("/printers/{name:path}/capabilities", response_model=PrinterCapabilities, summary="获取打印机能力",
            description="返回指定可见打印机的纸张、纸盒、分辨率和默认设置。")
    def v1_capabilities(name: str):
        return capabilities(name)

    v1.add_api_route("/printers/{name:path}/label-sizes", printer_label_sizes, methods=["GET"],
                     summary="获取标签纸尺寸")

    @v1.post("/print", response_model=PrintResult, summary="上传并打印文件",
             description="以 multipart/form-data 上传文件；settings 是打印设置 JSON 字符串，可省略。",
             openapi_extra={"requestBody": {"required": True, "content": {"multipart/form-data": {
                 "schema": {"type": "object", "required": ["file", "printer"], "properties": {
                     "file": {"type": "string", "format": "binary"},
                     "printer": {"type": "string", "example": "打印机名称"},
                     "settings": {"type": "string", "example": '{"paper_id":9,"copies":1}'}}}}}}})
    async def v1_print(request: Request):
        if request.headers.get("content-type", "").split(";", 1)[0].lower() != "multipart/form-data":
            raise HTTPException(415, "请用 multipart/form-data 上传文件")

        async def limited_stream():
            total = 0
            async for chunk in request.stream():
                total += len(chunk)
                if total > config.max_upload_bytes + 128 * 1024:
                    raise UploadTooLarge("上传文件超过大小限制")
                yield chunk

        parser = MultiPartParser(request.headers, limited_stream(), max_files=1,
                                 max_fields=2, max_part_size=64 * 1024)
        try:
            form = await parser.parse()
        except UploadTooLarge as exc:
            raise HTTPException(413, exc.message) from exc
        except (MultiPartException, ValueError) as exc:
            raise HTTPException(400, "上传格式无效") from exc
        try:
            source, printer = form.get("file"), form.get("printer")
            if (not isinstance(source, UploadFile) or not isinstance(printer, str) or not printer
                    or any(key not in ("file", "printer", "settings") for key in form)
                    or any(len(form.getlist(key)) != 1 for key in form)):
                raise HTTPException(400, "请提交一个 file、printer 和可选 settings")
            ensure_printer_visible(printer)
            settings_data = form.get("settings")
            try:
                data = json.loads(settings_data) if isinstance(settings_data, str) else {}
                if not isinstance(data, dict):
                    raise ValueError("打印设置必须为 JSON 对象")
                if "paper_id" not in data:
                    data["paper_id"] = backend.capabilities(printer)["defaults"]["paper_id"]
                settings = Settings.model_validate(data)
            except (ValueError, TypeError) as exc:
                raise HTTPException(400, "打印设置 JSON 无效") from exc
            settings.validate_copies(config.max_copies)
            metadata = await run_in_threadpool(_save_upload, source, files, config.max_upload_bytes)
            result = await run_in_threadpool(print_file, PrintRequest(
                file_id=metadata["file_id"], printer=printer, settings=settings))
            job = next(item for item in jobs.list() if item["job_id"] == result["job_id"])
            return {"job_id": job["job_id"], "status": job["status"]}
        finally:
            await form.close()

    def request_label(body):
        return body.label if body.label is not None else get_template(body.template_id)

    def request_records(body):
        return body.records if body.records is not None else [body.variables or {}]

    def label_plan(label, body):
        body.validate_copies(config.max_copies)
        ensure_printer_visible(body.printer)
        caps = backend.capabilities(body.printer)
        data = body.settings.model_dump(exclude_unset=True) if body.settings else {}
        label_caps = backend.ipp_capabilities(body.printer)
        preferred = data.get("paper_id", caps["defaults"]["paper_id"])
        paper_id, custom = label_stock(label.width_mm, label.height_mm, label_caps, preferred)
        data.update(paper_id=paper_id, custom_size_mm=custom,
                    fit="actual", margin_mm=0, align="top-left", orientation="auto", page_ranges="")
        if body.copies is not None:
            data["copies"] = body.copies
        selected_dpi = data.get("dpi") or caps["defaults"]["dpi"]
        if selected_dpi:
            data["dpi_y"] = next((y for x, y in caps["resolutions"] if x == selected_dpi), selected_dpi)
        settings = DeviceSettings.model_validate(data)
        document = LabelDocument(label, {}, load_label_image)
        prepared = prepare_document(SimpleNamespace(printer=body.printer, settings=settings),
                                    document, copies=settings.copies)
        _, pages, resolved, sheets, stock, adjustments = prepared
        return caps, settings, pages, resolved, sheets, stock, adjustments

    @v1.post("/labels/render", response_class=Response, summary="渲染标签",
             description="使用模板或内联标签渲染 PNG；批量数据可通过 index 选择记录。",
             responses={200: {"content": {"image/png": {}}, "description": "标签 PNG 图片",
                              "headers": {"X-Label-Warnings": {"description": "URL 编码的 JSON 警告数组",
                                                                  "schema": {"type": "string"}}}}})
    def v1_label_render(body: LabelRenderRequest, index: int = 0):
        body.validate_copies(config.max_copies)
        records = request_records(body)
        if not 0 <= index < len(records):
            raise HTTPException(400, "记录序号超出范围")
        label = request_label(body)
        warnings = []
        if body.printer:
            _, _, _, resolved, sheets, stock, _ = label_plan(label, body)
            sheet = sheets[landscape_for((label.width_mm, label.height_mm), resolved, stock)]
            warnings = [message for _, message in printable_warnings(label, sheet, resolved.reverse_orientation)]
        return png_response(label, records[index], body.scale or 8, warnings)

    @app.post("/api/labels/print", response_model=LabelPrintResult, summary="网页打印单张或批量标签",
              description="使用网页登录会话打印标签，参数与对外接口相同。")
    @v1.post("/labels/print", response_model=LabelPrintResult, summary="打印单张或批量标签",
             description="每条记录生成一个作业，copies 对每张标签生效。纸张尺寸自动匹配。")
    def v1_label_print(body: LabelPrintRequest,
                       idempotency_key: str | None = Header(default=None, alias="Idempotency-Key",
                                                            description="安全重试用的唯一键")):
        body.validate_copies(config.max_copies)
        key = idempotency_key
        fingerprint = hashlib.sha256(json.dumps(body.model_dump(mode="json"), sort_keys=True,
                                                ensure_ascii=False).encode()).hexdigest()

        def replay(batch):
            identifiers = [*batch["job_ids"], batch.get("attempted_job_id")]
            availability = jobs.availability(identifiers)
            if batch["status"] == "done":
                return {**batch["result"], "job_availability": availability}
            return JSONResponse(status_code=409, content={
                "detail": "该批次已提交或中断，请核对已提交及不确定的作业，不能自动重试",
                "batch_id": batch["batch_id"], "job_ids": batch["job_ids"],
                "items": batch["items"],
                "attempted_index": batch.get("attempted_index"),
                "attempted_job_id": batch.get("attempted_job_id"),
                "job_availability": availability,
            })

        if existing := batch_store.find(key, fingerprint):
            return replay(existing)
        if not body.printer:
            raise HTTPException(400, "请指定打印机")
        label = request_label(body)
        caps, settings, pages, resolved, sheets, stock, adjustments = label_plan(label, body)
        records = request_records(body)
        warnings, job_ids, all_adjustments = [], [], []
        landscape = landscape_for((label.width_mm, label.height_mm), resolved, stock)
        sheet, dpi_x, dpi_y, device_warnings = backend.label_device_plan(body.printer, resolved, landscape)
        warnings.extend(device_warnings)
        for kind, warning in printable_warnings(label, sheet, resolved.reverse_orientation):
            if kind in ("barcode", "qrcode"):
                raise ValueError(f"{warning}；请移动或缩小条码")
            warnings.append(warning)
        if len(records) * round(label.width_mm * dpi_x / 25.4) * round(label.height_mm * dpi_y / 25.4) > 128_000_000:
            raise ValueError("批量标签渲染像素总数超过限制，请分批打印")
        image_budget = {"bytes": 0, "pixels": 0}
        for record in records:
            image, item_warnings = render_label(label, record, dpi=(dpi_x, dpi_y),
                                                image_loader=load_label_image, batch_budget=image_budget)
            image.close()
            for warning in item_warnings:
                if warning not in warnings:
                    warnings.append(warning)
        batch_jobs = [Job(_id("j"), label.name, body.printer, len(pages)) for _ in records]
        batch, created = batch_store.begin(key, fingerprint, [job.job_id for job in batch_jobs])
        if not created:
            return replay(batch)
        try:
            jobs.reserve_batch(batch_jobs)
        except ValueError:
            batch_store.abandon(batch)
            raise
        runtime_budget = {"bytes": 0, "pixels": 0, "output_pixels": 0}
        for index, (record, job) in enumerate(zip(records, batch_jobs)):
            try:
                batch["attempted_index"] = index
                batch["attempted_job_id"] = job.job_id
                batch["items"][index]["state"] = "submitting"
                batch_store.save(batch)
                document = LabelDocument(label, record, load_label_image, runtime_budget, warnings)
                jobs.submit(job, document, pages, resolved)
                job_ids.append(job.job_id)
                batch["job_ids"] = list(job_ids)
                batch["items"][index]["state"] = "submitted"
                batch_store.save(batch)
            except Exception as exc:
                log.exception("标签批次 %s 第 %s 条提交失败", batch["batch_id"], index)
                jobs.fail(job, str(exc) if isinstance(exc, (PrinterError, ValueError)) else "提交打印失败")
                for unsubmitted in batch_jobs[index + 1:]:
                    jobs.fail(unsubmitted, "批次前序作业失败，未提交")
                batch["status"] = "failed"
                if batch["items"][index]["state"] != "submitted":
                    batch["items"][index]["state"] = "uncertain"
                try:
                    batch_store.save(batch)
                except OSError:
                    log.exception("无法保存标签批次失败状态")
                    batch_store.release(batch)
                return JSONResponse(status_code=502, content={
                    "detail": "批量打印中断，请核对已提交和当前作业，勿直接重试整批",
                    "batch_id": batch["batch_id"], "job_ids": job_ids,
                    "failed_index": index, "attempted_job_id": job.job_id, "items": batch["items"],
                    "job_availability": jobs.availability([*job_ids, job.job_id]),
                })
            for adjustment in (resolved._resolved_adjustments
                               if resolved._resolved_adjustments is not None else adjustments):
                if adjustment not in all_adjustments:
                    all_adjustments.append(adjustment)
        result = {"batch_id": batch["batch_id"], "job_ids": job_ids, "records": len(records),
                  "sheets": len(records) * settings.copies, "warnings": warnings,
                  "adjustments": all_adjustments, "job_availability": jobs.availability(job_ids)}
        batch["status"], batch["result"] = "done", result
        try:
            batch_store.save(batch)
        except OSError:
            log.exception("无法保存标签批次完成状态 %s", batch["batch_id"])
            batch_store.release(batch)
            return JSONResponse(status_code=502, content={
                "detail": "打印已提交但批次状态保存失败，请核对作业，勿直接重试",
                "batch_id": batch["batch_id"], "job_ids": job_ids,
            })
        return result

    @v1.get("/jobs/{job_id}", response_model=JobInfo, summary="查询打印作业",
            description="按作业 ID 查询当前状态。")
    def v1_job(job_id: str):
        job = next((item for item in jobs.list() if item["job_id"] == job_id), None)
        if not job:
            raise HTTPException(404, "打印作业不存在")
        ensure_printer_visible(job["printer"], allow_missing=True)
        return job

    @v1.delete("/jobs/{job_id}", response_model=CancelResult, summary="取消打印作业",
               description="取消仍在队列中的打印作业。")
    def v1_cancel_job(job_id: str):
        v1_job(job_id)
        return cancel_job(job_id)

    app.include_router(v1)
    app.include_router(driver_ui_router(driver_ui, COOKIE, session, bool(config.password)))
    app.mount("/", NoCacheStaticFiles(directory=ROOT / "web", html=True, check_dir=False), name="web")

    def openapi():
        if app.openapi_schema is None:
            schema = get_openapi(title=app.title, version=app.version, routes=app.routes)
            models = schema.get("components", {}).get("schemas", {})
            for name in ("Settings", "LabelSettings", "LabelPrintRequest", "LabelRenderRequest"):
                copies = models.get(name, {}).get("properties", {}).get("copies", {})
                for choice in copies.get("anyOf", [copies]):
                    if choice.get("type") == "integer":
                        choice["maximum"] = config.max_copies
            for path, operations in schema["paths"].items():
                if path.startswith("/api/v1/"):
                    for operation in operations.values():
                        operation["security"] = [{}, {"HTTPBearer": []}]
                        operation["description"] = (
                            operation.get("description", "") +
                            "\n\n未配置 WINPRINT_API_TOKEN 时可匿名访问；配置后必须提供 Bearer 令牌。"
                        )
            app.openapi_schema = schema
        return app.openapi_schema

    app.openapi = openapi
    return app


app = create_app()


def listener_app(web, ipp, ipp_port):
    async def dispatch(scope, receive, send):
        server = scope.get("server")
        target = ipp if scope["type"] in ("http", "websocket") and server and server[1] == ipp_port else web
        await target(scope, receive, send)
    return dispatch


if __name__ == "__main__":
    config = Config.from_env()
    if sys.stdout is None or sys.stderr is None:
        config.upload_dir.mkdir(parents=True, exist_ok=True)
        log_output = (config.upload_dir / "winprint.log").open("a", encoding="utf-8-sig", errors="backslashreplace", buffering=1)
        sys.stdout = sys.stderr = log_output
    if not config.ipp_enabled:
        uvicorn.run(app, host=config.host, port=config.port)
    else:
        from contextlib import ExitStack

        app.state.advertise_ipp = True
        dispatch = listener_app(app, app.state.ipp, config.ipp_port)
        main = uvicorn.Config(dispatch, host=config.host, port=config.port, proxy_headers=False,
                              interface="asgi3", lifespan="on")
        ipp = uvicorn.Config(dispatch, host=config.ipp_address or "0.0.0.0", port=config.ipp_port)
        with ExitStack() as owned:
            sockets = [owned.enter_context(listener.bind_socket()) for listener in (main, ipp)]
            uvicorn.Server(main).run(sockets=sockets)
