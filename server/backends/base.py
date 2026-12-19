from abc import ABC, abstractmethod


class PrinterNotFound(LookupError):
    pass


class PrinterError(RuntimeError):
    pass


class PrinterBackend(ABC):
    @abstractmethod
    def printers(self): ...

    @abstractmethod
    def capabilities(self, name): ...

    def ipp_capabilities(self, name):
        return self.capabilities(name)

    def advanced_capabilities(self, name):
        # Verify printer exists before returning empty descriptor.
        self.capabilities(name)
        return {"source": "none", "features": [], "parameters": []}

    def resolve_advanced(self, name, settings, *, orientations=None, copies=1):
        return []

    @abstractmethod
    def sheet(self, name, settings, landscape): ...

    def preview_sheet(self, name, settings, landscape, first_landscape):
        return self.sheet(name, settings, landscape)

    def label_device_plan(self, name, settings, landscape):
        caps = self.capabilities(name)
        dpi_x = min(600, settings.dpi or caps["defaults"]["dpi"] or 300)
        dpi_y = min(600, getattr(settings, "dpi_y", None) or dpi_x)
        return self.sheet(name, settings, landscape), dpi_x, dpi_y, []

    @abstractmethod
    def print_document(self, name, settings, document, pages, job_id, file_name): ...

    @abstractmethod
    def queue(self, name): ...

    @abstractmethod
    def cancel(self, name, spool_ids): ...

    @staticmethod
    def validate(settings, capabilities):
        settings.validate_copies(capabilities["max_copies"])
        for value, key, label in (
            (settings.paper_id, "papers", "纸张"),
            (settings.bin_id, "bins", "纸盒"),
            (settings.media_type_id, "media_types", "介质"),
        ):
            if value is not None and all(entry["id"] != value for entry in capabilities[key]):
                raise ValueError(f"打印机不支持所选{label}")
        if settings.duplex != "none" and not capabilities["duplex"]:
            raise ValueError("打印机不支持双面打印")
        if settings.dpi and capabilities["resolutions"] and not any(
            x == settings.dpi for x, _ in capabilities["resolutions"]
        ):
            raise ValueError("打印机不支持所选分辨率")


def repeat_pages(pages, copies, collate):
    if collate:
        return [page for _ in range(copies) for page in pages]
    return [page for page in pages for _ in range(copies)]


def software_runs(pages, settings):
    """Yield independent spool runs, preserving duplex sheet boundaries."""
    copies = settings.copies
    if settings.duplex == "none" or copies == 1:
        yield repeat_pages(pages, copies, settings.collate)
    elif settings.collate:
        for _ in range(copies):
            yield pages
    else:
        # A full duplex sheet can be repeated within one run. A one-page
        # tail needs a fresh run per copy so it never occupies both sides.
        for start in range(0, len(pages), 2):
            sheet = pages[start:start + 2]
            if len(sheet) == 2:
                yield sheet * copies
            else:
                for _ in range(copies):
                    yield sheet
