import hashlib
import json
import os
import re
import secrets
from pathlib import Path
from threading import RLock

ID = re.compile(r"[0-9a-f]{32}")
MAX_MODE = 1 << 20


class PresetStore:
    def __init__(self, root):
        self.root = Path(root)
        self.lock = RLock()

    def directory(self, printer):
        return self.root / hashlib.sha256(printer.encode("utf-8")).hexdigest()

    @staticmethod
    def _write(path, data):
        tmp = path.with_name(path.name + "." + secrets.token_hex(8) + ".tmp")
        try:
            tmp.write_bytes(data)
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)

    def _metadata(self, directory, item):
        self._write(directory / (item["id"] + ".json"),
                    json.dumps(item, ensure_ascii=False).encode("utf-8"))

    def _read(self, directory, preset_id):
        if not ID.fullmatch(preset_id):
            raise LookupError("驱动预设不存在")
        try:
            item = json.loads((directory / (preset_id + ".json")).read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise LookupError("驱动预设不存在") from exc
        return item

    def _default(self, directory):
        try:
            return (directory / "default").read_text(encoding="ascii")
        except FileNotFoundError:
            return None

    def has_default(self, printer):
        return bool(self._default(self.directory(printer)))

    @staticmethod
    def _name(name):
        name = name.strip()
        if not name or len(name) > 100:
            raise ValueError("预设名须为 1 到 100 个字符")
        return name

    def create(self, printer, signature, name, mode):
        if not mode or len(mode) > MAX_MODE:
            raise ValueError("驱动预设数据大小无效")
        directory = self.directory(printer)
        item = {"id": secrets.token_hex(16), "name": self._name(name), "signature": signature}
        with self.lock:
            directory.mkdir(parents=True, exist_ok=True)
            blob = directory / (item["id"] + ".devmode")
            self._write(blob, mode)
            try:
                self._metadata(directory, item)
            except Exception:
                blob.unlink(missing_ok=True)
                raise
        return self._public(item, None, signature)

    @staticmethod
    def _public(item, default, signature):
        return {"id": item["id"], "name": item["name"], "valid": item["signature"] == signature,
                "is_default": item["id"] == default}

    def list(self, printer, signature):
        directory = self.directory(printer)
        with self.lock:
            default = self._default(directory)
            entries = [self._public(self._read(directory, path.stem), default, signature)
                       for path in directory.glob("*.json") if ID.fullmatch(path.stem)]
        return sorted(entries, key=lambda entry: (not entry["is_default"], entry["name"]))

    def resolve(self, printer, signature, preset_id=None, *, use_default=True):
        directory = self.directory(printer)
        with self.lock:
            selected = preset_id or (self._default(directory) if use_default else None)
            if not selected:
                return None
            item = self._read(directory, selected)
            if item["signature"] != signature:
                if preset_id is None:
                    return None
                raise ValueError("驱动版本已改变，预设已失效")
            with (directory / (selected + ".devmode")).open("rb") as source:
                data = source.read(MAX_MODE + 1)
            if not data or len(data) > MAX_MODE:
                raise ValueError("驱动预设数据大小无效")
            return data

    def edit(self, printer, signature, preset_id, name=None, is_default=None):
        directory = self.directory(printer)
        with self.lock:
            item = self._read(directory, preset_id)
            if is_default and item["signature"] != signature:
                raise ValueError("失效预设不能设为默认")
            if name is not None:
                item["name"] = self._name(name)
                self._metadata(directory, item)
            if is_default:
                self._write(directory / "default", preset_id.encode("ascii"))
            elif is_default is False and self._default(directory) == preset_id:
                (directory / "default").unlink(missing_ok=True)
            return self._public(item, self._default(directory), signature)

    def delete(self, printer, preset_id):
        directory = self.directory(printer)
        with self.lock:
            self._read(directory, preset_id)
            if self._default(directory) == preset_id:
                (directory / "default").unlink(missing_ok=True)
            (directory / (preset_id + ".json")).unlink()
            (directory / (preset_id + ".devmode")).unlink(missing_ok=True)


def merge_base_mode(default, preset, advanced):
    """Choose the base for §6, before the caller applies basic fields."""
    return advanced(preset if preset is not None else default)
