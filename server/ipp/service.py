import asyncio
import logging
import secrets
import shutil
import struct
import tempfile
import time
import zlib
from contextlib import contextmanager
from datetime import datetime, timezone
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from typing import BinaryIO
from urllib.parse import urlsplit

from fastapi import FastAPI, Request, Response
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from . import codec as c
from ..backends.cache import TTL
from .printer import DOCUMENT_TIMEOUT, FORMATS, OPERATIONS, TEMPLATE, Printer, Unsupported, get, selected_printers
from .raster import decode_raster
from .upstream import NativePrinter, SUFFIX, UpstreamError
from ..backends.base import PrinterError
from ..config import TTL_SECONDS
from ..documents import Document, DocumentError, page_ranges
from ..jobs import Job, JobNotFound, JobPrinterUnavailable

log = logging.getLogger(__name__)
CHARSET = "attributes-charset"
LANGUAGE = "attributes-natural-language"
OK, IGNORED = 0, 1
BAD, NOT_POSSIBLE, NOT_FOUND, TOO_LARGE = 0x0400, 0x0404, 0x0406, 0x0408
BAD_FORMAT, BAD_VALUE, BAD_CHARSET = 0x040A, 0x040B, 0x040D
BAD_COMPRESSION, COMPRESSION_ERROR, BAD_DOCUMENT = 0x040F, 0x0410, 0x0411
INTERNAL, BAD_OPERATION, BAD_VERSION, DEVICE, BUSY, CANCELLED, MULTIPLE = (
    0x0500, 0x0501, 0x0503, 0x0504, 0x0507, 0x0508, 0x0509,
)
PRINT, VALIDATE, CREATE, SEND, CANCEL, GET_JOB, GET_JOBS, GET_PRINTER, CANCEL_MINE, CLOSE, IDENTIFY = OPERATIONS
JOB_TARGETS = {SEND, CANCEL, GET_JOB, CLOSE}
STATES = {"spooling": (3, "none"), "printing": (5, "job-printing"),
          "done": (9, "job-completed-successfully"), "cancelled": (7, "job-canceled-by-user"),
          "error": (8, "aborted-by-system"), "unknown": (6, "printer-stopped")}


class IppError(ValueError):
    def __init__(self, code, message, groups=()):
        super().__init__(message)
        self.code = code
        self.groups = groups


def _filter(attributes, operation, group_name):
    requested = operation.get("requested-attributes", [])
    if any(value.tag != c.KEYWORD for value in requested):
        raise Unsupported("requested-attributes")
    names = {v.data for v in requested}
    if names and not names.intersection({"all", group_name, "job-template"}):
        return {k: v for k, v in attributes.items() if k in names}
    return attributes


def _format(operation):
    mime = get(operation, "document-format", c.MIME, "application/octet-stream")
    if mime not in (*FORMATS, "application/octet-stream"):
        raise IppError(BAD_FORMAT, "Document format not supported",
                       [(c.UNSUPPORTED, {"document-format": c.values(c.MIME, mime)})])
    return mime


def _compression(operation):
    compression = get(operation, "compression", c.KEYWORD, "none")
    if compression not in ("none", "gzip", "deflate"):
        raise IppError(BAD_COMPRESSION, "Compression not supported")
    return compression


@contextmanager
def _decompress(stream, compression, limit):
    if compression == "none":
        yield stream
        return
    if compression == "gzip":
        window = 31
    else:
        offset = stream.tell()
        prefix = stream.read(2)
        stream.seek(offset)
        # Accept both RFC 1951 and clients that add an RFC 1950 wrapper.
        wrapped = len(prefix) == 2 and prefix[0] & 15 == 8 and int.from_bytes(prefix, "big") % 31 == 0
        window = 15 if wrapped else -15
    decoder = zlib.decompressobj(window)
    total = 0
    with tempfile.TemporaryFile() as output:
        try:
            while chunk := stream.read(1024 * 1024):
                while chunk:
                    unpacked = decoder.decompress(chunk, min(1024 * 1024, limit - total + 1))
                    total += len(unpacked)
                    if total > limit:
                        raise IppError(TOO_LARGE, "Uncompressed document exceeds upload limit")
                    output.write(unpacked)
                    chunk = decoder.unconsumed_tail
            if not decoder.eof or decoder.unused_data:
                raise IppError(COMPRESSION_ERROR, "Compressed document is incomplete or has trailing data")
        except zlib.error as exc:
            raise IppError(COMPRESSION_ERROR, "Compressed document is invalid") from exc
        output.seek(0)
        yield output


def _detect(stream):
    offset = stream.tell()
    signature = stream.read(8)
    stream.seek(offset)
    for magic, mime in zip((b"%PDF-", b"\xff\xd8\xff", b"UNIRAST\0", b"RaS2"), FORMATS):
        if signature.startswith(magic):
            return mime
    raise IppError(BAD_FORMAT, "Cannot detect document format")


def _raster_page_hint(stream, mime):
    position = stream.tell()
    if mime == "image/jpeg":
        return 1
    if mime == "image/urf":
        stream.seek(position + 8)
    elif mime == "image/pwg-raster":
        stream.seek(position + 456)
    else:
        return 0
    data = stream.read(4)
    stream.seek(position)
    if len(data) == 4:
        count = struct.unpack(">I", data)[0]
        return count if count <= 100000 else 0
    return 0


def _limited_utf8(text, limit):
    return text.encode("utf-8")[:limit].decode("utf-8", errors="ignore")


@dataclass
class IppJob:
    id: int
    job: Job
    user: str
    name: str
    settings: object
    mime: str
    created: int
    queue_name: str
    template: dict
    operation: dict
    printer: Printer
    sending: bool = False
    staged: tuple[BinaryIO, str, str] | None = None
    staged_bytes: int = 0
    document_lock: Lock = field(default_factory=Lock)
    document_received: int | None = None
    processing: int | None = None
    completed: int | None = None

    def discard_document(self):
        if self.staged is not None:
            self.staged[0].close()
            self.staged = None
        self.staged_bytes = 0

    def attributes(self, uri, uptime):
        state, reason = STATES[self.job.status]
        if self.job.awaiting_document:
            state, reason = 4, "job-incoming" if self.staged else "job-data-insufficient"
        if state in (7, 8, 9) and self.completed is None:
            self.completed = uptime
        attrs = {
            "job-printer-up-time": c.values(c.INTEGER, uptime),
            "time-at-processing": c.values(c.INTEGER, self.processing) if self.processing is not None else c.values(0x13, b""),
            "time-at-completed": c.values(c.INTEGER, self.completed) if self.completed is not None else c.values(0x13, b""),
            "job-id": c.values(c.INTEGER, self.id),
            "job-uri": c.values(c.URI, f"{uri}/jobs/{self.id}"),
            "job-printer-uri": c.values(c.URI, uri),
            "job-name": c.values(c.NAME, self.name),
            "job-originating-user-name": c.values(c.NAME, self.user),
            "job-state": c.values(c.ENUM, state),
            "job-state-reasons": c.values(c.KEYWORD, reason),
            "job-impressions": c.values(c.INTEGER, self.job.pages),
            "job-impressions-completed": c.values(c.INTEGER, self.job.pages if state == 9 else 0),
            "time-at-creation": c.values(c.INTEGER, self.created),
        }
        if self.job.error:
            attrs["job-state-message"] = c.values(c.TEXT, _limited_utf8(self.job.error, 255))
        return attrs


class IppService:
    def __init__(self, config, backend, jobs):
        self.config = config
        self.backend = backend
        self.jobs = jobs
        self.records = {}
        self.printer_cache = {}
        self.lock = Lock()
        self.counter = 0
        self.started = time.monotonic()
        self.started_at = datetime.now(timezone.utc)

    def uptime(self):
        return int(time.monotonic() - self.started) + 1

    def printers(self):
        backend = self.backend
        if self.config.ipp_relay_mode == "windows":
            backend = getattr(backend, "local", backend)
        return selected_printers(backend, self.config.ipp_printers, self.config.preferred_printer)

    def printer(self, slug, info=None):
        if info is None:
            info = self.printers().get(slug)
        if info is None:
            raise IppError(NOT_FOUND, "Printer not found")
        upstream = getattr(self.backend, "upstreams", {}).get(info["name"])
        if self.config.ipp_relay_mode == "windows":
            upstream = None
        revision = self.backend.revision(info["name"])
        now = time.monotonic()
        with self.lock:
            cached = self.printer_cache.get(slug)
            prefer_native = upstream is not None and upstream.error is None
            if (cached and now - cached[0] < TTL and cached[2] == revision
                    and isinstance(cached[1], NativePrinter) == prefer_native):
                cached[1].info = info
                return cached[1]
        result = None
        upstream_error = None
        if upstream is not None:
            try:
                result = NativePrinter(self.backend, info, upstream)
            except PrinterError as exc:
                upstream_error = exc
        if result is None:
            try:
                caps = self.backend.ipp_capabilities(info["name"])
            except (LookupError, PrinterError):
                if upstream_error is not None:
                    raise upstream_error
                raise
            if not caps["papers"]:
                raise IppError(DEVICE, "Printer has no supported media")
            result = Printer(self.backend, info, caps)
        with self.lock:
            self.printer_cache[slug] = (now, result, revision)
        return result

    def refresh(self, name):
        from .printer import slug
        with self.lock:
            self.printer_cache.pop(slug(name), None)

    def expire(self):
        with self.lock:
            self._prune()

    def _prune(self):
        now = time.monotonic() - self.started
        for key, record in list(self.records.items()):
            if record.sending:
                continue
            age = now - record.created
            if record.job.awaiting_document and now - (record.document_received or record.created) >= DOCUMENT_TIMEOUT:
                log.warning("IPP job %s (%s) timed out waiting for Send-Document", record.id, record.job.job_id)
                self.jobs.fail(record.job, "IPP 等待文档超时")
            if not record.job.awaiting_document:
                record.discard_document()
            if age >= TTL_SECONDS:
                del self.records[key]

    def _register(self, printer, operation, settings, mime, template):
        user = _limited_utf8(get(operation, "requesting-user-name", (c.NAME, 0x36), "anonymous"), 127)
        name = _limited_utf8(get(operation, "job-name", (c.NAME, 0x36), "Untitled"), 127)
        name = "".join(character for character in name if character.isprintable()).strip() or "Untitled"
        with self.lock:
            self._prune()
            if len(self.records) >= 100:
                removable = next((r.id for r in self.records.values()
                                  if not r.sending and r.job.status in ("done", "error", "cancelled")), None)
                if removable is None:
                    raise IppError(BUSY, "Too many active IPP jobs")
                self.records.pop(removable).discard_document()
            self.counter = self.counter % 2147483647 + 1
            queue = printer.name + SUFFIX if isinstance(printer, NativePrinter) else printer.name
            job = Job("j_" + secrets.token_hex(16), "[airprint/ipp] " + name, queue, 0,
                      awaiting_document=True)
            forwarding = {key: operation[key] for key in
                          ("job-name", "requesting-user-name", "ipp-attribute-fidelity")
                          if key in operation}
            record = IppJob(self.counter, job, user, name, settings, mime,
                            self.uptime(), printer.name, template, forwarding, printer)
            self.jobs.reserve(job)
            self.records[record.id] = record
        return record

    def _lookup(self, path, operation):
        job_uri = get(operation, "job-uri", c.URI)
        if job_uri is not None:
            prefix, separator, number = urlsplit(job_uri).path.rpartition("/jobs/")
            if not separator or prefix != path or not number.isascii() or not number.isdecimal() or len(number) > 10:
                raise IppError(NOT_FOUND, "Job not found")
            job_id = int(number)
        else:
            job_id = get(operation, "job-id", c.INTEGER)
        with self.lock:
            self._prune()
            record = self.records.get(job_id)
        if record is None or record.printer.path != path:
            raise IppError(NOT_FOUND, "Job not found")
        return record

    def _receive(self, record, operation, stream, code):
        with record.document_lock:
            with self.lock:
                if record.job.status == "cancelled":
                    raise IppError(CANCELLED, "Job was cancelled")
                if not record.job.awaiting_document:
                    if code == CLOSE:
                        return
                    raise IppError(NOT_POSSIBLE, "Job already has a document or is closed")
                record.sending = True
            accepted = code == PRINT
            try:
                last = get(operation, "last-document", c.BOOLEAN) if code == SEND else True
                if last is None:
                    raise IppError(BAD, "Missing last-document")
                mime = _format(operation) if "document-format" in operation else record.mime
                compression = _compression(operation)
                if mime != "application/octet-stream" and mime not in record.printer.formats:
                    raise IppError(BAD_FORMAT, "Queue cannot accept this document format")
                position = stream.tell()
                size = stream.seek(0, 2) - position
                stream.seek(position)
                if size > self.config.max_upload_bytes:
                    raise IppError(TOO_LARGE, "Document exceeds upload limit")
                has_data = size > 0
                if has_data and record.staged:
                    raise IppError(MULTIPLE, "Only one document is supported; close with an empty Send-Document")
                if not last:
                    if not has_data:
                        raise IppError(BAD, "Send-Document requires data unless last-document is true")
                    self._stage(record, stream, mime, compression, size)
                    return
                accepted = True
                if record.staged:
                    stream, mime, compression = record.staged
                elif not has_data:
                    if code == PRINT:
                        raise IppError(BAD_DOCUMENT, "Print-Job requires document data")
                    self.jobs.submit(record.job, None, (), None, submitter=list)
                    return
                record.processing = self.uptime()
                with _decompress(stream, compression, self.config.max_upload_bytes) as document:
                    self._send(record.printer, record, mime, document)
            except Exception as exc:
                if not accepted and (isinstance(exc, Unsupported) or
                                     isinstance(exc, IppError) and exc.code in
                                     (BAD, BAD_FORMAT, BAD_COMPRESSION, TOO_LARGE, MULTIPLE, CANCELLED, BUSY)):
                    raise
                log.exception("IPP submission failed: operation=0x%04x job=%s web-job=%s printer=%s",
                              code, record.id, record.job.job_id, record.queue_name)
                if not isinstance(exc, IppError) or exc.code not in (MULTIPLE, CANCELLED):
                    cause = exc.__cause__ if isinstance(exc, IppError) else None
                    detail = str(cause or exc) or type(exc).__name__
                    if isinstance(exc, UpstreamError):
                        for tag, attrs in exc.groups:
                            message = attrs.get("status-message")
                            if tag == c.OPERATION and message and message[0].tag == c.TEXT:
                                detail += f": {message[0].data}"
                                break
                    self.jobs.fail(record.job, detail)
                raise
            finally:
                with self.lock:
                    record.sending = False
                    if not record.job.awaiting_document:
                        record.discard_document()

    def _stage(self, record, stream, mime, compression, size):
        with self.lock:
            staged = sum(other.staged_bytes for other in self.records.values())
            if size + staged > 4 * self.config.max_upload_bytes:
                raise IppError(BUSY, "Staged IPP document storage is full")
            record.staged_bytes = size
        try:
            folder = self.config.upload_dir / "ipp-staging"
            folder.mkdir(parents=True, exist_ok=True)
            staged_file = tempfile.TemporaryFile(dir=folder)
            try:
                shutil.copyfileobj(stream, staged_file, length=1024 * 1024)
                staged_file.seek(0)
                # The Web and IPP cancellation paths both take this lock.
                with self.jobs.lock:
                    if record.job.status == "cancelled":
                        raise IppError(CANCELLED, "Job was cancelled")
                    record.staged = (staged_file, mime, compression)
                    record.document_received = self.uptime()
            except BaseException:
                staged_file.close()
                raise
        finally:
            if record.staged is None:
                with self.lock:
                    record.staged_bytes = 0

    def _send(self, printer, record, mime, stream):
        if mime == "application/octet-stream":
            mime = _detect(stream)
        try:
            if isinstance(printer, NativePrinter) and mime in printer.upstream.formats:
                count = _raster_page_hint(stream, mime)
                self.jobs.submit(record.job, None, range(count), None, submitter=lambda:
                                 printer.upstream.submit(stream, mime, record.operation |
                                                         {"compression": c.values(c.KEYWORD, "none")}, record.template))
                return
            if mime not in printer.formats:
                raise IppError(BAD_FORMAT, "Queue cannot accept this document format")
            with tempfile.TemporaryDirectory(prefix="winprint-ipp-") as folder:
                root = Path(folder)
                if mime in ("image/pwg-raster", "image/urf"):
                    document = decode_raster(stream, mime, root)
                else:
                    path = root / "source"
                    with path.open("wb") as output:
                        shutil.copyfileobj(stream, output, length=1024 * 1024)
                    document = Document.inspect(path, "PDF" if mime == "application/pdf" else "JPEG")
                settings = record.settings or printer.settings(record.template)
                pages = page_ranges(settings.page_ranges, len(document.sizes))
                if getattr(document, "full_sheet", False):
                    # Raster orientation is already reflected in each page's pixel grid.
                    updates = {"orientation": "auto", "reverse_orientation": False}
                    collection = get(record.template, "media-col", c.COLLECTION, {})
                    if "media" not in record.template and not {"media-size", "media-size-name"} & collection.keys():
                        updates |= printer.raster_media(document.sizes[0])
                    settings = settings.model_copy(update=updates)
                if isinstance(printer, NativePrinter):
                    self.jobs.submit(record.job, document, pages, settings, submitter=lambda:
                                     printer.upstream.render_submit(document, pages, settings, record.name,
                                                                    record.template))
                else:
                    self.jobs.submit(record.job, document, pages, settings)
        except DocumentError as exc:
            raise IppError(BAD_DOCUMENT, "Document could not be decoded") from exc
        except (UpstreamError, Unsupported):
            raise
        except (PrinterError, ValueError, OSError) as exc:
            code = CANCELLED if record.job.status == "cancelled" else DEVICE
            raise IppError(code, "Print submission failed") from exc

    def execute(self, message, stream, slug, host):
        if message.version not in ((1, 0), (1, 1), (2, 0)):
            raise IppError(BAD_VERSION, "IPP version not supported")
        if not message.request_id or not message.groups or message.groups[0][0] != c.OPERATION:
            raise IppError(BAD, "Missing IPP operation attributes")
        operation = message.groups[0][1]
        if list(operation)[:2] != [CHARSET, LANGUAGE] or get(operation, LANGUAGE, c.LANGUAGE) is None:
            raise IppError(BAD, "Missing charset or natural language")
        if get(operation, CHARSET, c.CHARSET) not in ("utf-8", "us-ascii"):
            raise IppError(BAD_CHARSET, "IPP character set not supported")
        code = message.code
        if code not in OPERATIONS:
            raise IppError(BAD_OPERATION, "Operation not supported")
        path = f"/ipp/print/{slug}"
        printer = self.printer(slug) if code not in JOB_TARGETS else None
        uri = f"ipp://{host}:{self.config.ipp_port}{path}"
        admin = f"http://{host}:{self.config.port}/"
        target = get(operation, "printer-uri", c.URI)
        if target is None and (code not in JOB_TARGETS or "job-uri" not in operation):
            raise IppError(BAD, "Missing printer-uri or job-uri")
        if target is not None and urlsplit(target).path != path:
            raise IppError(NOT_FOUND, "Requested printer does not match the HTTP resource")
        if code not in (PRINT, SEND) and stream.read(1):
            raise IppError(BAD, "Unexpected document data")

        if code == GET_PRINTER:
            _format(operation)
            attrs = printer.attributes(uri, admin)
            reasons = [value for value in attrs.get("printer-state-reasons", [])
                       if value.tag == c.KEYWORD and not value.data.endswith("-report")]
            attrs["printer-state-reasons"] = reasons or c.values(c.KEYWORD, "none")
            attrs["printer-up-time"] = c.values(c.INTEGER, int(time.monotonic() - self.started) + 1)
            now = datetime.now(timezone.utc)
            for name, value in (("printer-current-time", now), ("printer-config-change-date-time", self.started_at),
                                ("printer-state-change-date-time", self.started_at)):
                date = struct.pack(">HBBBBBBcBB", value.year, value.month, value.day,
                                   value.hour, value.minute, value.second, value.microsecond // 100000,
                                   b"+", 0, 0)
                attrs[name] = c.values(0x31, date)
            return OK, [(c.PRINTER, _filter(attrs, operation, "printer-description"))]
        if code == IDENTIFY:
            return OK, []
        if code == GET_JOBS:
            return OK, self._list(printer, operation, uri)
        if code == CANCEL_MINE:
            user = get(operation, "requesting-user-name", (c.NAME, 0x36), "anonymous")
            with self.lock:
                candidates = [r.job.job_id for r in self.records.values()
                              if r.queue_name == printer.name and r.user == user
                              and r.job.status in ("spooling", "printing")]
            for job_id in candidates:
                try:
                    self.jobs.cancel(job_id)
                except (JobNotFound, JobPrinterUnavailable):
                    pass
            self.expire()
            return OK, []
        if code in JOB_TARGETS:
            record = self._lookup(path, operation)
            if code == CANCEL:
                try:
                    if not self.jobs.cancel(record.job.job_id):
                        raise IppError(NOT_POSSIBLE, "Job cannot be cancelled")
                except JobPrinterUnavailable as exc:
                    raise IppError(NOT_POSSIBLE, str(exc)) from exc
                except JobNotFound as exc:
                    raise IppError(NOT_FOUND, str(exc)) from exc
                self.expire()
                return OK, []
            if code == GET_JOB:
                self.jobs.list()
                return OK, [(c.JOB, _filter(record.attributes(uri, self.uptime()), operation, "job-description"))]
            self._receive(record, operation, stream, code)
            if code == CLOSE:
                return OK, []
            return OK, [(c.JOB, record.attributes(uri, self.uptime()))]

        _compression(operation)
        mime = _format(operation)
        template = {}
        if len(message.groups) > 1:
            if len(message.groups) != 2 or message.groups[1][0] != c.JOB:
                raise IppError(BAD, "Invalid job attributes group")
            template = message.groups[1][1]
        if "copies" in template:
            copies = get(template, "copies", c.INTEGER)
            if not 1 <= copies <= printer.max_copies:
                raise IppError(BAD_VALUE, "Copies exceed the printer limit",
                               [(c.UNSUPPORTED, {"copies": template["copies"]})])
        strict = get(operation, "ipp-attribute-fidelity", c.BOOLEAN, False)
        native = isinstance(printer, NativePrinter)
        unsupported = {} if native else {key: c.values(0x10, b"") for key in template if key not in TEMPLATE}
        template = {key: value for key, value in template.items() if key not in unsupported}
        if mime != "application/octet-stream" and mime not in printer.formats:
            raise IppError(BAD_FORMAT, "Queue cannot accept this document format")
        settings = None
        if not native or (mime in ("application/pdf", "application/octet-stream") and "application/pdf" not in printer.upstream.formats):
            while True:
                try:
                    settings = printer.settings(template)
                    break
                except Unsupported as exc:
                    key = exc.attr
                    if key in template:
                        unsupported[key] = template.pop(key)
                    elif "media-col" in template:
                        unsupported["media-col"] = template.pop("media-col")
                    else:
                        raise
        groups = [(c.UNSUPPORTED, unsupported)] if unsupported else []
        if unsupported and strict:
            raise IppError(BAD_VALUE, "Job template attributes not supported", groups)
        state = IGNORED if unsupported else OK
        if code == VALIDATE:
            if native:
                forwarded = {key: operation[key] for key in ("requesting-user-name", "ipp-attribute-fidelity")
                             if key in operation}
                if mime == "application/pdf" and mime not in printer.upstream.formats:
                    mime = "image/pwg-raster"
                    template = {k: v for k, v in template.items()
                                if k not in ("page-ranges", "orientation-requested", "print-scaling")}
                if mime != "application/octet-stream":
                    forwarded["document-format"] = c.values(c.MIME, mime)
                reply = printer.upstream.request(VALIDATE, forwarded, template)
                return reply.code, [(g, a) for g, a in reply.groups if g == c.UNSUPPORTED]
            return state, groups
        record = self._register(printer, operation, settings, mime, template)
        if code == PRINT:
            self._receive(record, operation, stream, code)
        return state, groups + [(c.JOB, record.attributes(uri, self.uptime()))]

    def _list(self, printer, operation, uri):
        self.jobs.list()
        which = get(operation, "which-jobs", c.KEYWORD, "not-completed")
        if which not in ("all", "completed", "not-completed"):
            raise Unsupported("which-jobs")
        mine = get(operation, "my-jobs", c.BOOLEAN, False)
        user = get(operation, "requesting-user-name", (c.NAME, 0x36), "anonymous")
        limit = get(operation, "limit", c.INTEGER, 100)
        if limit < 1:
            raise Unsupported("limit")
        ids = operation.get("job-ids", [])
        if any(value.tag != c.INTEGER or value.data < 1 for value in ids):
            raise Unsupported("job-ids")
        selection = {value.data for value in ids}
        with self.lock:
            self._prune()
            records = [
                record for record in self.records.values() if record.queue_name == printer.name
                and (not selection or record.id in selection) and (not mine or record.user == user)
                and (which == "all" or
                     (which == "completed") == (record.job.status in ("cancelled", "done", "error")))
            ][:limit]
        operation = {"requested-attributes": c.values(c.KEYWORD, "job-id", "job-uri")} | operation
        return [(c.JOB, _filter(record.attributes(uri, self.uptime()), operation, "job-description")) for record in records]


def _process(service, stream, slug, host):
    try:
        message = c.decode(stream)
    except c.DecodeError:
        stream.seek(0)
        header = stream.read(8)
        request_id = int.from_bytes(header[4:8], "big") if len(header) == 8 else 0
        return _response(c.Message((1, 1), 0, request_id, []), BAD, "Malformed IPP request")
    try:
        code, groups = service.execute(message, stream, slug, host)
        return _response(message, code, groups=groups)
    except IppError as exc:
        if message.code in (PRINT, VALIDATE, CREATE, SEND, CLOSE):
            log.warning("IPP operation=0x%04x request=%s printer=%s status=0x%04x: %s",
                        message.code, message.request_id, slug, exc.code, exc)
        return _response(message, exc.code, str(exc), exc.groups)
    except Unsupported as exc:
        return _response(message, BAD_VALUE, str(exc), [(c.UNSUPPORTED, {exc.attr: c.values(0x10, b"")})])
    except UpstreamError as exc:
        if message.code not in (PRINT, SEND, CLOSE):
            log.exception("IPP upstream operation failed: operation=0x%04x request=%s", message.code, message.request_id)
        return _response(message, exc.code, str(exc),
                         [(tag, group) for tag, group in exc.groups if tag == c.UNSUPPORTED])
    except (PrinterError, LookupError):
        log.exception("IPP printer operation failed")
        return _response(message, DEVICE, "Printer unavailable")
    except (ValueError, TypeError):
        log.exception("Bad IPP request")
        return _response(message, BAD, "Invalid IPP attributes")
    except Exception:
        log.exception("IPP request failed")
        return _response(message, INTERNAL, "Internal error")


def _response(message, code, detail=None, groups=()):
    operation = {CHARSET: c.values(c.CHARSET, "utf-8"), LANGUAGE: c.values(c.LANGUAGE, "en")}
    if detail:
        operation["status-message"] = c.values(c.TEXT, _limited_utf8(detail, 255))
    version = message.version if message.version in ((1, 0), (1, 1), (2, 0)) else (2, 0)
    data = c.Message(version, code, message.request_id, [(c.OPERATION, operation), *groups]).encode()
    return Response(data, media_type="application/ipp")


def create_ipp_app(service):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    limit = service.config.max_upload_bytes
    slots = asyncio.Semaphore(4)

    @app.post("/ipp/print/{slug}/jobs/{job_id}")
    @app.post("/ipp/print/{slug}")
    async def ipp(request: Request, slug: str, job_id: int | None = None):
        if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/ipp":
            return Response(status_code=415)
        address = service.config.public_host((request.scope.get("server") or ("localhost", 0))[0])
        async with slots:
            with tempfile.SpooledTemporaryFile(max_size=1024 * 1024) as stream:
                total = 0
                try:
                    async for chunk in request.stream():
                        total += len(chunk)
                        if total > limit + c.HEADER_LIMIT:
                            return Response(status_code=413)
                        if chunk:
                            await run_in_threadpool(stream.write, chunk)
                except ClientDisconnect:
                    return Response(status_code=400)
                stream.seek(0)
                return await run_in_threadpool(_process, service, stream, slug, address)

    return app
