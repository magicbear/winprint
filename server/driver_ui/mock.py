import io
import json

from PIL import Image, ImageDraw

from ..backends.base import PrinterNotFound
from .service import Frame


class MockDriver:
    def __init__(self, backend):
        self.backend = backend
        self.events = {}

    def supports(self, printer):
        return not printer.endswith(" (IPP)") and any(p["name"] == printer for p in self.backend.printers())

    def signature(self, printer):
        if not self.supports(printer):
            raise PrinterNotFound("此队列不支持驱动预设")
        return "mock-driver-v1"

    def open(self, session):
        actions = self.events.setdefault(session.id, [])
        while not session.stop.wait(0.05):
            if actions and actions[-1][0] == "key" and actions[-1][-1] == "Enter":
                return json.dumps({"base": session.base.decode() if session.base else None,
                                   "actions": actions}, ensure_ascii=False).encode()
        return None

    def frames(self, session):
        if session.done.is_set():
            self.events.pop(session.id, None)
            return []
        with Image.new("RGB", (320, 160), "white") as image:
            window = ImageDraw.Draw(image)
            window.text((10, 20), "Mock driver preferences", fill="black")
            window.text((10, 80), "Click and type; Enter saves.", fill="black")
            window.text((10, 120), f"Inputs: {len(self.events.get(session.id, ())) }", fill="black")
            data = io.BytesIO()
            image.save(data, format="JPEG", quality=80)
        return [Frame(1, "Mock driver preferences", 320, 160, data.getvalue())]

    def input(self, session, frame, event, point):
        self.events.setdefault(session.id, []).append((event.type, point, event.delta, event.text, event.key))

    def close_popup(self, session):
        return "没有可关闭的驱动弹窗。"

    def close_external(self, session, frame):
        return "外部窗口已关闭。"

    def cancel(self, session):
        pass
