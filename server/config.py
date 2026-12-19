import ipaddress
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TTL_SECONDS = 24 * 60 * 60


@dataclass(frozen=True)
class Config:
    host: str = "0.0.0.0"
    port: int = 8000
    password: str = ""
    api_token: str = ""
    upload_dir: Path = ROOT / "data"
    max_upload_mb: int = 100
    max_copies: int = 10
    backend: str = "win32" if sys.platform == "win32" else "mock"

    preferred_printer: str = "L15160"
    show_virtual_printers: bool = False
    show_ipp_aliases: bool = False
    ipp_enabled: bool = False
    ipp_port: int = 8631
    ipp_suffix: str = " (winprint-web)"
    ipp_printers: tuple[str, ...] | None = None
    ipp_address: str | None = None
    mdns_interfaces: tuple[str, ...] | None = None
    advertise_host: str | None = None
    ipp_relay_mode: str = "windows"
    ipp_upstream_verify: bool = False
    ipp_upstreams: dict[str, str] = field(default_factory=dict)

    def __post_init__(self):
        if isinstance(self.max_copies, bool) or not isinstance(self.max_copies, int) or not 1 <= self.max_copies <= 999:
            raise ValueError("WINPRINT_MAX_COPIES 必须是 1 到 999 的整数")

    @property
    def max_upload_bytes(self):
        return self.max_upload_mb * 1024 * 1024

    def public_host(self, local_address):
        if self.advertise_host:
            return self.advertise_host
        if self.ipp_address and self.ipp_address != "0.0.0.0":
            return self.ipp_address
        if self.mdns_interfaces and local_address not in self.mdns_interfaces:
            return self.mdns_interfaces[0]
        return local_address

    @classmethod
    def from_env(cls):
        enabled = os.getenv("WINPRINT_IPP_ENABLED", "0").strip().lower()
        if enabled not in ("0", "1", "false", "true", "no", "yes", "off", "on"):
            raise ValueError("WINPRINT_IPP_ENABLED 必须为布尔值")
        selection = os.getenv("WINPRINT_IPP_PRINTERS")
        allowlist = json.loads(selection) if selection else None
        if selection and (not isinstance(allowlist, list) or not all(isinstance(n, str) and n for n in allowlist)):
            raise ValueError("WINPRINT_IPP_PRINTERS 必须为打印机名称的 JSON 数组")
        upstreams = json.loads(os.getenv("WINPRINT_IPP_UPSTREAMS") or "{}")
        if not isinstance(upstreams, dict) or not all(isinstance(name, str) and name and isinstance(uri, str)
                                                      for name, uri in upstreams.items()):
            raise ValueError("WINPRINT_IPP_UPSTREAMS 必须为队列名到 IPP URI 的 JSON 对象")
        address = os.getenv("WINPRINT_IPP_ADDRESS") or None
        if address:
            addr = ipaddress.IPv4Address(address)
            if addr.is_multicast:
                raise ValueError("WINPRINT_IPP_ADDRESS 必须为本机的局域网 IPv4 地址")
            address = str(addr)
        requested = os.getenv("WINPRINT_MDNS_INTERFACES")
        interfaces = json.loads(requested) if requested is not None else None
        if requested is not None and (not isinstance(interfaces, list) or
                                      not all(isinstance(ip, str) for ip in interfaces)):
            raise ValueError("WINPRINT_MDNS_INTERFACES 必须是 IPv4 地址的 JSON 数组")
        if interfaces is not None:
            parsed = [ipaddress.IPv4Address(ip) for ip in interfaces]
            if any(ip.is_unspecified or ip.is_multicast for ip in parsed):
                raise ValueError("mDNS 接口必须是具体的 IPv4 地址")
            interfaces = tuple(dict.fromkeys(map(str, parsed)))
        elif address and address != "0.0.0.0":
            interfaces = (address,)
        if address and address != "0.0.0.0" and any(ip != address for ip in interfaces or ()):
            raise ValueError("mDNS 接口必须能连接本机 IPP 监听地址，请使用相同地址或监听 0.0.0.0")
        advertise_host = os.getenv("WINPRINT_ADVERTISE_HOST") or None
        if advertise_host and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}", advertise_host):
            raise ValueError("WINPRINT_ADVERTISE_HOST 必须是 IPv4 地址或 DNS 主机名")
        verify = os.getenv("WINPRINT_IPP_UPSTREAM_VERIFY", "0").strip().lower()
        if verify not in ("0", "1", "false", "true", "no", "yes", "off", "on"):
            raise ValueError("WINPRINT_IPP_UPSTREAM_VERIFY 必须为布尔值")
        show_virtual = os.getenv("WINPRINT_SHOW_VIRTUAL_PRINTERS", "0").strip().lower()
        if show_virtual not in ("0", "1", "false", "true", "no", "yes", "off", "on"):
            raise ValueError("WINPRINT_SHOW_VIRTUAL_PRINTERS 必须为布尔值")
        show_aliases = os.getenv("WINPRINT_SHOW_IPP_ALIASES", "0").strip().lower()
        if show_aliases not in ("0", "1", "false", "true", "no", "yes", "off", "on"):
            raise ValueError("WINPRINT_SHOW_IPP_ALIASES 必须为布尔值")
        relay = os.getenv("WINPRINT_IPP_RELAY_MODE", cls.ipp_relay_mode).strip().lower()
        if relay not in ("windows", "upstream"):
            raise ValueError("WINPRINT_IPP_RELAY_MODE 必须为 windows 或 upstream")
        try:
            max_copies = int(os.getenv("WINPRINT_MAX_COPIES", cls.max_copies))
        except ValueError as exc:
            raise ValueError("WINPRINT_MAX_COPIES 必须是 1 到 999 的整数") from exc
        config = cls(
            host=os.getenv("WINPRINT_HOST", cls.host),
            port=int(os.getenv("WINPRINT_PORT", cls.port)),
            password=os.getenv("WINPRINT_PASSWORD", ""),
            api_token=os.getenv("WINPRINT_API_TOKEN", ""),
            upload_dir=Path(os.getenv("WINPRINT_UPLOAD_DIR", cls.upload_dir)).resolve(),
            max_upload_mb=int(os.getenv("WINPRINT_MAX_UPLOAD_MB", cls.max_upload_mb)),
            max_copies=max_copies,
            backend=os.getenv("WINPRINT_BACKEND", cls.backend),
            preferred_printer=os.getenv("WINPRINT_PREFERRED_PRINTER", cls.preferred_printer),
            show_virtual_printers=show_virtual in ("1", "true", "yes", "on"),
            show_ipp_aliases=show_aliases in ("1", "true", "yes", "on"),
            ipp_enabled=enabled in ("1", "true", "yes", "on"),
            ipp_port=int(os.getenv("WINPRINT_IPP_PORT", cls.ipp_port)),
            ipp_suffix=os.getenv("WINPRINT_IPP_SUFFIX", cls.ipp_suffix),
            ipp_printers=tuple(allowlist) if allowlist is not None else None,
            ipp_address=address,
            mdns_interfaces=interfaces,
            advertise_host=advertise_host,
            ipp_upstreams=upstreams,
            ipp_relay_mode=relay,
            ipp_upstream_verify=verify in ("1", "true", "yes", "on"),
        )
        if config.max_upload_mb < 1 or not 1 <= config.port <= 65535:
            raise ValueError("上传大小或端口配置无效")
        if not 1 <= config.ipp_port <= 65535 or config.ipp_enabled and config.ipp_port == config.port:
            raise ValueError("IPP 端口必须有效且不同于 Web 端口")
        return config



def prioritize_printers(printers, preferred):
    if not preferred:
        return printers
    token = preferred.casefold()
    index = next((i for i, printer in enumerate(printers) if token in printer["name"].casefold()), None)
    if index is None:
        index = next((i for i, printer in enumerate(printers)
                      if any(token in printer.get(field, "").casefold() for field in ("driver", "model"))), None)
    if index is None:
        return printers
    return [dict(printers[i], default=i == index)
            for i in [index, *range(index), *range(index + 1, len(printers))]]
