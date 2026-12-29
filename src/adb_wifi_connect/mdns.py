import logging
import re
import socket
import threading
import time
from typing import Optional

from .adb import connected_serials, mdns_services

log = logging.getLogger(__name__)

try:
    from zeroconf import IPVersion, Zeroconf, ServiceBrowser
except ImportError:
    IPVersion = None
    Zeroconf = None
    ServiceBrowser = None

MDNS_TYPE = "_adb-tls-pairing._tcp.local."
MDNS_CONNECT_TYPE = "_adb-tls-connect._tcp.local."


def _resolve_host(server):
    """Return an IPv4 address or None if the host cannot be resolved."""
    if not server:
        return None
    try:
        return socket.gethostbyname(server)
    except OSError:
        return None


def _service_ip(info) -> Optional[str]:
    """Prefer the advertised IPv4 address: Windows may not resolve .local."""
    if IPVersion is not None:
        addresses = info.parsed_addresses(IPVersion.V4Only)
        if len(addresses):
            return addresses[0]
    return _resolve_host(info.server)


def _short_service_name(name):
    """Strip the mDNS service decoration from a service instance name:
    'adb-A1B2C3D4E5F6-xyz123._adb-tls-connect._tcp.local.' -> 'A1B2C3D4E5F6-xyz123'.
    Drop trailing DNS dots even on undecorated names."""
    base = name.split("._adb-tls", 1)[0]
    if base != name and base.startswith("adb-"):
        base = base[len("adb-"):]
    return base.rstrip(".")


def _browse(types, timeout, on_info, grace=None, zc=None, stop_event=None):
    """Browse mDNS service types until timeout, stop-signal, or grace expiry.

    on_info(service_type, info) receives each discovered service; return
    True to stop browsing immediately, False to continue, None to skip.
    With grace, stop after `grace` seconds without a new accepted service.
    Setting stop_event interrupts the poll wait and starts cancellation.
    Cancels every browser. A supplied Zeroconf instance stays caller-owned.
    Callers must check `Zeroconf is None` themselves.
    """
    lock = threading.Lock()
    seen = set()
    deadline = time.monotonic() + timeout
    state = {"stopped": False, "until": deadline}

    class Listener:
        def add_service(self, zc, type, name):
            info = zc.get_service_info(type, name)
            if not info:
                return
            stop = on_info(type, info)
            with lock:
                if stop:
                    state["stopped"] = True
                elif grace is not None and stop is not None and (type, name) not in seen:
                    seen.add((type, name))
                    state["until"] = min(deadline, time.monotonic() + grace)

        def remove_service(self, zc, type, name):
            pass

        def update_service(self, zc, type, name):
            pass

    owns_zc = zc is None
    if owns_zc:
        zc = Zeroconf()
    listener = Listener()
    browsers = []
    try:
        for svc_type in types:
            browsers.append(ServiceBrowser(zc, svc_type, listener))
        while True:
            with lock:
                remaining = state["until"] - time.monotonic()
                if state["stopped"] or remaining <= 0:
                    break
            interval = min(0.5, remaining)
            if stop_event is None:
                time.sleep(interval)
            elif stop_event.wait(interval):
                break
    finally:
        for browser in browsers:
            browser.cancel()
        if owns_zc:
            zc.close()


def discover_pairing_service(timeout=30, announce=None):
    """
    Listen for phone's mDNS pairing service.
    Returns (ip, port) if found, None on timeout.
    announce: the user-facing window to print (the browse itself may run
    slightly longer; defaults to timeout).
    """
    if Zeroconf is None:
        print("[zeroconf not installed — QR mode unavailable]")
        print("[Install: pip install zeroconf]")
        return None

    shown = announce if announce is not None else timeout
    print(f"  Listening for pairing service (timeout {shown}s)...")

    result = [None]

    def on_info(service_type, info):
        ip = _service_ip(info)
        if not ip:
            return False
        result[0] = (ip, info.port)
        return True

    _browse([MDNS_TYPE], timeout, on_info)

    return result[0]


def discover_connection_port(timeout=10, *, ip=None):
    """
    Discover the ADB connection port via mDNS after pairing.
    Uses zeroconf to find the _adb-tls-connect service.
    Returns (ip, port) for the requested IP (or any IP when omitted),
    or (None, None) if not found.
    """
    if Zeroconf is None:
        return None, None

    result = [None, None]

    def on_info(service_type, info):
        address = _service_ip(info)
        if not address or (ip is not None and address != ip):
            return False
        result[0] = address
        result[1] = info.port
        return True

    _browse([MDNS_CONNECT_TYPE], timeout, on_info)

    return result[0], result[1]


_MDNS_SUFFIX = "._adb-tls-connect._tcp"
_IPV4 = re.compile(r"^\d{1,3}(\.\d{1,3}){3}$")


def _network_serial(serial):
    """("ip", ip, port) for an ip:port serial with a dotted-IPv4 host,
    ("mdns", short, None) for an mDNS-form serial, else None (USB,
    emulator, anything without a network identity)."""
    if serial.startswith("adb-") and serial.endswith(_MDNS_SUFFIX):
        return ("mdns", serial[len("adb-"):-len(_MDNS_SUFFIX)], None)
    host, sep, port = serial.rpartition(":")
    if sep and _IPV4.match(host) and port.isdigit():
        return ("ip", host, int(port))
    return None


def merge_connected(records, serials, services):
    """Attach live adb serials to discovery records and add phones adb has
    connected that mDNS missed. Pure: no I/O, never raises on odd input.

    Returns 7-tuples (ip, short_name, is_connected, is_paired,
    connect_port, identity, serials): slot 6 holds the phone's live
    serials, ip:port forms first, then the mDNS form. Unmatched network
    serials are grouped by IP (an mDNS serial's IP comes from `services`
    by short name; unknown -> skipped) into new connected+paired records.
    """
    by_short = {short: (ip, port) for short, ip, port in services}
    by_ip = {}
    for short, ip, port in services:
        by_ip.setdefault(ip, (short, port))

    # mDNS serials of discovered phones belong to those records (matched
    # by name below) — never let adb's own, possibly stale, mDNS view turn
    # them into a second row for the same phone
    discovered_shorts = {rec[1] for rec in records
                         if len(rec) > 1 and rec[1]}

    # group every network serial by IP: ip -> {"ip": [...], "mdns": [...]}
    groups = {}
    for serial in sorted(serials):
        kind = _network_serial(serial)
        if kind is None:
            continue
        if kind[0] == "ip":
            ip = kind[1]
        elif kind[1] in discovered_shorts:
            continue
        else:
            ip = by_short.get(kind[1], (None, None))[0]
            if ip is None:
                continue
        groups.setdefault(ip, {"ip": [], "mdns": []})[kind[0]].append(serial)

    def ordered(group):
        return tuple(group["ip"] + group["mdns"]) if group else ()

    result = []
    for rec in records:
        rec = tuple(rec) + (None,) * max(0, 6 - len(rec))
        ip, short = rec[0], rec[1]
        group = groups.pop(ip, None) or {"ip": [], "mdns": []}
        if short:
            # this phone's own mDNS serial, even when adb could not tell
            # us its IP — match by name
            mine = f"adb-{short}{_MDNS_SUFFIX}"
            if mine in serials and mine not in group["mdns"]:
                group["mdns"].append(mine)
        own = ordered(group)
        result.append(rec[:2] + (bool(own) or bool(rec[2]),) + rec[3:6]
                      + (own,))

    for ip, group in groups.items():
        short, port = by_ip.get(ip, ("", None))
        if port is None and group["ip"]:
            port = int(group["ip"][0].rpartition(":")[2])
        result.append((ip, short, True, True, port, None, ordered(group)))
    return result


def discover_all_phones(timeout=15, grace=1.5):
    """
    Discover ALL Android devices via mDNS.
    Returns list of 7-tuples (ip, short_name, is_connected, is_paired,
    connect_port, identity, serials) — see merge_connected: connect_port is the _adb-tls-connect record's
    port (None when only the pairing service was seen), identity is a
    reserved slot — always None at discovery.
    Returns early `grace` seconds after the last new service is seen.
    """
    if Zeroconf is None:
        # No mDNS library: phones adb already has connected still count
        return merge_connected([], connected_serials(), mdns_services())

    lock = threading.Lock()
    found_devices = {}  # ip -> (name, is_paired, connect_port)

    def on_info(service_type, info):
        ip = _service_ip(info)
        if not ip:
            return None
        log.debug("mDNS: %s %s -> %s:%s", service_type, info.name, ip, info.port)
        with lock:
            is_connect = service_type == MDNS_CONNECT_TYPE
            if ip not in found_devices:
                found_devices[ip] = (info.name, is_connect,
                                     info.port if is_connect else None)
            elif is_connect:
                name, _, _ = found_devices[ip]
                found_devices[ip] = (name, True, info.port)
        return False

    _browse([MDNS_CONNECT_TYPE, MDNS_TYPE], timeout, on_info, grace=grace)

    serials = connected_serials()

    result = []
    for ip, (name, is_paired, connect_port) in found_devices.items():
        short_name = _short_service_name(name)
        mdns_serial = f"adb-{short_name}._adb-tls-connect._tcp"
        is_connected = mdns_serial in serials or any(
            s.startswith(f"{ip}:") for s in serials)
        result.append((ip, short_name, is_connected, is_paired,
                       connect_port, None))

    # A phone adb already has connected is never missing from the list
    return merge_connected(result, serials, mdns_services())
