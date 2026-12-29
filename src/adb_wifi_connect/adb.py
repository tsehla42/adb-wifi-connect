# Deferred annotations: keeps the `str | None` / `list[str]` signature
# import-safe on the declared >=3.7 floor.
from __future__ import annotations

import errno
import ipaddress
import logging
import os
import selectors
import re
import socket
import subprocess
import threading
import time

log = logging.getLogger(__name__)

ADB_PATH = "adb"


def _probe(serial):
    try:
        result = subprocess.run(
            [ADB_PATH, "-s", serial, "shell", "echo", "ok"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3
        )
        return result.returncode == 0 and result.stdout.strip() == "ok"
    except subprocess.TimeoutExpired:
        return False


def is_device_connected(ip):
    """Return a responsive port for ip, repairing only stale transports."""
    for serial in sorted(connected_serials()):
        host, _, port = serial.rpartition(":")
        if host != ip or not port.isdigit():
            continue
        try:
            if not _probe(serial):
                subprocess.run([ADB_PATH, "disconnect", serial],
                               capture_output=True, timeout=5)
                subprocess.run([ADB_PATH, "connect", serial],
                               capture_output=True, timeout=5)
                if not _probe(serial):
                    continue
            return int(port)
        except (OSError, subprocess.TimeoutExpired):
            continue
    return None


def connected_ips():
    """Set of IPs currently listed as connected by `adb devices`.
    Exceptions are swallowed (missing/unreachable adb -> empty set)."""
    # Get all connected devices once, then check each discovered IP
    connected_ips = set()
    try:
        proc = subprocess.run(
            [ADB_PATH, "devices"], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=5
        )
        for line in proc.stdout.splitlines():
            if "\tdevice" in line:
                serial = line.split()[0]
                parts = serial.split(":")
                if len(parts) == 2:
                    connected_ips.add(parts[0])
    except Exception:
        pass
    return connected_ips


def connected_serials():
    """Set of serials currently in state `device` per one `adb devices` run.
    Covers both `ip:port` serials and the mDNS-form serials that TLS
    connections show up as. Exceptions are swallowed (-> empty set)."""
    serials = set()
    try:
        proc = subprocess.run(
            [ADB_PATH, "devices"], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=5
        )
        for line in proc.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) >= 2 and parts[1].strip() == "device":
                serials.add(parts[0].strip())
    except Exception:
        pass
    return serials


def mdns_services(timeout=5):
    """[(short, ip, port), ...] for every `_adb-tls-connect._tcp` row of
    `adb mdns services` (instance `adb-<short>` -> short). adb's own mDNS
    view — gives the IP behind an mDNS-form serial. [] on any failure."""
    rows = []
    try:
        proc = subprocess.run([ADB_PATH, "mdns", "services"],
                              capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout)
        for line in (proc.stdout or "").splitlines():
            parts = line.split("\t")
            if len(parts) < 3 or parts[1].strip() != "_adb-tls-connect._tcp":
                continue
            name = parts[0].strip()
            host, _, port = parts[2].strip().rpartition(":")
            if not name.startswith("adb-") or not host or not port.isdigit():
                continue
            rows.append((name[len("adb-"):], host, int(port)))
    except Exception:
        return []
    return rows


def read_identity(serial):
    """Read a device's human-readable identity over adb in ONE quiet call.
    Returns {"marketname", "brand", "model", "device_name"} with "" for
    blank lines, or None on any exception/nonzero exit. Never raises."""
    argv = [ADB_PATH, "-s", serial, "shell",
            "getprop ro.product.marketname; getprop ro.product.brand; "
            "getprop ro.product.model; settings get global device_name"]
    log.debug("Running: %s", " ".join(argv))
    try:
        result = subprocess.run(argv, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=3)
        log.debug("adb identity rc=%s stdout=%r",
                  result.returncode, result.stdout)
        if result.returncode != 0:
            return None
        lines = (result.stdout or "").splitlines()
        lines += [""] * (4 - len(lines))  # missing tail lines -> ""
        marketname, brand, model, device_name = (
            line.strip() for line in lines[:4])
        if device_name == "null":
            # `settings get global device_name` prints the literal
            # sentinel `null` when the key is unset — an Android
            # placeholder, not a name (raw, format_label would render
            # `Samsung null (SM-G9960)`). Normalize ONLY the settings
            # line; getprop lines already use "" for empty.
            device_name = ""
        return {"marketname": marketname, "brand": brand, "model": model,
                "device_name": device_name}
    except Exception:
        return None


def _adb(argv, timeout, echo=True):
    log.debug("Running: %s", " ".join(str(c) for c in argv))
    if echo:
        print(f"  -> {' '.join(str(c) for c in argv)}")
    try:
        result = subprocess.run(argv, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        if echo:
            print(f"  <- timed out after {timeout}s")
        return ""
    output = f"{result.stdout or ''}{result.stderr or ''}"
    log.debug("adb %s rc=%s output=%r", argv[1], result.returncode, output)
    if echo:
        print(f"  <- {output.strip()}")
    return output


def run_adb_pair(ip, port, code, echo=True, *, on_error=None):
    """Return pairing success; optionally send failure text to a quiet caller."""
    output = _adb([ADB_PATH, "pair", f"{ip}:{port}", code], 15, echo=echo)
    if "Successfully paired" in output:
        return True
    if on_error is not None:
        on_error(output.strip())
    return False


def _connect_output(ip, port, timeout=10, echo=True):
    return _adb([ADB_PATH, "connect", f"{ip}:{port}"], timeout, echo=echo)


def run_adb_connect(ip, port, timeout=10, echo=True):
    """Run adb connect command. Returns True on success."""
    return "connected to" in _connect_output(ip, port, timeout, echo)


def run_adb_disconnect(ip: str, short_name: str | None = None) -> list[str]:
    """Disconnect every live serial belonging to ip (desired-state selection).

    Candidates come from ONE `adb devices` snapshot (`connected_serials`):
    every serial starting with `ip:` plus the exact mDNS-form serial
    `adb-{short_name}._adb-tls-connect._tcp` when it is live. Each
    candidate is disconnected by its EXACT serial — `adb disconnect <bare
    ip>` makes adb misparse `ip:5555` and silently no-op. Returns the
    serials adb confirmed with its `disconnected` success token; zero
    candidates -> [] and nothing is run.
    """
    live = connected_serials()
    candidates = sorted(s for s in live if s.startswith(f"{ip}:"))
    if short_name:
        mdns_serial = f"adb-{short_name}._adb-tls-connect._tcp"
        if mdns_serial in live:
            candidates.append(mdns_serial)
    removed = []
    for serial in candidates:
        try:
            stdout = _adb([ADB_PATH, "disconnect", serial], 5)
        except Exception:
            log.debug("adb disconnect %s failed", serial, exc_info=True)
            continue
        if (stdout or "").startswith("disconnected"):
            removed.append(serial)
    return removed


def warm_adb():
    """Start the adb server in the background so the first probe after
    startup is warm (adb's cold start can cost 1-2s). Never raises."""

    def _run():
        try:
            subprocess.run([ADB_PATH, "start-server"],
                           capture_output=True, timeout=10)
        except Exception:
            pass

    threading.Thread(target=_run, daemon=True).start()


def run_on_connect(cmd, target):
    """Run the --on-connect hook after a successful connection.

    The connected device is passed in the AWC_TARGET environment
    variable. Hook failures are reported but never fatal.
    """
    if not cmd:
        return
    print(f"  Running --on-connect: {cmd}")
    try:
        subprocess.run(cmd, shell=True, timeout=60,
                       env={**os.environ, "AWC_TARGET": target})
    except Exception as exc:
        print(f"  [--on-connect failed: {exc}]")
        log.debug("on-connect hook failed", exc_info=True)


def connect_with_retries(ip, port, retries=3, delay=1.0, echo=True):
    """Try connecting to the same port multiple times.
    Returns True on success. echo=False keeps it silent (no adb echoes,
    no retry lines)."""
    for attempt in range(retries):
        if attempt > 0:
            if echo:
                print(f"  Retry {attempt}/{retries-1}...")
            time.sleep(delay)
        output = _connect_output(ip, port, echo=echo)
        if re.search(r"cannot resolve host|no such host|failed:.*unable to resolve",
                     output, re.IGNORECASE):
            return False
        if "connected to" in output:
            return True
    return False


def _scan_capacity():
    # Windows SelectSelector supports 512 sockets. Leave descriptor room
    # for adb pipes, zeroconf and the selector itself on Unix.
    try:
        import resource
        soft, _ = resource.getrlimit(resource.RLIMIT_NOFILE)
        if soft != resource.RLIM_INFINITY:
            return max(1, min(480, soft - 32))
    except (ImportError, OSError, ValueError):
        pass
    return 480


def _scan_socket(deadline, can_drain=False):
    """On exhaustion, free pending sockets first or pace retries."""
    while True:
        try:
            return socket.socket()
        except OSError:
            remaining = deadline - time.monotonic()
            if can_drain or remaining <= 0:
                return None
            time.sleep(min(0.02, remaining))


def _sweep(ip, deadline, verify):
    capacity = _scan_capacity()
    port = 32768
    pending = (errno.EINPROGRESS, errno.EWOULDBLOCK, errno.EALREADY,
               getattr(errno, 'WSAEWOULDBLOCK', 10035))
    with selectors.DefaultSelector() as selector:
        while port < 61000 and time.monotonic() < deadline:
            sockets = set()
            try:
                while len(sockets) < capacity and port < 61000:
                    if time.monotonic() >= deadline:
                        return None
                    sock = _scan_socket(deadline, can_drain=bool(sockets))
                    if sock is None:
                        # Leave port unchanged for the next batch.
                        break
                    try:
                        sock.setblocking(False)
                        result = sock.connect_ex((ip, port))
                        if result in pending:
                            selector.register(sock, selectors.EVENT_WRITE, port)
                            sockets.add(sock)
                    finally:
                        if sock not in sockets:
                            sock.close()
                    if result == 0 and verify(port):
                        return port
                    port += 1

                # Windows can retry refusals. Bound a whole batch, and
                # process writable sockets immediately, including errors.
                until = min(deadline, time.monotonic() + 0.125)
                while sockets:
                    remaining = until - time.monotonic()
                    if remaining <= 0:
                        break
                    ready = selector.select(remaining)
                    if not ready:
                        break
                    for key, _ in ready:
                        sock = key.fileobj
                        selector.unregister(sock)
                        sockets.remove(sock)
                        with sock:
                            error = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                        if not error and verify(key.data):
                            return key.data
            finally:
                for sock in sockets:
                    selector.unregister(sock)
                    sock.close()
    return None


def scan_for_adb_port(ip, timeout=4):
    """Verify common ports, adb mDNS and ephemeral ports within one budget."""
    if not isinstance(ip, str) or timeout <= 0:
        return None
    try:
        if str(ipaddress.IPv4Address(ip)) != ip:
            return None
    except ValueError:
        return None

    deadline = time.monotonic() + min(timeout, 15)

    def verify(port):
        remaining = deadline - time.monotonic()
        return remaining > 0 and run_adb_connect(ip, port, timeout=remaining, echo=False)

    try:
        for port in (5555, 5556):
            probe = _scan_socket(deadline)
            if probe is None:
                return None
            with probe as sock:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                sock.settimeout(min(0.25, remaining))
                opened = sock.connect_ex((ip, port)) == 0
            if opened and verify(port):
                return port

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        for _, host, port in mdns_services(timeout=min(5, remaining)):
            if host == ip:
                if verify(port):
                    return port
                break
        if time.monotonic() < deadline:
            return _sweep(ip, deadline, verify)
    except OSError as exc:
        log.debug("ADB port discovery failed: %s", exc)
    return None
