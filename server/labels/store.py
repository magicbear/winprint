import json
import logging
import os
import re
import secrets
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock

from .models import BUILTIN_CATEGORIES, BuiltinTemplate, Label

log = logging.getLogger(__name__)


class TemplateStore:
    def __init__(self, root: Path, builtin_root: Path | None = None):
        self.root = root
        self.lock = Lock()
        self.builtins = {}
        self.builtin_root = builtin_root if builtin_root is not None else Path(__file__).parent / "builtin"
        for path in sorted(self.builtin_root.glob("*.json")):
            try:
                template = BuiltinTemplate.model_validate_json(path.read_text(encoding="utf-8"))
                if template.id != path.stem:
                    raise ValueError("内置模板 id 与文件名不一致")
                updated = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
            except (OSError, ValueError, UnicodeError):
                log.warning("跳过无法读取的内置标签模板 %s", path.name, exc_info=True)
                continue
            self.builtins[f"builtin:{template.id}"] = (template, updated)

    def ensure_writable(self, identifier):
        if identifier in self.builtins:
            raise PermissionError("内置模板不可修改")

    def _path(self, identifier):
        if not re.fullmatch(r"[a-f0-9]{32}", identifier):
            raise LookupError("标签模板不存在")
        return self.root / f"{identifier}.json"

    def get(self, identifier):
        if identifier in self.builtins:
            return self.builtins[identifier][0].label.model_copy(deep=True)
        path = self._path(identifier)
        try:
            return Label.model_validate_json(path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise LookupError("标签模板不存在") from exc
        except (ValueError, UnicodeError) as exc:
            log.warning("标签模板 %s 已损坏或不兼容", identifier, exc_info=True)
            raise ValueError("标签模板文件损坏或不兼容") from exc

    def put(self, identifier, label, *, existing=False):
        self.ensure_writable(identifier)
        path = self._path(identifier)
        with self.lock:
            self.root.mkdir(parents=True, exist_ok=True)
            if existing and not path.is_file():
                raise LookupError("标签模板不存在")
            temp_name = None
            try:
                with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self.root,
                                                 prefix=".label-", delete=False) as temp:
                    temp_name = temp.name
                    temp.write(label.model_dump_json(indent=2))
                    temp.flush()
                    os.fsync(temp.fileno())
                os.replace(temp_name, path)
            finally:
                if temp_name and os.path.exists(temp_name):
                    os.unlink(temp_name)

    def create(self, label):
        identifier = secrets.token_hex(16)
        self.put(identifier, label)
        return identifier

    def delete(self, identifier):
        self.ensure_writable(identifier)
        path = self._path(identifier)
        with self.lock:
            try:
                path.unlink()
            except FileNotFoundError as exc:
                raise LookupError("标签模板不存在") from exc

    def list(self):
        self.root.mkdir(parents=True, exist_ok=True)
        result = []
        with self.lock:
            for path in sorted(self.root.glob("*.json")):
                if not re.fullmatch(r"[a-f0-9]{32}", path.stem):
                    continue
                try:
                    label = Label.model_validate_json(path.read_text(encoding="utf-8"))
                    updated = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
                except (OSError, ValueError, UnicodeError):
                    log.warning("跳过无法读取的标签模板 %s", path.stem, exc_info=True)
                    continue
                result.append(dict(id=path.stem, name=label.name, width_mm=label.width_mm,
                                   height_mm=label.height_mm, updated_at=updated, builtin=False))
        for identifier, (template, updated) in sorted(
                self.builtins.items(), key=lambda item: (BUILTIN_CATEGORIES.index(item[1][0].category), item[0])):
            label = template.label
            result.append(dict(id=identifier, name=label.name, width_mm=label.width_mm,
                               height_mm=label.height_mm, updated_at=updated, builtin=True,
                               category=template.category, description=template.description,
                               recommended_printers=template.recommended_printers,
                               sample_variables=template.sample_variables))
        return result
