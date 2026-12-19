"""Windows driver window capture and scoped input."""
import ctypes
import io
import json
import logging
import struct
from contextlib import contextmanager, suppress
from ctypes import wintypes

import pywintypes
import win32api
import win32con as con
import win32gui
import win32print
import win32process
from PIL import Image

from . import controls
from .service import Frame
from .windows import Window, WindowTracker, close_target
from ..backends.base import PrinterError, PrinterNotFound

log = logging.getLogger(__name__)

USER = ctypes.WinDLL("user32", use_last_error=True)
SPOOL = ctypes.WinDLL("winspool.drv", use_last_error=True)
SPOOL.DocumentPropertiesW.argtypes = [wintypes.HWND, wintypes.HANDLE, wintypes.LPWSTR,
                                     ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD]
SPOOL.DocumentPropertiesW.restype = ctypes.c_long
USER.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
USER.PrintWindow.restype = wintypes.BOOL
GDI = ctypes.WinDLL("gdi32", use_last_error=True)
GDI.CreateDIBSection.argtypes = [wintypes.HDC, ctypes.c_void_p, wintypes.UINT,
                                 ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD]
GDI.CreateDIBSection.restype = wintypes.HBITMAP

OLE = ctypes.WinDLL("ole32")
OLE.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
OLE.CoInitializeEx.restype = ctypes.c_long
OLE.CoUninitialize.argtypes = []
OLE.CoUninitialize.restype = None
WTS = ctypes.WinDLL("wtsapi32", use_last_error=True)
WTS.WTSQuerySessionInformationW.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_int,
                                          ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.DWORD)]
WTS.WTSQuerySessionInformationW.restype = wintypes.BOOL
WTS.WTSFreeMemory.argtypes = [ctypes.c_void_p]
WTS.WTSFreeMemory.restype = None

USER.RealChildWindowFromPoint.argtypes = [wintypes.HWND, wintypes.POINT]
USER.RealChildWindowFromPoint.restype = wintypes.HWND
USER.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
USER.PostMessageW.restype = wintypes.BOOL
USER.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
USER.OpenInputDesktop.restype = wintypes.HANDLE
USER.CloseDesktop.argtypes = [wintypes.HANDLE]
USER.CloseDesktop.restype = wintypes.BOOL
USER.GetUserObjectInformationW.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                          wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
USER.GetUserObjectInformationW.restype = wintypes.BOOL
USER.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
USER.AttachThreadInput.restype = wintypes.BOOL
USER.SetForegroundWindow.argtypes = [wintypes.HWND]
USER.SetForegroundWindow.restype = wintypes.BOOL
USER.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT,
                             wintypes.UINT, wintypes.UINT]
USER.PeekMessageW.restype = wintypes.BOOL
SET_DPI_CONTEXT = getattr(USER, "SetThreadDpiAwarenessContext", None)
if SET_DPI_CONTEXT:
    SET_DPI_CONTEXT.argtypes = [ctypes.c_void_p]
    SET_DPI_CONTEXT.restype = ctypes.c_void_p


class MouseInput(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("data", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]


class KeyInput(ctypes.Structure):
    _fields_ = [("key", wintypes.WORD), ("scan", wintypes.WORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]


class InputData(ctypes.Union):
    _fields_ = [("mouse", MouseInput), ("key", KeyInput)]


class Input(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("data", InputData)]


USER.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(Input), ctypes.c_int]
USER.SendInput.restype = wintypes.UINT

class GUIThreadInfo(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("active", wintypes.HWND), ("focus", wintypes.HWND), ("capture", wintypes.HWND),
                ("menu_owner", wintypes.HWND), ("move_size", wintypes.HWND),
                ("caret", wintypes.HWND), ("caret_rect", wintypes.RECT)]


USER.GetGUIThreadInfo.argtypes = [wintypes.DWORD, ctypes.POINTER(GUIThreadInfo)]
USER.GetGUIThreadInfo.restype = wintypes.BOOL
USER.GetDlgItem.argtypes = [wintypes.HWND, ctypes.c_int]
USER.GetDlgItem.restype = wintypes.HWND



class ComboInfo(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("item", wintypes.RECT), ("button", wintypes.RECT),
                ("state", wintypes.DWORD), ("combo", wintypes.HWND),
                ("edit", wintypes.HWND), ("listbox", wintypes.HWND)]


class NotifyHeader(ctypes.Structure):
    _fields_ = [("window", wintypes.HWND), ("identifier", ctypes.c_size_t), ("code", wintypes.UINT)]


class TabHit(ctypes.Structure):
    _fields_ = [("point", wintypes.POINT), ("flags", wintypes.UINT)]


class ScrollBarInfo(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("rect", wintypes.RECT), ("line", ctypes.c_int),
                ("thumb_top", ctypes.c_int), ("thumb_bottom", ctypes.c_int),
                ("reserved", ctypes.c_int), ("state", wintypes.DWORD * 6)]


class ScrollInfo(ctypes.Structure):
    _fields_ = [("size", wintypes.UINT), ("mask", wintypes.UINT), ("minimum", ctypes.c_int),
                ("maximum", ctypes.c_int), ("page", wintypes.UINT), ("position", ctypes.c_int),
                ("track", ctypes.c_int)]


USER.GetComboBoxInfo.argtypes = [wintypes.HWND, ctypes.POINTER(ComboInfo)]
USER.GetComboBoxInfo.restype = wintypes.BOOL
USER.GetNextDlgGroupItem.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.BOOL]
USER.GetNextDlgGroupItem.restype = wintypes.HWND
USER.GetDlgCtrlID.argtypes = [wintypes.HWND]
USER.GetDlgCtrlID.restype = ctypes.c_int
USER.GetScrollBarInfo.argtypes = [wintypes.HWND, wintypes.LONG, ctypes.POINTER(ScrollBarInfo)]
USER.GetScrollBarInfo.restype = wintypes.BOOL
USER.GetScrollInfo.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.POINTER(ScrollInfo)]
USER.GetScrollInfo.restype = wintypes.BOOL
USER.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                                    wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
USER.SendMessageTimeoutW.restype = wintypes.LPARAM
USER.BringWindowToTop.argtypes = [wintypes.HWND]
USER.BringWindowToTop.restype = wintypes.BOOL


class ProcessEntry(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD),
                ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
                ("parent", wintypes.DWORD), ("priority", wintypes.LONG), ("flags", wintypes.DWORD),
                ("name", wintypes.WCHAR * 260)]


KERNEL = ctypes.WinDLL("kernel32", use_last_error=True)
KERNEL.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
KERNEL.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
for query in (KERNEL.Process32FirstW, KERNEL.Process32NextW):
    query.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
    query.restype = wintypes.BOOL
KERNEL.CloseHandle.argtypes = [wintypes.HANDLE]
KERNEL.CloseHandle.restype = wintypes.BOOL
USER.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
USER.GetAncestor.restype = wintypes.HWND


def process_snapshot():
    snapshot = KERNEL.CreateToolhelp32Snapshot(2, 0)  # TH32CS_SNAPPROCESS
    if not snapshot or snapshot == ctypes.c_void_p(-1).value:
        log.warning("Driver process snapshot failed: GetLastError=%s", ctypes.get_last_error())
        return {}
    try:
        entries = {}
        entry = ProcessEntry(size=ctypes.sizeof(ProcessEntry))
        found = KERNEL.Process32FirstW(snapshot, ctypes.byref(entry))
        while found:
            entries[entry.pid] = entry.parent, entry.name
            found = KERNEL.Process32NextW(snapshot, ctypes.byref(entry))
        return entries
    finally:
        KERNEL.CloseHandle(snapshot)


def window_snapshot():
    windows = []

    def collect(hwnd, unused):
        with suppress(pywintypes.error):
            tid, pid = win32process.GetWindowThreadProcessId(hwnd)
            enabled = bool(win32gui.IsWindowEnabled(hwnd))
            windows.append(Window(hwnd, tid, pid, win32gui.GetWindow(hwnd, con.GW_OWNER),
                                  win32gui.GetWindowText(hwnd), win32gui.GetClassName(hwnd),
                                  bool(win32gui.IsWindowVisible(hwnd)), enabled,
                                  win32gui.GetWindow(hwnd, 6) if not enabled else 0))  # GW_ENABLEDPOPUP
        return True

    win32gui.EnumWindows(collect, None)
    return windows


class ControlMessageError(Exception):
    pass


def send_control(hwnd, message, wparam=0, lparam=0):
    result = ctypes.c_size_t()
    ctypes.set_last_error(0)
    if not USER.SendMessageTimeoutW(hwnd, message, wparam, lparam, 0x03, 250, ctypes.byref(result)):
        raise ControlMessageError(f"SendMessageTimeoutW 0x{message:04x} GetLastError={ctypes.get_last_error()}")
    return wintypes.LPARAM(result.value).value


def foreground_call(name, *args):
    ctypes.set_last_error(0)
    result = getattr(USER, name)(*args)
    if not result:
        log.warning("Driver input foreground step %s failed: GetLastError=%s", name, ctypes.get_last_error())
    return bool(result)


@contextmanager
def dpi_aware():
    previous = (SET_DPI_CONTEXT(-4) or SET_DPI_CONTEXT(-3)) if SET_DPI_CONTEXT else None
    try:
        yield
    finally:
        if previous:
            SET_DPI_CONTEXT(previous)


def post(hwnd, message, wparam=0, lparam=0):
    ctypes.set_last_error(0)
    return bool(USER.PostMessageW(hwnd, message, wparam, lparam))


def send_input(*events):
    entries = (Input * len(events))(*events)
    ctypes.set_last_error(0)
    return USER.SendInput(len(entries), entries, ctypes.sizeof(Input)) == len(entries)


def mouse(flags, delta=0, x=0, y=0):
    return Input(0, InputData(mouse=MouseInput(x, y, delta & 0xffffffff, flags, 0, 0)))


def key_input(key, flags=0):
    return Input(1, InputData(key=KeyInput(key, 0, flags, 0, 0)))


KEY_CODES = {"Tab": 9, "Enter": 13, "Escape": 27, "Backspace": 8, "Delete": 46,
             "ArrowLeft": 37, "ArrowRight": 39, "ArrowUp": 38, "ArrowDown": 40,
             "Home": 36, "End": 35, "PageUp": 33, "PageDown": 34, "Space": 32}
def _mode_length(data):
    if len(data) < 72:
        raise ValueError("DEVMODE 数据不完整")
    public, extra = struct.unpack_from("<HH", data, 68)
    if not 72 <= public <= 220 or public + extra > len(data):
        raise ValueError("DEVMODE 数据长度无效")
    return public, extra


def from_bytes(data):
    """Use documented DEVMODEW offsets and keep the driver's exact private payload."""
    public, extra = _mode_length(data)
    from ..backends.printticket import bytes_to_pydevmode
    if pywintypes.DEVMODEType().Size != public:
        raise ValueError("该驱动的 DEVMODEW 版本不能用于此预设")
    return bytes_to_pydevmode(data[:public+extra], pywintypes.DEVMODEType)


def _pack_point(x, y):
    return (x & 0xffff) | ((y & 0xffff) << 16)


class WindowsDriver:
    def __init__(self, backend):
        self.backend = backend

    def supports(self, printer):
        return not printer.endswith(" (IPP)") and any(p["name"] == printer for p in self.backend.printers())

    def signature(self, printer):
        from ..backends.win32 import printer_handle
        if not self.supports(printer):
            raise PrinterNotFound("此队列不支持驱动预设")
        with printer_handle(printer) as handle:
            info = win32print.GetPrinter(handle, 2)
            drivers = win32print.EnumPrinterDrivers(info["pServerName"] or None, None, 6)
            driver = next((item for item in drivers if item["Name"] == info["pDriverName"]), None)
            if driver is None:
                raise PrinterError("无法识别此队列的打印驱动版本")
            binary = driver.get("DriverPath")
            file_version = None
            if binary:
                with suppress(pywintypes.error):
                    fixed = win32api.GetFileVersionInfo(binary, "\\")
                    file_version = fixed["FileVersionMS"], fixed["FileVersionLS"]
            if not driver.get("DriverVersion") and not file_version:
                raise PrinterError("打印驱动未报告可验证的版本")
            return json.dumps([driver.get(key) for key in
                               ("Name", "Environment", "Version", "DriverVersion", "DriverDate")]
                              + [binary, file_version], default=str, ensure_ascii=False)

    @staticmethod
    def desktop_state():
        buffer = ctypes.c_void_p()
        length = wintypes.DWORD()
        if WTS.WTSQuerySessionInformationW(None, 0xffffffff, 8, ctypes.byref(buffer), ctypes.byref(length)):
            try:
                if (buffer and length.value >= ctypes.sizeof(ctypes.c_int)
                        and ctypes.cast(buffer, ctypes.POINTER(ctypes.c_int)).contents.value != 0):
                    return "locked"  # A disconnected session may still return its Default desktop.
            finally:
                WTS.WTSFreeMemory(buffer)
        desktop = USER.OpenInputDesktop(0, False, 0x0001)  # DESKTOP_READOBJECTS
        if not desktop:
            return "locked" if ctypes.get_last_error() == 5 else "unknown"
        try:
            name = ctypes.create_unicode_buffer(256)
            if not USER.GetUserObjectInformationW(desktop, 2, name, ctypes.sizeof(name), None):
                return "unknown"
            return "unlocked" if name.value.casefold() == "default" else "locked"
        finally:
            USER.CloseDesktop(desktop)

    def open(self, session):
        hr = OLE.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
        if hr < 0:
            raise PrinterError(f"无法初始化驱动对话框 COM STA (0x{hr & 0xffffffff:08x})")
        try:
            with dpi_aware():
                return self._open_dialog(session)
        finally:
            OLE.CoUninitialize()

    def _open_dialog(self, session):
        from ..backends.win32 import printer_handle
        session.thread_id = win32api.GetCurrentThreadId()
        owner = win32gui.CreateWindowEx(0, "STATIC", "winprint-web driver owner", con.WS_POPUP,
                                       0, 0, 1, 1, 0, 0, 0, None)
        session.owner = owner
        try:
            session.tracker = WindowTracker(win32api.GetCurrentProcessId(), session.thread_id, owner,
                                            session.printer, window_snapshot(), process_snapshot())
            with printer_handle(session.printer) as handle:
                call = SPOOL.DocumentPropertiesW
                name = session.printer
                size = call(owner, int(handle), name, None, None, 0)
                if not 72 <= size <= (1 << 20):
                    raise PrinterError("驱动未返回有效的 DEVMODE 缓冲区")
                output = ctypes.create_string_buffer(size)
                if session.base is not None:
                    public, extra = _mode_length(session.base)
                    if public != pywintypes.DEVMODEType().Size or public + extra != size:
                        raise ValueError("预设 DEVMODE 已与打印驱动不匹配")
                    initial = ctypes.create_string_buffer(session.base[:public+extra], size)
                else:
                    initial = ctypes.create_string_buffer(size)
                    if call(owner, int(handle), name, initial, None, con.DM_OUT_BUFFER) != 1:
                        raise PrinterError("无法读取驱动默认设置")
                if session.stop.is_set():
                    return None
                reply = call(owner, int(handle), name, output, initial,
                             con.DM_IN_BUFFER | con.DM_OUT_BUFFER | con.DM_IN_PROMPT)
                if reply == 2:
                    return None
                if reply != 1:
                    raise PrinterError("驱动界面打开失败。请确认 Windows 已登录交互桌面")
                public, extra = _mode_length(output.raw)
                if public + extra != size:
                    raise PrinterError("驱动返回的 DEVMODE 无法按当前缓冲区大小回放")
                data = output.raw[:public+extra]
                from_bytes(data)  # Reject formats that cannot be replayed before saving.
                return data
        finally:
            win32gui.DestroyWindow(owner)

    @staticmethod
    def _identity(hwnd):
        if hwnd and win32gui.IsWindow(hwnd):
            with suppress(pywintypes.error):
                return hwnd, *win32process.GetWindowThreadProcessId(hwnd)
        return None

    @staticmethod
    def _belongs(session, hwnd):
        identity = WindowsDriver._identity(hwnd)
        if not identity or hwnd == session.owner:
            return False
        _, thread, pid = identity
        if thread == session.thread_id and pid == win32api.GetCurrentProcessId():
            return True
        root = USER.GetAncestor(hwnd, 2)  # GA_ROOT, not GA_ROOTOWNER
        item = session.related.get(root)
        return bool(item and not item.external and item.window.identity[1:] == (thread, pid)
                    and WindowsDriver._identity(root) == item.window.identity)

    def _related(self, session):
        with session.tracking_lock:
            if session.tracker is None:
                return []
            items = session.tracker.update(window_snapshot(), process_snapshot(), win32gui.GetForegroundWindow())
            # If the image name could not be established, don't expose a foreign process.
            items = [item for item in items if item.process or item.window.pid == session.tracker.pid]
            previous = {entry.window.identity for entry in session.related.values()}
            for item in items:
                if item.window.identity not in previous:
                    log.info("Driver window associated: pid=%s class=%s process=%s popup=%s external=%s",
                             item.window.pid, item.window.kind, item.process, item.popup, item.external)
            session.related = {item.window.handle: item for item in items}
            return items

    @staticmethod
    def _capture(hwnd, width, height):
        window_dc = win32gui.GetWindowDC(hwnd)
        dc = bitmap = old = None
        try:
            dc = win32gui.CreateCompatibleDC(window_dc)
            # Negative height requests top-down BGRX, independent of screen bit depth.
            header = ctypes.create_string_buffer(struct.pack("<IiiHHIIiiII", 40, width, -height,
                                                            1, 32, 0, 0, 0, 0, 0, 0))
            bits = ctypes.c_void_p()
            bitmap = GDI.CreateDIBSection(dc, header, 0, ctypes.byref(bits), None, 0)
            if not bitmap or not bits:
                return None
            old = win32gui.SelectObject(dc, bitmap)
            for flags in (2, 0):
                length = width * height * 4
                ctypes.memset(bits, 0, length)
                if not USER.PrintWindow(hwnd, dc, flags):
                    continue
                pixels = ctypes.string_at(bits, length)
                with Image.frombytes("RGB", (width, height), pixels, "raw", "BGRX") as image:
                    if not image.getbbox():
                        continue
                    data = io.BytesIO()
                    image.save(data, format="JPEG", quality=75)
                    return data.getvalue()
            return None
        finally:
            if old:
                with suppress(pywintypes.error):
                    win32gui.SelectObject(dc, old)
            if dc:
                win32gui.DeleteDC(dc)
            if bitmap:
                win32gui.DeleteObject(bitmap)
            win32gui.ReleaseDC(hwnd, window_dc)

    def frames(self, session):
        with dpi_aware():
            return self._frames(session)

    def _frames(self, session):
        result = []
        capture_budget = 8
        for item in self._related(session):
            window = item.window
            hwnd = window.handle
            data = b""
            width = height = 0
            if not item.external and capture_budget and self._identity(hwnd) == window.identity:
                try:
                    x, y, right, bottom = win32gui.GetWindowRect(hwnd)
                    width, height = right-x, bottom-y
                    if 0 < width <= 3000 and 0 < height <= 2000:
                        capture_budget -= 1
                        if window.pid != win32api.GetCurrentProcessId():
                            send_control(hwnd, 0)  # WM_NULL: probe a potentially unresponsive helper.
                        data = self._capture(hwnd, width, height) or b""
                except (pywintypes.error, ValueError, ControlMessageError):
                    log_capture_failure()
            result.append(Frame(hwnd, window.title, width, height, data, item.process,
                                item.external, item.popup, window.enabled, window.identity))
        return result

    def _hit(self, session, hwnd, screen):
        target = hwnd
        while True:
            local = win32gui.ScreenToClient(target, screen)
            _, _, width, height = win32gui.GetClientRect(target)
            if not (0 <= local[0] < width and 0 <= local[1] < height):
                return target, local, False
            child = USER.RealChildWindowFromPoint(target, wintypes.POINT(*local))
            if not child or child == target:
                return target, local, True
            if not self._belongs(session, child) or not win32gui.IsChild(hwnd, child):
                return None, local, False
            if not win32gui.IsWindowEnabled(child):
                return None, local, False
            target = child

    def _control_parent(self, session, hwnd):
        parent = win32gui.GetParent(hwnd)
        if self._belongs(session, parent) and win32gui.IsChild(parent, hwnd):
            return parent
        return None

    def _command(self, session, target, code):
        parent = self._control_parent(session, target)
        if not parent:
            raise ControlMessageError("控件没有可用的同线程父窗口")
        identifier = USER.GetDlgCtrlID(target) & 0xffff
        if not post(parent, con.WM_COMMAND, identifier | (code << 16), target):
            raise ControlMessageError(f"PostMessageW(WM_COMMAND) GetLastError={ctypes.get_last_error()}")

    def _select_radio(self, session, target):
        parent = self._control_parent(session, target)
        if not parent:
            raise ControlMessageError("单选按钮没有可用的同线程父窗口")
        current = target
        seen = {target}
        send_control(target, controls.BM_SETCHECK, 1)
        while current:
            current = USER.GetNextDlgGroupItem(parent, current, False)
            if current in seen or not self._belongs(session, current) or not win32gui.IsChild(parent, current):
                break
            seen.add(current)
            if (win32gui.GetClassName(current).lower() == "button"
                    and win32gui.GetWindowLong(current, con.GWL_STYLE) & 0xf in (4, 9)):
                send_control(current, controls.BM_SETCHECK, 0)

    def _combo_for_popup(self, session, popup):
        for candidate in set(session.focus.values()):
            if not self._belongs(session, candidate) or win32gui.GetClassName(candidate).lower() != "combobox":
                continue
            info = ComboInfo(size=ctypes.sizeof(ComboInfo))
            if USER.GetComboBoxInfo(candidate, ctypes.byref(info)) and info.listbox == popup:
                return candidate
        return None

    @staticmethod
    def _send_buffer(session, hwnd, message, buffer, wparam=0):
        identity = WindowsDriver._identity(hwnd)
        if not identity or identity[2] != win32api.GetCurrentProcessId():
            raise ControlMessageError("不能向其他进程发送带本地指针的控件消息")
        if len(session.input_buffers) >= 8:
            raise ControlMessageError("驱动窗口连续未响应，请关闭并重新打开")
        try:
            return send_control(hwnd, message, wparam, ctypes.addressof(buffer))
        except ControlMessageError:
            # The receiving thread may still be using the pointer after timeout.
            session.input_buffers.append(buffer)
            raise

    def _notify_tab(self, session, target, parent, code):
        identifier = USER.GetDlgCtrlID(target)
        header = NotifyHeader(target, identifier, code & 0xffffffff)
        return self._send_buffer(session, parent, con.WM_NOTIFY, header, identifier)

    def _click_control(self, session, target, action, style, local):
        if action in ("notify-button", "toggle-button", "radio-button"):
            if action == "toggle-button":
                state = send_control(target, con.BM_GETCHECK)
                send_control(target, controls.BM_SETCHECK, (state + 1) % (3 if style & 0xf == 6 else 2))
            elif action == "radio-button":
                self._select_radio(session, target)
            self._command(session, target, 0)  # BN_CLICKED
        elif action == "click-button":
            send_control(target, controls.BM_CLICK)
        elif action == "open-combo":
            opened = send_control(target, 0x0157)  # CB_GETDROPPEDSTATE
            if not send_control(target, controls.CB_SHOWDROPDOWN, int(not opened)):
                raise ControlMessageError("CB_SHOWDROPDOWN 未能打开或关闭下拉列表")
        elif action in ("select-combo", "select-list"):
            item = send_control(target, 0x01A9, 0, _pack_point(*local))  # LB_ITEMFROMPOINT
            if item >> 16:
                return
            index = item & 0xffff
            if action == "select-combo":
                combo = self._combo_for_popup(session, target)
                if not combo:
                    raise ControlMessageError("找不到下拉列表对应的驱动控件")
                old = send_control(combo, 0x0147)  # CB_GETCURSEL
                if send_control(combo, controls.CB_SETCURSEL, index) < 0:
                    raise ControlMessageError("CB_SETCURSEL 拒绝了所选条目")
                if old != index:
                    self._command(session, combo, controls.CBN_SELCHANGE)
                if self._belongs(session, combo):
                    send_control(combo, controls.CB_SHOWDROPDOWN, 0)
            else:
                if style & 0x0808:  # LBS_MULTIPLESEL / LBS_EXTENDEDSEL
                    old = send_control(target, 0x0187, index)  # LB_GETSEL
                    result = send_control(target, 0x0185, int(old <= 0), index)  # LB_SETSEL
                else:
                    result = send_control(target, 0x0186, index)  # LB_SETCURSEL
                if result < 0:
                    raise ControlMessageError("列表控件拒绝了所选条目")
                if style & 1:  # LBS_NOTIFY
                    self._command(session, target, 1)  # LBN_SELCHANGE
        elif action == "select-tab":
            hit = TabHit(wintypes.POINT(*local))
            index = self._send_buffer(session, target, 0x130D, hit)  # TCM_HITTEST
            if index < 0:
                return
            if style & 0x0100:  # TCS_BUTTONS: setting focus does not select.
                parent = self._control_parent(session, target)
                if parent and send_control(target, 0x130B) != index:  # TCM_GETCURSEL
                    if not self._notify_tab(session, target, parent, -552):  # TCN_SELCHANGING
                        send_control(target, 0x130C, index)  # TCM_SETCURSEL
                        send_control(target, controls.TCM_SETCURFOCUS, index)
                        self._notify_tab(session, target, parent, -551)  # TCN_SELCHANGE
            else:
                # For normal tabs, this also sends both selection notifications.
                send_control(target, controls.TCM_SETCURFOCUS, index)

    def _scroll(self, session, target, x, y, horizontal, embedded, end=None):
        bar_id = 2 if embedded else (0 if horizontal else 1)
        info = ScrollBarInfo(size=ctypes.sizeof(ScrollBarInfo))
        object_id = -4 if embedded else (-6 if horizontal else -5)
        if not USER.GetScrollBarInfo(target, object_id, ctypes.byref(info)):
            return False
        recipient = self._control_parent(session, target) if embedded else target
        if not recipient:
            return False
        rect = info.rect
        minimum, maximum, position = (rect.left, rect.right, x) if horizontal else (rect.top, rect.bottom, y)
        if not (rect.left <= x < rect.right and rect.top <= y < rect.bottom):
            return False
        message = controls.WM_HSCROLL if horizontal else controls.WM_VSCROLL
        source = target if embedded else 0
        thumb_start, thumb_end = minimum + info.thumb_top, minimum + info.thumb_bottom
        if end is None:
            command = controls.scroll_click(position, minimum, maximum, thumb_start, thumb_end, info.line)
            if command is not None:
                send_control(recipient, message, command, source)
            return True
        limits = ScrollInfo(size=ctypes.sizeof(ScrollInfo), mask=7)
        if not thumb_start <= position < thumb_end or not USER.GetScrollInfo(target, bar_id, ctypes.byref(limits)):
            return False
        last = max(limits.minimum, limits.maximum - max(limits.page - 1, 0))
        span = max(1, maximum - minimum - 2 * info.line - (thumb_end - thumb_start))
        value = limits.position + round((end[0 if horizontal else 1] - position) * (last - limits.minimum) / span)
        value = min(last, max(limits.minimum, value))
        if not 0 <= value <= 65535:
            return False  # WM_*SCROLL carries only 16 bits of position.
        for command in (5, 4, 8):  # SB_THUMBTRACK, SB_THUMBPOSITION, SB_ENDSCROLL
            send_control(recipient, message, command | (value << 16), source)
        return True

    def _foreground_input(self, session, hwnd, event, screen=None, end=None, reason="自绘控件"):
        log.info("Driver input requires foreground: event=%s route=%s hwnd=%#x", event.type, reason, hwnd)
        if self.desktop_state() != "unlocked":
            log.warning("Driver foreground fallback stopped: desktop is locked or unavailable (%s)", reason)
            return f"{reason}需要前台输入。请先解锁 Windows 桌面。"
        if not self._belongs(session, hwnd) or not win32gui.IsWindowEnabled(hwnd):
            return "驱动窗口已关闭或被子对话框阻挡。"
        thread = win32api.GetCurrentThreadId()
        foreground = win32gui.GetForegroundWindow()
        foreground_thread = win32process.GetWindowThreadProcessId(foreground)[0] if foreground else 0
        USER.PeekMessageW(ctypes.byref(wintypes.MSG()), None, 0, 0, 0)
        attached = []
        try:
            if foreground != hwnd:
                foreground_call("SetForegroundWindow", hwnd)
            if win32gui.GetForegroundWindow() != hwnd:
                target_thread = win32process.GetWindowThreadProcessId(hwnd)[0]
                for peer in dict.fromkeys((foreground_thread, target_thread)):
                    if peer and peer != thread and foreground_call("AttachThreadInput", thread, peer, True):
                        attached.append(peer)
                foreground_call("BringWindowToTop", hwnd)
                foreground_call("SetForegroundWindow", hwnd)
            if win32gui.GetForegroundWindow() != hwnd:
                log.warning("Driver foreground verification failed: event=%s route=%s expected=%#x observed=%#x",
                            event.type, reason, hwnd, win32gui.GetForegroundWindow() or 0)
                return f"{reason}需要前台输入。Windows 拒绝切换到驱动窗口，请在主机上激活后重试。"
            if screen is None:
                focus = self._focused_window(hwnd)
                if not self._belongs(session, focus) or (focus != hwnd and not win32gui.IsChild(hwnd, focus)):
                    return "驱动对话框没有可用的输入焦点。"
                if win32gui.GetForegroundWindow() != hwnd:
                    return "驱动窗口已失去前台焦点，请重试。"
                key = KEY_CODES[event.key]
                extended = 1 if event.key in ("Delete", "ArrowLeft", "ArrowRight", "ArrowUp",
                                               "ArrowDown", "Home", "End", "PageUp", "PageDown") else 0
                sent = send_input(key_input(key, extended), key_input(key, extended | 2))
            else:
                for position in (screen, end) if end is not None else (screen,):
                    hit = win32gui.WindowFromPoint(position)
                    if not self._belongs(session, hit) or (hit != hwnd and not win32gui.IsChild(hwnd, hit)):
                        return "驱动窗口被遮挡或已移动，请等画面刷新后重试。"
                if win32gui.GetForegroundWindow() != hwnd:
                    return "驱动窗口已失去前台焦点，请重试。"
                if end is not None:
                    sent = send_input(self._move(screen), mouse(0x0002), self._move(end), mouse(0x0004))
                elif event.type == "wheel":
                    sent = send_input(self._move(screen), mouse(0x0800, event.delta))
                else:
                    sent = send_input(self._move(screen), mouse(0x0002), mouse(0x0004))
            if not sent:
                log.warning("Driver SendInput failed: event=%s route=%s GetLastError=%s",
                            event.type, reason, ctypes.get_last_error())
                return f"Windows SendInput 未接受{reason}的操作，请在主机上检查驱动窗口。"
        finally:
            for peer in reversed(attached):
                foreground_call("AttachThreadInput", thread, peer, False)
        return None

    @staticmethod
    def _focused_window(hwnd):
        info = GUIThreadInfo(size=ctypes.sizeof(GUIThreadInfo))
        if USER.GetGUIThreadInfo(win32process.GetWindowThreadProcessId(hwnd)[0], ctypes.byref(info)):
            return info.focus
        return None

    @staticmethod
    def _move(point):
        left, top, width, height = (win32api.GetSystemMetrics(n) for n in (76, 77, 78, 79))
        x, y = point
        return mouse(0xC001, x=(x-left)*65536//width + 65536//(2*width),
                     y=(y-top)*65536//height + 65536//(2*height))

    def input(self, session, frame, event, point):
        hwnd = frame.handle
        if frame.identity:
            self._related(session)
            related = session.related.get(hwnd)
            if not related or related.external or related.window.identity != frame.identity:
                return "窗口已关闭，请等画面刷新。"
        if not self._belongs(session, hwnd) or not win32gui.IsWindowEnabled(hwnd):
            return None
        try:
            with dpi_aware():
                return self._input(session, frame, event, point)
        except ControlMessageError as exc:
            log.warning("Driver control message failed: event=%s hwnd=%#x: %s", event.type, hwnd, exc)
            return f"驱动控件未完成{event.type}操作（{exc}）。请等画面刷新再试。"
        except pywintypes.error as exc:
            log.warning("Driver input Win32 error: event=%s hwnd=%#x: %s", event.type, hwnd, exc)
            return "驱动窗口已改变，请等画面刷新后重试。"

    def _input(self, session, frame, event, point):
        hwnd = frame.handle
        if point is not None:
            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
            if (right-left, bottom-top) != (frame.width, frame.height):
                return None
            start = point[0] if event.type == "drag" else point
            screen = left+start[0], top+start[1]
            end = (left+point[1][0], top+point[1][1]) if event.type == "drag" else None
            target, local, client = self._hit(session, hwnd, screen)
            if not target:
                return None
            name = win32gui.GetClassName(target)
            if event.type == "click" and name.lower() == "static":
                parent = self._control_parent(session, target)
                if parent and win32gui.GetClassName(parent).lower() == "combobox":
                    target, name = parent, "ComboBox"
                    local = win32gui.ScreenToClient(target, screen)
            style = win32gui.GetWindowLong(target, con.GWL_STYLE)
            action = controls.control_action(name, event.type, style)
            foreign = win32process.GetWindowThreadProcessId(target)[1] != win32api.GetCurrentProcessId()
            if foreign and action == "select-tab":
                return self._foreground_input(session, hwnd, event, screen, reason=f"{name} 跨进程选项卡")
            if event.type != "wheel":
                if name.lower() == "scrollbar":
                    if self._scroll(session, target, *screen, not style & 1, True, end):
                        return None
                elif not client:
                    hit = send_control(target, con.WM_NCHITTEST, 0, _pack_point(*screen))
                    if hit in (6, 7) and self._scroll(session, target, *screen, hit == 6, False, end):
                        return None
            if end is not None or not client or action == "scroll":
                return self._foreground_input(session, hwnd, event, screen, end, f"{name} 滚动条或非客户区")
            if event.type == "wheel":
                if post(target, con.WM_MOUSEWHEEL, (event.delta & 0xffff) << 16, _pack_point(*screen)):
                    return None
                error = ctypes.get_last_error()
                log.warning("Driver PostMessageW(WM_MOUSEWHEEL) failed: class=%s GetLastError=%s", name, error)
                return self._foreground_input(session, hwnd, event, screen, reason=f"{name} 滚轮")
            session.focus[hwnd] = target
            if action:
                log.debug("Driver control input: class=%s route=%s", name, action)
                self._click_control(session, target, action, style, local)
                return None
            if post(target, con.WM_LBUTTONDOWN, con.MK_LBUTTON, _pack_point(*local)):
                if post(target, con.WM_LBUTTONUP, 0, _pack_point(*local)):
                    return None
                # The down message was posted: do not replay a click.
                raise ControlMessageError(f"PostMessageW(WM_LBUTTONUP) GetLastError={ctypes.get_last_error()}")
            log.warning("Driver PostMessageW(WM_LBUTTONDOWN) failed: class=%s GetLastError=%s",
                        name, ctypes.get_last_error())
            return self._foreground_input(session, hwnd, event, screen, reason=f"{name} 点击")

        def valid(target):
            return self._belongs(session, target) and (target == hwnd or win32gui.IsChild(hwnd, target))

        selected = session.focus.get(hwnd)
        focus = self._focused_window(hwnd)
        target = selected if valid(selected) else focus if valid(focus) else hwnd
        name = win32gui.GetClassName(target)
        if event.type == "text":
            if (controls.control_action(name, "text") == "replace-selection"
                    and win32process.GetWindowThreadProcessId(target)[1] == win32api.GetCurrentProcessId()):
                text = ctypes.create_unicode_buffer(event.text)
                # Edit controls generate EN_CHANGE after EM_REPLACESEL.
                self._send_buffer(session, target, controls.EM_REPLACESEL, text, 1)
            else:
                for (code,) in struct.iter_unpack("<H", event.text.encode("utf-16-le")):
                    if not post(target, con.WM_CHAR, code, 1):
                        raise ControlMessageError(f"PostMessageW(WM_CHAR) GetLastError={ctypes.get_last_error()}")
        elif name.lower() == "combobox" and event.key in ("ArrowDown", "ArrowUp", "Home", "End", "Enter", "Escape"):
            opened = send_control(target, 0x0157)  # CB_GETDROPPEDSTATE
            if event.key in ("Enter", "Escape") and opened:
                send_control(target, controls.CB_SHOWDROPDOWN, 0)
                return None
            if event.key not in ("Enter", "Escape"):
                count = send_control(target, 0x0146)  # CB_GETCOUNT
                current = send_control(target, 0x0147)  # CB_GETCURSEL
                if count <= 0:
                    return None
                indices = {"ArrowDown": current + 1, "ArrowUp": current - 1, "Home": 0, "End": count - 1}
                index = min(count - 1, max(0, indices[event.key]))
                if index != current:
                    if send_control(target, controls.CB_SETCURSEL, index) < 0:
                        raise ControlMessageError("CB_SETCURSEL 拒绝了所选条目")
                    self._command(session, target, controls.CBN_SELCHANGE)
                return None
            session.focus.pop(hwnd, None)
            return self._dialog_key(session, hwnd, event)
        elif event.key == "Tab" and win32gui.GetClassName(hwnd) == "#32770":
            if valid(selected) and selected != hwnd:
                send_control(hwnd, 0x0028, selected, 1)  # WM_NEXTDLGCTL: establish starting focus.
            send_control(hwnd, 0x0028)  # Move to next tab stop.
            session.focus.pop(hwnd, None)
        elif event.key in ("Enter", "Escape") and win32gui.GetClassName(hwnd) == "#32770":
            return self._dialog_key(session, hwnd, event)
        else:
            key = KEY_CODES[event.key]
            if not post(target, con.WM_KEYDOWN, key, 1):
                log.warning("Driver PostMessageW(WM_KEYDOWN) failed: class=%s GetLastError=%s",
                            name, ctypes.get_last_error())
                return self._foreground_input(session, hwnd, event, reason=f"{name} 按键")
            if not post(target, con.WM_KEYUP, key, ctypes.c_int32(0xC0000001).value):
                raise ControlMessageError(f"PostMessageW(WM_KEYUP) GetLastError={ctypes.get_last_error()}")
        return None

    def _dialog_key(self, session, hwnd, event):
        default = send_control(hwnd, con.WM_USER) if event.key == "Enter" else 0  # DM_GETDEFID
        identifier = (default & 0xffff or 1) if event.key == "Enter" else 2
        button = USER.GetDlgItem(hwnd, identifier)
        if self._belongs(session, button) and win32gui.IsChild(hwnd, button) and win32gui.IsWindowEnabled(button):
            self._command(session, button, 0)
        elif event.key == "Escape":
            send_control(hwnd, con.WM_CLOSE)
        else:
            return self._foreground_input(session, hwnd, event, reason="驱动窗口默认按钮")
        return None

    def close_external(self, session, frame):
        item = next((item for item in self._related(session)
                     if item.external and item.window.identity == frame.identity), None)
        if item is None or self._identity(frame.handle) != frame.identity:
            return "外部窗口已关闭或已不属于此会话。"
        if not post(frame.handle, con.WM_CLOSE):
            return f"Windows 未能关闭外部窗口（错误 {ctypes.get_last_error()}）。"
        return None

    def close_popup(self, session):
        item = close_target(self._related(session), popup_only=True)
        if item is None:
            return "没有可关闭的驱动弹窗。"
        return self._close_one(session, item)

    def cancel(self, session):
        item = close_target(self._related(session))
        if item:
            notice = self._close_one(session, item)
            if notice:
                log.debug("Cannot close driver session window: %s", notice)

    def _close_one(self, session, item):
        hwnd = item.window.handle
        if self._identity(hwnd) != item.window.identity:
            return "弹窗已关闭，请等画面刷新。"
        if session.cancel_window != hwnd:
            session.cancel_window, session.cancel_attempt = hwnd, 0
        attempt = session.cancel_attempt
        session.cancel_attempt += 1
        message, wparam, lparam = con.WM_CLOSE, 0, 0
        if attempt != 1:
            ids = (2, 7, 1) if attempt >= 2 and item.popup else (2,)
            for identifier in ids:
                control = USER.GetDlgItem(hwnd, identifier)
                if (control and self._belongs(session, control) and win32gui.IsChild(hwnd, control)
                        and win32gui.IsWindowEnabled(control)):
                    message, wparam, lparam = con.WM_COMMAND, identifier, control
                    break
        if (message == con.WM_CLOSE and attempt >= 2 and not item.popup
                and item.window.kind == "#32770" and item.window.pid == win32api.GetCurrentProcessId()):
            message, wparam = 0x0471, 5  # PSM_PRESSBUTTON, PSBTN_CANCEL
        if not post(hwnd, message, wparam, lparam):
            return f"Windows 未能关闭驱动弹窗（错误 {ctypes.get_last_error()}）。"
        return None


def log_capture_failure():
    log.debug("Cannot capture print driver window", exc_info=True)
