import logging
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from threading import Lock

from .backends.base import PrinterError

log = logging.getLogger(__name__)
MISSING_QUEUE = "打印机已改名或不存在"
REFRESHABLE = ("spooling", "printing", "unknown")


class JobNotFound(LookupError):
    pass


class JobPrinterUnavailable(PrinterError):
    pass


@dataclass
class Job:
    job_id: str
    file_name: str
    printer: str
    pages: int
    submitted_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    status: str = "spooling"
    error: str | None = None
    spool_ids: list[int] = field(default_factory=list)
    awaiting_document: bool = False
    keep_until: float = 0

    def public(self):
        result = asdict(self)
        del result["spool_ids"], result["awaiting_document"], result["keep_until"]
        return result


class Jobs:
    def __init__(self, backend):
        self.backend = backend
        self.records = {}
        self.lock = Lock()
        self.print_locks = {}

    def _register(self, job):
        self.records[job.job_id] = job
        if len(self.records) > 100:
            oldest = next((j.job_id for j in self.records.values()
                           if j.status in ("done", "cancelled", "error") and j.keep_until <= time.time()), None)
            if oldest:
                del self.records[oldest]

    def reserve(self, job):
        with self.lock:
            self._register(job)

    def reserve_batch(self, batch):
        with self.lock:
            now = time.time()
            excess = max(0, len(self.records) + len(batch) - 5000)
            for job in list(self.records.values()):
                if not excess:
                    break
                if job.status in ("done", "cancelled", "error"):
                    del self.records[job.job_id]
                    excess -= 1
            for job in batch:
                job.keep_until = now + 24 * 60 * 60
                job.awaiting_document = True
                self._register(job)

    def availability(self, identifiers):
        with self.lock:
            return {identifier: identifier in self.records for identifier in identifiers if identifier}

    def submit(self, job, document, pages, settings, submitter=None):
        with self.lock:
            print_lock = self.print_locks.setdefault(job.printer, Lock())
        with print_lock:
            with self.lock:
                if job.status == "cancelled":
                    raise PrinterError("打印作业已取消")
                job.awaiting_document = False
                job.pages = len(pages)
                self._register(job)
            try:
                ids = submitter() if submitter is not None else self.backend.print_document(
                    job.printer, settings, document, pages, job.job_id, job.file_name,
                )
            except Exception as exc:
                self.fail(job, str(exc) if isinstance(exc, (PrinterError, ValueError)) else "提交打印失败")
                raise
            with self.lock:
                job.spool_ids = ids
                job.status = "printing" if ids else "done"
            return ids

    def fail(self, job, detail):
        with self.lock:
            if job.status != "cancelled":
                job.awaiting_document = False
                job.status = "error"
                job.error = detail

    def list(self):
        with self.lock:
            to_refresh = [j for j in self.records.values()
                          if j.spool_ids and j.status in REFRESHABLE]
        queues, missing = {}, set()
        for name in {job.printer for job in to_refresh}:
            try:
                queues[name] = self.backend.queue(name)
            except LookupError:
                missing.add(name)
            except Exception:
                log.exception("无法读取打印队列")
        with self.lock:
            for job in to_refresh:
                if job.status not in REFRESHABLE:
                    continue
                if job.printer in missing:
                    if job.status != "unknown":
                        log.info("无法刷新作业 %s：打印机 %s 已改名或不存在", job.job_id, job.printer)
                    job.status, job.error = "unknown", MISSING_QUEUE
                    continue
                if job.printer not in queues:
                    continue
                states = {queues[job.printer].get(spool_id, "done") for spool_id in job.spool_ids}
                job.status = next(state for state in ("error", "printing", "spooling", "cancelled", "done")
                                  if state in states)
                job.error = "打印队列报告错误" if job.status == "error" else None
            return [job.public() for job in reversed(self.records.values())]

    def cancel(self, job_id):
        with self.lock:
            job = self.records.get(job_id)
            if job is None:
                raise JobNotFound("打印作业不存在")
            if job.awaiting_document:
                job.awaiting_document = False
                job.status = "cancelled"
                return True
            if not job.spool_ids or job.status in ("done", "cancelled"):
                return False
        try:
            if not self.backend.cancel(job.printer, job.spool_ids):
                return False
        except LookupError as exc:
            with self.lock:
                if job.status in REFRESHABLE:
                    job.status, job.error = "unknown", MISSING_QUEUE
            raise JobPrinterUnavailable(f"{MISSING_QUEUE}，无法取消") from exc
        with self.lock:
            job.status = "cancelled"
            job.error = None
        return True
