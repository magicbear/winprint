import ctypes as ct
import ipaddress
import logging
import os
import select
import socket
import struct
import sys
from pathlib import Path
from threading import Event, Thread

from .printer import keyword

log = logging.getLogger(__name__)
TYPE = "_ipp._tcp.local."
SUBTYPES = ("_universal", "_print")


def local_address(config):
    if config.ipp_address and config.ipp_address != "0.0.0.0":
        return config.ipp_address
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect(("192.0.2.1", 9))
        return probe.getsockname()[0]


def _label(text, size):
    return text.encode("utf-8")[:size].decode("utf-8", errors="ignore")


def instance_name(printer, suffix):
    name = "".join(ch for ch in printer.name.replace(".", "·") if ch.isprintable())
    suffix = "".join(ch for ch in suffix.replace(".", "·") if ch.isprintable())
    if len((name + suffix).encode()) <= 63:
        return name + suffix
    # Keep distinct names when Windows display names share a long prefix.
    ending = "-" + printer.uuid.hex[:8] + _label(suffix, 20)
    return _label(name, 63 - len(ending.encode())) + ending


def properties(printer, config, address):
    color, duplex = printer.caps["color"], printer.caps["duplex"]
    max_width = max(min(p["width_mm"], p["height_mm"]) for p in printer.papers.values())
    max_length = max(max(p["width_mm"], p["height_mm"]) for p in printer.papers.values())
    if bounds := printer.caps.get("custom_size_range_mm"):
        max_width = max(max_width, bounds[1][0])
    if max_width > 457.2 or max_length > 609.6:
        papermax = ">isoC-A2"
    elif max_width > 330.2 or max_length > 482.6:
        papermax = "isoC-A2"
    elif max_width > 228.6 or max_length > 355.6:
        papermax = "tabloid-A3"
    elif max_length >= 297:
        papermax = "legal-A4"
    else:
        papermax = "<legal-A4"
    return {
        "txtvers": "1", "qtotal": "1", "rp": printer.path.lstrip("/"),
        "ty": _label(printer.name, 200), "adminurl": f"http://{config.advertise_host or address}:{config.port}/",
        "note": _label(printer.info["location"], 230), "product": "(" + _label(printer.name, 200) + ")",
        "pdl": ",".join(printer.formats), "URF": ",".join(printer.urf),
        "Color": "T" if color else "F", "Duplex": "T" if duplex else "F",
        "kind": "document,photo" if color else "document", "PaperMax": papermax,
        "priority": "0" if printer.info["default"] else "10", "UUID": str(printer.uuid),
        "PaperCustom": "T" if printer.caps.get("custom_size_range_mm") else "F",
    }


def txt_bytes(properties):
    result = bytearray()
    for key, value in properties.items():
        text = key.encode() + b"=" + value.encode()
        if len(text) > 255:
            raise ValueError("DNS-SD TXT entry exceeds 255 bytes")
        result.extend(bytes([len(text)]) + text)
    return bytes(result)


def _bonjour_library():
    override = os.getenv("WINPRINT_BONJOUR_DLL")
    if override:
        # Explicit DLL paths are operator configuration, never request input.
        try:
            return ct.WinDLL(str(Path(override).resolve()))
        except OSError:
            log.warning("Cannot load configured DNS-SD library; trying standard paths", exc_info=True)
    root = Path(os.getenv("SystemRoot") or r"C:\Windows")
    program_dirs = tuple(dict.fromkeys(filter(None, (
        os.getenv("ProgramW6432"), os.getenv("ProgramFiles"), os.getenv("ProgramFiles(x86)"),
    ))))
    candidates = [root / "System32" / "dnssd.dll"]
    candidates.extend(Path(base) / "Bonjour" / "dnssd.dll" for base in program_dirs)
    candidates.extend(Path(base) / "Audinate" / "Shared Files" / "dnssd.dll" for base in program_dirs)
    for candidate in candidates:
        if not candidate.is_file():
            continue
        try:
            return ct.WinDLL(str(candidate))
        except OSError:
            log.warning("Cannot load DNS-SD library %s", candidate, exc_info=True)
    return None


def _srv_host(address):
    label = keyword(socket.gethostname())[:30] or "host"
    return f"winprint-{label}-{address.replace('.', '-')}.local."


def _interface_index(address):
    # GetIpAddrTable: count followed by fixed-size MIB_IPADDRROW entries.
    size = ct.c_uint32()
    table = ct.WinDLL("iphlpapi.dll").GetIpAddrTable
    table.argtypes = [ct.c_void_p, ct.POINTER(ct.c_uint32), ct.c_int]
    table.restype = ct.c_uint32
    if table(None, ct.byref(size), 0) != 122:
        raise RuntimeError("Cannot query Windows IPv4 interface table")
    buf = ct.create_string_buffer(size.value)
    if table(buf, ct.byref(size), 0) != 0:
        raise RuntimeError("Cannot read Windows IPv4 interface table")
    packed = ipaddress.IPv4Address(address).packed
    count = struct.unpack_from("<I", buf, 0)[0]
    for offset in range(4, 4 + count * 24, 24):
        if buf[offset:offset + 4] == packed:
            return struct.unpack_from("<I", buf, offset + 4)[0]
    raise RuntimeError(f"IPv4 address {address} is not assigned to a Windows interface")


def _advertise_bonjour(dll, printers, config, address, stop):
    callback_type = ct.WINFUNCTYPE(None, ct.c_void_p, ct.c_uint32, ct.c_int32,
                                  ct.c_char_p, ct.c_char_p, ct.c_char_p, ct.c_void_p)
    record_callback_type = ct.WINFUNCTYPE(None, ct.c_void_p, ct.c_void_p, ct.c_uint32,
                                         ct.c_int32, ct.c_void_p)
    dll.DNSServiceCreateConnection.argtypes = [ct.POINTER(ct.c_void_p)]
    dll.DNSServiceCreateConnection.restype = ct.c_int32
    dll.DNSServiceRegisterRecord.argtypes = [
        ct.c_void_p, ct.POINTER(ct.c_void_p), ct.c_uint32, ct.c_uint32, ct.c_char_p,
        ct.c_uint16, ct.c_uint16, ct.c_uint16, ct.c_void_p, ct.c_uint32,
        record_callback_type, ct.c_void_p,
    ]
    dll.DNSServiceRegisterRecord.restype = ct.c_int32
    dll.DNSServiceRegister.argtypes = [
        ct.POINTER(ct.c_void_p), ct.c_uint32, ct.c_uint32,
        ct.c_char_p, ct.c_char_p, ct.c_char_p, ct.c_char_p, ct.c_uint16,
        ct.c_uint16, ct.c_void_p, callback_type, ct.c_void_p,
    ]
    dll.DNSServiceRegister.restype = ct.c_int32
    dll.DNSServiceRefSockFD.argtypes = [ct.c_void_p]
    dll.DNSServiceRefSockFD.restype = ct.c_size_t  # WinSock SOCKET is pointer-sized.
    dll.DNSServiceProcessResult.argtypes = [ct.c_void_p]
    dll.DNSServiceProcessResult.restype = ct.c_int32
    dll.DNSServiceRefDeallocate.argtypes = [ct.c_void_p]
    dll.DNSServiceRefDeallocate.restype = None

    @callback_type
    def registered(ref, flags, error, name, regtype, domain, context):
        if error:
            log.error("Bonjour registration callback failed: %s", error)
        else:
            log.info("Bonjour registered %s", name.decode("utf-8", "replace"))

    address_errors = []

    @record_callback_type
    def registered_address(ref, record, flags, error, context):
        if error:
            address_errors.append(error)

    index = _interface_index(address)
    host = _srv_host(address).encode("ascii")
    refs = {}
    address_ref = ct.c_void_p()
    result = dll.DNSServiceCreateConnection(ct.byref(address_ref))
    if result:
        raise RuntimeError(f"DNSServiceCreateConnection failed: {result}")
    try:
        record = ct.c_void_p()
        packed_ip = ct.create_string_buffer(socket.inet_aton(address))
        # kDNSServiceFlagsUnique, DNS TYPE A, CLASS IN.
        result = dll.DNSServiceRegisterRecord(address_ref, ct.byref(record), 0x20, index,
                                              host, 1, 1, 4, packed_ip, 120, registered_address, None)
        fd = dll.DNSServiceRefSockFD(address_ref)
        if result or fd in (0xffffffff, ct.c_size_t(-1).value):
            raise RuntimeError(f"Native DNS-SD A registration failed: {result}")
        for printer in printers:
            if stop.is_set():
                return
            ref = ct.c_void_p()
            txt = txt_bytes(properties(printer, config, address))
            result = dll.DNSServiceRegister(
                ct.byref(ref), 0, index, instance_name(printer, config.ipp_suffix).encode(),
                (b"_ipp._tcp,_universal,_print" if "image/urf" in printer.formats else b"_ipp._tcp,_print"),
                b"local.", host, socket.htons(config.ipp_port),
                len(txt), ct.cast(ct.c_char_p(txt), ct.c_void_p), registered, None,
            )
            if result == 0:
                fd = dll.DNSServiceRefSockFD(ref)
                if fd not in (0xffffffff, ct.c_size_t(-1).value):
                    refs[fd] = ref
                else:
                    dll.DNSServiceRefDeallocate(ref)
                    log.error("Bonjour returned an invalid socket for %s", printer.name)
            else:
                log.error("DNSServiceRegister failed for %s: %s", printer.name, result)
        if not refs and not stop.is_set():
            raise RuntimeError("No native DNS-SD service registered")
        address_fd = dll.DNSServiceRefSockFD(address_ref)
        while refs and not stop.is_set():
            ready, _, _ = select.select([address_fd, *refs], [], [], 0.5)
            for fd in ready:
                if fd == address_fd:
                    result = dll.DNSServiceProcessResult(address_ref)
                    if result or address_errors:
                        raise RuntimeError(f"Native DNS-SD A registration failed: {result or address_errors[0]}")
                    continue
                result = dll.DNSServiceProcessResult(refs[fd])
                if result:
                    log.error("DNSServiceProcessResult failed: %s", result)
                    dll.DNSServiceRefDeallocate(refs.pop(fd))
        if not stop.is_set():
            raise RuntimeError("All native DNS-SD registrations stopped")
    finally:
        for ref in refs.values():
            dll.DNSServiceRefDeallocate(ref)
        dll.DNSServiceRefDeallocate(address_ref)


def _advertise_zeroconf(printers, config, address, stop):
    from zeroconf import IPVersion, ServiceInfo, Zeroconf

    types = [TYPE] + [f"{subtype}._sub.{TYPE}" for subtype in SUBTYPES]
    server = _srv_host(address)
    responders = []
    try:
        # Each registry keys entries by service instance name, so registering
        # all types in one registry would replace the canonical registration.
        for service_type in types:
            if stop.is_set():
                return
            responder = Zeroconf(interfaces=[address], ip_version=IPVersion.V4Only)
            responders.append(responder)
            for printer in printers:
                if stop.is_set():
                    return
                if service_type.startswith("_universal.") and "image/urf" not in printer.formats:
                    continue
                info = ServiceInfo(
                    service_type, instance_name(printer, config.ipp_suffix) + "." + TYPE,
                    addresses=[socket.inet_aton(address)], port=config.ipp_port,
                    properties=properties(printer, config, address), server=server,
                )
                responder.register_service(info, cooperating_responders=True)
        stop.wait()
    finally:
        for responder in reversed(responders):
            try:
                responder.close()
            except Exception:
                log.exception("Cannot close mDNS responder")


class Discovery:
    def __init__(self, service):
        self.service = service
        self.stop = Event()
        self.thread = Thread(target=self._run, name="winprint-mdns", daemon=True)

    def start(self):
        self.thread.start()

    def close(self):
        self.stop.set()
        self.thread.join(timeout=5)

    def _run(self):
        try:
            config = self.service.config
            addresses = config.mdns_interfaces
            if addresses is None:
                addresses = (local_address(config),)
            if not addresses:
                return
            printers = {}
            candidates = self.service.printers()
            monitor = set(candidates)
            upstreams = getattr(self.service.backend, "upstreams", {})
            dll = _bonjour_library() if sys.platform == "win32" else None
            workers = []
            publication_stop = Event()
            try:
                while not self.stop.is_set():
                    added = False
                    for slug, info in candidates.items():
                        if slug not in monitor:
                            continue
                        try:
                            printer = self.service.printer(slug, info)
                        except Exception as exc:
                            log.debug("Waiting to advertise IPP queue %s: %s", info["name"], exc)
                        else:
                            previous = printers.get(slug)
                            if previous is None or type(previous) is not type(printer):
                                printers[slug] = printer
                                added = True
                            if info["name"] not in upstreams:
                                monitor.discard(slug)
                    if added:
                        publication_stop.set()
                        for worker in workers:
                            worker.join()
                        publication_stop = Event()
                        workers = [
                            Thread(target=self._publish,
                                   args=(dll, [printers[key] for key in candidates if key in printers],
                                         config, address, publication_stop),
                                   name=f"winprint-mdns-{address}", daemon=True)
                            for address in addresses
                        ]
                        for worker in workers:
                            worker.start()
                    if self.stop.wait(10 if monitor else None):
                        return
            finally:
                publication_stop.set()
                for worker in workers:
                    worker.join(timeout=3)
        except Exception:
            log.exception("IPP discovery failed; manual IPP URLs remain available")


    def _publish(self, dll, printers, config, address, stop):
        try:
            # Fail closed on a missing address, never join other interfaces.
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                probe.bind((address, 0))
            if dll is not None:
                try:
                    _advertise_bonjour(dll, printers, config, address, stop)
                    return
                except (AttributeError, OSError, RuntimeError):
                    log.warning("Native DNS-SD unusable on %s; trying zeroconf", address, exc_info=True)
            _advertise_zeroconf(printers, config, address, stop)
        except Exception:
            log.exception("IPP discovery failed on %s; manual IPP URLs remain available", address)
