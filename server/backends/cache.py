from hashlib import sha256
import json
from threading import RLock
from time import monotonic

TTL = 600


class PrinterCache:
    def __init__(self):
        self._entries = {}
        self._locks = {}
        self._lock = RLock()

    def _printer_lock(self, name):
        with self._lock:
            return self._locks.setdefault(name, RLock())

    def get(self, name, key, load):
        with self._printer_lock(name):
            entries = self._entries.setdefault(name, {})
            if key in entries and entries[key][0] > monotonic():
                return entries[key][1]
            value = load()
            now = monotonic()
            if len(entries) >= 256:
                for expired in [k for k, item in entries.items() if item[0] <= now]:
                    del entries[expired]
                if len(entries) >= 256:
                    del entries[next(iter(entries))]
            entries[key] = now + TTL, value
            return value

    def clear(self, name):
        with self._printer_lock(name):
            self._entries.pop(name, None)


class CachedBackend:
    def __init__(self, backend):
        self.backend = backend
        self.cache = PrinterCache()
        self._catalog_lock = RLock()
        self._catalog = {}

    def __getattr__(self, name):
        return getattr(self.backend, name)

    def printers(self):
        printers = self.backend.printers()
        current = {item["name"]: (item.get("driver"), item.get("port")) for item in printers}
        with self._catalog_lock:
            previous, self._catalog = self._catalog, current
        for name, identity in previous.items():
            if current.get(name) != identity:
                self.cache.clear(name)
        return printers

    def revision(self, name):
        revision = getattr(self.backend, "driver_revision", None)
        if revision is None:
            return None
        value = revision(name)
        if value is None:
            self.cache.clear(name)
        return value

    def refresh(self, name):
        refresh = getattr(self.backend, "refresh", None)
        if refresh:
            refresh(name)
        self.cache.clear(name)
        base = name.removesuffix(" (IPP)")
        if base in getattr(self.backend, "upstreams", {}):
            self.cache.clear(base)
            self.cache.clear(base + " (IPP)")

    def capabilities(self, name):
        revision = self.revision(name)
        return self.cache.get(name, ("web", revision), lambda: self.backend.capabilities(name))

    def ipp_capabilities(self, name):
        revision = self.revision(name)
        return self.cache.get(name, ("ipp", revision), lambda: self.backend.ipp_capabilities(name))

    def advanced_capabilities(self, name):
        revision = self.revision(name)
        return self.cache.get(name, ("advanced", revision), lambda: self.backend.advanced_capabilities(name))

    def preview_sheet(self, name, settings, landscape, first_landscape):
        revision = self.revision(name)
        preset = getattr(settings, "_driver_preset", None)
        advanced = getattr(settings, "advanced", None)
        adv_key = json.dumps(advanced, sort_keys=True, ensure_ascii=False) if advanced else None
        key = ("sheet", sha256(preset).digest() if preset else None, adv_key, revision, landscape, first_landscape, settings.paper_id, settings.bin_id,
               settings.media_type_id, settings.duplex, settings.color, settings.dpi,
               getattr(settings, "dpi_y", None), getattr(settings, "custom_size_mm", None))
        return self.cache.get(name, key, lambda: self.backend.preview_sheet(name, settings, landscape, first_landscape))

    def sheet(self, name, settings, landscape):
        return self.preview_sheet(name, settings, landscape, landscape)


    def media_sheets(self, name, papers, caps):
        batch = getattr(self.backend, "media_sheets", None)
        if batch:
            return self.cache.get(name, ("media-geometries", self.revision(name)),
                                  lambda: batch(name, papers, caps))
        return None
