import hashlib
import json
import os
import re
import secrets
import tempfile
import time
from threading import Lock

KEY_TTL = 7 * 24 * 3600
UNKEYED_TTL = 24 * 3600
MAX_RECORDS = 5000


class BatchStore:
    def __init__(self, root):
        self.root = root
        self.lock = Lock()
        self.active = set()
        self.count = None
        self.next_cleanup = 0

    def _cleanup(self):
        self.root.mkdir(parents=True, exist_ok=True)
        now = time.time()
        records = []
        for path in self.root.glob("b_*.json"):
            if path.stem in self.active:
                continue
            batch = json.loads(path.read_text(encoding="utf-8"))
            age = now - batch.get("created_at", path.stat().st_mtime)
            ttl = KEY_TTL if batch.get("keyed", True) else UNKEYED_TTL
            records.append((path, batch, age, ttl))
        records.sort(key=lambda item: item[0].stat().st_mtime)
        remaining = len(records) + len(self.active)
        target = MAX_RECORDS - max(1, MAX_RECORDS // 10) if remaining >= MAX_RECORDS else MAX_RECORDS
        for path, batch, age, ttl in records:
            if age < ttl and remaining < target:
                continue
            if batch["status"] != "done" and batch.get("attempted_index") is not None:
                archive = self.root / "uncertain"
                archive.mkdir(exist_ok=True)
                os.replace(path, archive / path.name)
            elif batch["status"] == "in_progress" and age < ttl:
                continue
            else:
                path.unlink()
            remaining -= 1
        self.count = remaining
        self.next_cleanup = now + 60

    def _cleanup_if_needed(self):
        if self.count is None or self.count >= MAX_RECORDS or time.time() >= self.next_cleanup:
            self._cleanup()

    def find(self, key, fingerprint):
        if key is None:
            return None
        if not re.fullmatch(r"[\x21-\x7e]{1,128}", key):
            raise ValueError("Idempotency-Key 必须为 1 至 128 个可见 ASCII 字符")
        identifier = "b_" + hashlib.sha256(key.encode()).hexdigest()[:32]
        with self.lock:
            self._cleanup_if_needed()
            path = self.root / f"{identifier}.json"
            if not path.exists():
                path = self.root / "uncertain" / f"{identifier}.json"
            if not path.exists():
                return None
            batch = json.loads(path.read_text(encoding="utf-8"))
            if batch["fingerprint"] != fingerprint:
                raise ValueError("Idempotency-Key 已用于其他打印请求")
            return batch

    def begin(self, key, fingerprint, jobs):
        if key is not None and not re.fullmatch(r"[\x21-\x7e]{1,128}", key):
            raise ValueError("Idempotency-Key 必须为 1 至 128 个可见 ASCII 字符")
        identifier = ("b_" + hashlib.sha256(key.encode()).hexdigest()[:32]
                      if key is not None else "b_" + secrets.token_hex(16))
        path = self.root / f"{identifier}.json"
        with self.lock:
            self._cleanup_if_needed()
            archived = self.root / "uncertain" / path.name
            if archived.exists():
                path = archived
            if path.exists():
                existing = json.loads(path.read_text(encoding="utf-8"))
                if existing["fingerprint"] != fingerprint:
                    raise ValueError("Idempotency-Key 已用于其他打印请求")
                return existing, False
            batch = {"batch_id": identifier, "fingerprint": fingerprint, "status": "in_progress",
                     "keyed": key is not None, "created_at": time.time(),
                     "job_ids": [], "items": [{"job_id": job, "state": "pending"} for job in jobs],
                     "attempted_index": None}
            self._write(path, batch)
            self.active.add(identifier)
            self.count += 1
            return batch, True

    def save(self, batch):
        with self.lock:
            self._write(self.root / f"{batch['batch_id']}.json", batch)
            if batch["status"] != "in_progress":
                self.active.discard(batch["batch_id"])

    def abandon(self, batch):
        with self.lock:
            (self.root / f"{batch['batch_id']}.json").unlink()
            self.active.discard(batch["batch_id"])
            self.count -= 1

    def release(self, batch):
        with self.lock:
            self.active.discard(batch["batch_id"])

    def _write(self, path, batch):
        self.root.mkdir(parents=True, exist_ok=True)
        name = None
        try:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self.root,
                                             prefix=".batch-", delete=False) as temp:
                name = temp.name
                json.dump(batch, temp, ensure_ascii=False)
                temp.flush()
                os.fsync(temp.fileno())
            os.replace(name, path)
        finally:
            if name and os.path.exists(name):
                os.unlink(name)
