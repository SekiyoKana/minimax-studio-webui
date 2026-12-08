"""LAN & Tailscale peer address resolution, validation, and UDP auto-discovery."""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Callable
from urllib.parse import urlsplit, urlunsplit

logger = logging.getLogger("minimax_h3.peering")

CGNAT_NETWORK = ipaddress.ip_network("100.64.0.0/10")
DISCOVERY_PORT = int(os.getenv("H3_DISCOVERY_PORT", "38194"))
DISCOVERY_MAGIC = "minimax-h3-studio"
VIRTUAL_IFACE_PREFIXES = (
    "docker",
    "br-",
    "veth",
    "virbr",
    "vmnet",
    "vboxnet",
    "cni",
    "flannel",
    "cali",
    "kube",
)


def is_tailscale_address(value: str) -> bool:
    try:
        address = ipaddress.ip_address(value.split("%", 1)[0])
    except ValueError:
        return False
    return address.version == 4 and address in CGNAT_NETWORK


def is_private_address(value: str) -> bool:
    try:
        address = ipaddress.ip_address(value.split("%", 1)[0])
    except ValueError:
        return False
    return bool(
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address in CGNAT_NETWORK
    )


def is_usable_advertised_ipv4(value: str) -> bool:
    try:
        address = ipaddress.ip_address(value.split("%", 1)[0])
    except ValueError:
        return False
    if address.version != 4:
        return False
    if address.is_loopback or address.is_link_local or address.is_multicast or address.is_unspecified:
        return False
    return bool(address.is_private or address in CGNAT_NETWORK)


def is_loopback_client(value: str | None) -> bool:
    if not value:
        return False
    try:
        return ipaddress.ip_address(value.split("%", 1)[0]).is_loopback
    except ValueError:
        return value == "localhost"


def is_private_or_tailscale_client(value: str | None) -> bool:
    if not value:
        return False
    return is_loopback_client(value) or is_private_address(value)


def normalize_peer_url(value: str) -> str:
    raw = value.strip().rstrip("/")
    parsed = urlsplit(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("互联地址必须是有效的 HTTP(S) 地址")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("互联地址不能包含账号、查询参数或片段")
    if parsed.path not in {"", "/"}:
        raise ValueError("互联地址只能包含主机和端口")

    hostname = parsed.hostname.strip()
    # Direct IP literal check first (fast, no DNS block)
    try:
        literal = ipaddress.ip_address(hostname.split("%", 1)[0])
    except ValueError:
        literal = None

    if literal is not None:
        if not is_private_address(str(literal)):
            raise ValueError("互联地址必须指向局域网、回环或 Tailscale 地址")
        return urlunsplit((parsed.scheme, parsed.netloc, "", "", ""))

    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
        addresses = {item[4][0] for item in infos}
    except OSError as exc:
        raise ValueError("互联地址无法解析") from exc

    # Dual-stack LAN / mDNS (.local) / Tailscale MagicDNS hostnames may resolve to both
    # a private IPv4 (192.168.x.x / 100.x.y.z) and an ISP public IPv6 GUA.
    # Require all IPv4 records (if any) to be private/Tailscale, and at least one private record overall.
    ipv4_addrs = [a for a in addresses if ":" not in a]
    if not addresses or not any(is_private_address(a) for a in addresses):
        raise ValueError("互联地址必须指向局域网、回环或 Tailscale 地址")
    if ipv4_addrs and any(not is_private_address(a) for a in ipv4_addrs):
        raise ValueError("互联地址必须指向局域网、回环或 Tailscale 地址")
    return urlunsplit((parsed.scheme, parsed.netloc, "", "", ""))


def _udp_route_local_ip(target_host: str, target_port: int = 80) -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect((target_host, target_port))
            ip = probe.getsockname()[0]
            if is_usable_advertised_ipv4(ip):
                return ip
    except OSError:
        pass
    return ""


def _enumerate_system_ipv4s() -> list[tuple[str, str]]:
    """Return (interface_name, ipv4) pairs across macOS, Linux, and Windows using stdlib/OS tools."""
    results: list[tuple[str, str]] = []
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        if sys.platform == "darwin":
            ifconfig = shutil.which("ifconfig") or "/sbin/ifconfig"
            if os.path.exists(ifconfig):
                out = subprocess.check_output(
                    [ifconfig], text=True, stderr=subprocess.DEVNULL, timeout=3
                )
                current_iface = ""
                for line in out.splitlines():
                    if line and not line[0].isspace() and ":" in line:
                        current_iface = line.split(":", 1)[0].strip()
                    elif "inet " in line:
                        match = re.search(r"\binet\s+(\d+\.\d+\.\d+\.\d+)\b", line)
                        if match:
                            results.append((current_iface, match.group(1)))
        elif os.name != "nt":
            ip_bin = shutil.which("ip") or "/sbin/ip"
            if os.path.exists(ip_bin):
                out = subprocess.check_output(
                    [ip_bin, "-4", "-o", "addr", "show"],
                    text=True,
                    stderr=subprocess.DEVNULL,
                    timeout=3,
                )
                for line in out.splitlines():
                    match = re.search(r"^\d+:\s+([^\s:@]+).*?\binet\s+(\d+\.\d+\.\d+\.\d+)/", line)
                    if match:
                        results.append((match.group(1), match.group(2)))
        else:
            out = subprocess.check_output(
                ["ipconfig"],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=3,
                creationflags=flags,
                errors="ignore",
            )
            current_iface = "eth"
            for line in out.splitlines():
                if line and not line.startswith(" ") and line.strip().endswith(":"):
                    current_iface = line.strip().rstrip(":").lower()
                match = re.search(r"IPv4[^:]*:\s*(\d+\.\d+\.\d+\.\d+)", line, re.IGNORECASE)
                if match:
                    results.append((current_iface, match.group(1)))
    except Exception:
        pass

    try:
        for item in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            results.append(("host", item[4][0]))
    except OSError:
        pass
    return results


def _tailscale_cli_info() -> tuple[list[str], list[str], str]:
    """Return (self_tailscale_ips, online_peer_tailscale_ips, magic_dns_name) if tailscale CLI exists."""
    candidates = [
        shutil.which("tailscale"),
        "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
        r"C:\Program Files\Tailscale\tailscale.exe",
    ]
    ts_bin = next((c for c in candidates if c and os.path.isfile(c)), None)
    if not ts_bin:
        return [], [], ""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        raw = subprocess.check_output(
            [ts_bin, "status", "--json"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=2.5,
            creationflags=flags,
        )
        data = json.loads(raw)
    except Exception:
        return [], [], ""

    if str(data.get("BackendState") or "") != "Running":
        return [], [], ""
    self_node = data.get("Self") or {}
    self_ips = [
        str(ip)
        for ip in (self_node.get("TailscaleIPs") or [])
        if is_tailscale_address(str(ip))
    ]
    dns_name = str(self_node.get("DNSName") or "").strip().rstrip(".")
    peer_ips: list[str] = []
    for peer_obj in (data.get("Peer") or {}).values():
        if not isinstance(peer_obj, dict) or not peer_obj.get("Online"):
            continue
        for ip in peer_obj.get("TailscaleIPs") or []:
            if is_tailscale_address(str(ip)):
                peer_ips.append(str(ip))
    return self_ips, peer_ips, dns_name


def discover_network_endpoints(port: int) -> dict[str, Any]:
    configured = os.getenv("H3_PEER_URL", "").strip()
    if configured:
        norm = normalize_peer_url(configured)
        return {
            "addresses": [norm],
            "lan_addresses": [norm],
            "tailscale_addresses": [],
            "tailnet_peer_ips": [],
            "magic_dns_url": "",
        }

    primary_lan = _udp_route_local_ip("8.8.8.8", 80) or _udp_route_local_ip("192.168.1.1", 80)
    routed_ts = _udp_route_local_ip("100.100.100.100", 80)
    ts_self_ips, ts_peer_ips, magic_dns = _tailscale_cli_info()

    lan_ips: list[str] = []
    ts_ips: list[str] = []

    def add_ip(ip: str, iface: str = "") -> None:
        if not is_usable_advertised_ipv4(ip):
            return
        iface_low = (iface or "").lower()
        if any(iface_low.startswith(prefix) for prefix in VIRTUAL_IFACE_PREFIXES):
            return
        if is_tailscale_address(ip):
            if ip not in ts_ips:
                ts_ips.append(ip)
        else:
            if ip not in lan_ips:
                lan_ips.append(ip)

    if primary_lan:
        add_ip(primary_lan)
    if routed_ts:
        add_ip(routed_ts, "tailscale")
    for ip in ts_self_ips:
        add_ip(ip, "tailscale")
    for iface, ip in _enumerate_system_ipv4s():
        add_ip(ip, iface)

    lan_urls = [f"http://{ip}:{port}" for ip in lan_ips]
    ts_urls = [f"http://{ip}:{port}" for ip in ts_ips]
    magic_url = f"http://{magic_dns}:{port}" if magic_dns else ""
    combined = [*lan_urls, *ts_urls]
    if not combined:
        combined = [f"http://127.0.0.1:{port}"]
    return {
        "addresses": combined,
        "lan_addresses": lan_urls,
        "tailscale_addresses": ts_urls,
        "tailnet_peer_ips": ts_peer_ips,
        "magic_dns_url": magic_url,
    }


def local_peer_addresses(port: int) -> list[str]:
    return discover_network_endpoints(port)["addresses"]


def routable_local_url_for_peer(remote_url: str, local_port: int) -> str:
    """Return the exact local URL on the interface that routes toward `remote_url`."""
    configured = os.getenv("H3_PEER_URL", "").strip()
    if configured:
        return normalize_peer_url(configured)
    parsed = urlsplit(remote_url)
    host = (parsed.hostname or "").strip()
    remote_port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if host:
        try:
            infos = socket.getaddrinfo(host, remote_port, socket.AF_INET, socket.SOCK_DGRAM)
            if infos:
                target_ip = infos[0][4][0]
                if ipaddress.ip_address(target_ip).is_loopback:
                    return f"http://127.0.0.1:{local_port}"
                local_ip = _udp_route_local_ip(target_ip, remote_port)
                if local_ip:
                    return f"http://{local_ip}:{local_port}"
        except OSError:
            pass
    return local_peer_addresses(local_port)[0]


class PairingRateLimiter:
    """Per-IP sliding window rate limiter & one-time code replay guard for pairing."""

    def __init__(self, max_failures: int = 6, window_seconds: float = 60.0):
        self.max_failures = max_failures
        self.window_seconds = window_seconds
        self._lock = threading.Lock()
        self._failures: dict[str, list[float]] = {}
        self._consumed_codes: dict[str, float] = {}

    def check_allowed(self, client_ip: str) -> bool:
        now = time.monotonic()
        with self._lock:
            entries = [t for t in self._failures.get(client_ip, []) if now - t < self.window_seconds]
            self._failures[client_ip] = entries
            return len(entries) < self.max_failures

    def record_failure(self, client_ip: str) -> None:
        now = time.monotonic()
        with self._lock:
            entries = [t for t in self._failures.get(client_ip, []) if now - t < self.window_seconds]
            entries.append(now)
            self._failures[client_ip] = entries

    def clear_failures(self, client_ip: str) -> None:
        with self._lock:
            self._failures.pop(client_ip, None)

    def try_consume_code(self, code: str, ttl: float = 65.0) -> bool:
        now = time.monotonic()
        with self._lock:
            self._consumed_codes = {k: exp for k, exp in self._consumed_codes.items() if exp > now}
            if code in self._consumed_codes:
                return False
            self._consumed_codes[code] = now + ttl
            return True


class PeeringDiscoveryService:
    """UDP LAN broadcast responder + Tailscale unicast beacon + nearby peer cache."""

    def __init__(
        self,
        *,
        http_port: int,
        status_provider: Callable[[], dict[str, Any]],
        discovery_port: int = DISCOVERY_PORT,
    ):
        self.http_port = http_port
        self._status_provider = status_provider
        self.discovery_port = discovery_port
        self._lock = threading.Lock()
        self._nearby: dict[str, dict[str, Any]] = {}
        self._stop = threading.Event()
        self._sock: socket.socket | None = None
        self._listener_thread: threading.Thread | None = None
        self._beacon_thread: threading.Thread | None = None

    def start(self) -> None:
        if os.getenv("H3_DISABLE_UDP_DISCOVERY", "0") == "1":
            return
        with self._lock:
            if self._listener_thread and self._listener_thread.is_alive():
                return
            self._stop.clear()
            try:
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                if hasattr(socket, "SO_REUSEPORT"):
                    try:
                        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                    except OSError:
                        pass
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                sock.settimeout(1.0)
                sock.bind(("0.0.0.0", self.discovery_port))
                self._sock = sock
            except OSError as exc:
                logger.debug("UDP discovery bind skipped on port %s: %s", self.discovery_port, exc)
                return

            self._listener_thread = threading.Thread(
                target=self._listen_loop, name="h3-udp-discovery", daemon=True
            )
            self._beacon_thread = threading.Thread(
                target=self._beacon_loop, name="h3-udp-beacon", daemon=True
            )
            self._listener_thread.start()
            self._beacon_thread.start()

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            sock = self._sock
            self._sock = None
        if sock:
            try:
                sock.close()
            except OSError:
                pass

    def _announcement_bytes(self) -> tuple[bool, bytes, dict[str, Any]]:
        info = self._status_provider()
        if not info.get("sharing_enabled"):
            return False, b"", {}
        endpoints = discover_network_endpoints(self.http_port)
        payload = {
            "type": "announce",
            "service": DISCOVERY_MAGIC,
            "device_id": info.get("device_id", ""),
            "machine_name": info.get("machine_name", "H3 Studio"),
            "port": self.http_port,
            "sharing_enabled": True,
            "addresses": endpoints["addresses"],
            "lan_addresses": endpoints["lan_addresses"],
            "tailscale_addresses": endpoints["tailscale_addresses"],
            "version": info.get("version", "1.0.0"),
        }
        return True, json.dumps(payload, ensure_ascii=False).encode("utf-8"), endpoints

    def _listen_loop(self) -> None:
        while not self._stop.is_set():
            sock = self._sock
            if sock is None:
                break
            try:
                raw, addr = sock.recvfrom(4096)
            except TimeoutError:
                continue
            except OSError:
                break
            sender_ip = addr[0]
            if not is_private_address(sender_ip):
                continue
            try:
                msg = json.loads(raw.decode("utf-8", errors="ignore"))
            except json.JSONDecodeError:
                continue
            if not isinstance(msg, dict):
                continue

            if msg.get("discover") in {"h3-studio", DISCOVERY_MAGIC}:
                enabled, packet, _ = self._announcement_bytes()
                if enabled and packet:
                    try:
                        sock.sendto(packet, addr)
                    except OSError:
                        pass
            elif msg.get("type") == "announce" and msg.get("service") == DISCOVERY_MAGIC:
                self._record_nearby(msg, sender_ip)

    def _record_nearby(self, msg: dict[str, Any], sender_ip: str) -> None:
        own = self._status_provider()
        dev_id = str(msg.get("device_id") or "").strip()
        if not dev_id or dev_id == str(own.get("device_id") or ""):
            return
        if not msg.get("sharing_enabled"):
            return
        port = int(msg.get("port") or self.http_port)
        sender_url = f"http://{sender_ip}:{port}"
        addrs = [str(u) for u in (msg.get("addresses") or []) if isinstance(u, str)]
        if sender_url not in addrs and is_usable_advertised_ipv4(sender_ip):
            addrs.insert(0, sender_url)
        elif sender_url in addrs:
            addrs.remove(sender_url)
            addrs.insert(0, sender_url)
        entry = {
            "device_id": dev_id,
            "machine_name": str(msg.get("machine_name") or "H3 Studio")[:80],
            "address": addrs[0] if addrs else sender_url,
            "addresses": addrs,
            "lan_addresses": list(msg.get("lan_addresses") or []),
            "tailscale_addresses": list(msg.get("tailscale_addresses") or []),
            "via_tailscale": is_tailscale_address(sender_ip),
            "seen_at": time.monotonic(),
        }
        with self._lock:
            self._nearby[dev_id] = entry

    def _beacon_loop(self) -> None:
        while not self._stop.is_set():
            sock = self._sock
            if sock is not None:
                try:
                    enabled, packet, endpoints = self._announcement_bytes()
                    if enabled and packet:
                        targets: set[str] = {"255.255.255.255"}
                        for url in endpoints.get("lan_addresses") or []:
                            host = urlsplit(url).hostname or ""
                            parts = host.split(".")
                            if len(parts) == 4:
                                targets.add(f"{parts[0]}.{parts[1]}.{parts[2]}.255")
                        for ts_peer in endpoints.get("tailnet_peer_ips") or []:
                            targets.add(ts_peer)
                        for host in targets:
                            try:
                                sock.sendto(packet, (host, self.discovery_port))
                            except OSError:
                                pass
                except Exception:
                    pass
            self._stop.wait(5.0)

    def probe_now(self) -> None:
        sock = self._sock
        if sock is None:
            return
        probe = json.dumps({"discover": DISCOVERY_MAGIC}).encode("utf-8")
        endpoints = discover_network_endpoints(self.http_port)
        targets: set[str] = {"255.255.255.255"}
        for url in endpoints.get("lan_addresses") or []:
            host = urlsplit(url).hostname or ""
            parts = host.split(".")
            if len(parts) == 4:
                targets.add(f"{parts[0]}.{parts[1]}.{parts[2]}.255")
        for ts_peer in endpoints.get("tailnet_peer_ips") or []:
            targets.add(ts_peer)
        for host in targets:
            try:
                sock.sendto(probe, (host, self.discovery_port))
            except OSError:
                pass

    def nearby_peers(self, max_age: float = 25.0) -> list[dict[str, Any]]:
        now = time.monotonic()
        with self._lock:
            self._nearby = {
                k: v for k, v in self._nearby.items() if (now - float(v.get("seen_at") or 0)) <= max_age
            }
            items = []
            for entry in self._nearby.values():
                cleaned = dict(entry)
                cleaned.pop("seen_at", None)
                items.append(cleaned)
        return sorted(items, key=lambda item: (item.get("via_tailscale", False), item.get("machine_name", "")))
