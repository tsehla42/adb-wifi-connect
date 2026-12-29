import errno
import selectors
from unittest.mock import MagicMock, patch

import pytest

from adb_wifi_connect import adb, cli, flow


@pytest.mark.parametrize("target", [5555, 5556])
def test_direct_common_port_before_adb_mdns(target):
    attempts = []

    def probe(address):
        attempts.append(address[1])
        return 0 if address[1] == target else errno.ECONNREFUSED

    with patch("sys.argv", ["awc", "--direct", "127.0.0.1"]), \
         patch.object(adb, "warm_adb"), \
         patch.object(flow, "is_device_connected", return_value=None), \
         patch.object(flow, "discover_connection_port", return_value=(None, None)), \
         patch.object(adb, "mdns_services", side_effect=AssertionError("mDNS before common ports")) as mdns, \
         patch.object(adb, "run_adb_connect", return_value=True) as connect, \
         patch.object(flow, "ask_pairing_code", return_value=""), \
         patch("socket.socket") as sock:
        sock.return_value.__enter__.return_value.connect_ex.side_effect = probe
        assert cli.main() == f"127.0.0.1:{target}"
    assert attempts == list(range(5555, target + 1))
    mdns.assert_not_called()
    assert connect.call_args[0][:2] == ("127.0.0.1", target)


def test_common_port_retries_transient_socket_exhaustion():
    sock = MagicMock()
    sock.__enter__.return_value.connect_ex.return_value = 0
    with patch("socket.socket", side_effect=[OSError(errno.EMFILE, "full"), sock]), \
         patch.object(adb.time, "sleep"), \
         patch.object(adb, "run_adb_connect", return_value=True):
        assert adb.scan_for_adb_port("127.0.0.1") == 5555


@pytest.mark.parametrize("target, exhaust", [(60999, False), (32769, True)])
def test_slow_refusals_and_descriptor_pressure(target, exhaust):
    clock = [0.0]
    active = set()
    attempted = []
    failures = []

    class Socket:
        def __init__(self):
            if exhaust and attempted[-1:] == [32768] and not failures:
                failures.append(True)
                raise OSError(errno.EMFILE, "too many open files")
            active.add(self)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

        def close(self):
            active.remove(self)

        def setblocking(self, flag):
            assert not flag

        def settimeout(self, seconds):
            self.timeout = seconds

        def connect_ex(self, address):
            self.port = address[1]
            attempted.append(self.port)
            if hasattr(self, "timeout"):
                clock[0] += self.timeout
                return 0 if self.port == target else errno.ETIMEDOUT
            return errno.EINPROGRESS

        def getsockopt(self, *args):
            return 0 if self.port == target else errno.ECONNREFUSED

    class Selector:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def register(self, sock, events, data=None):
            sock.key = selectors.SelectorKey(sock, 0, events, data)

        def unregister(self, sock):
            return sock.key

        def select(self, timeout):
            assert 0 < len(active) <= (224 if exhaust else 512)
            clock[0] += timeout
            return [(s.key, selectors.EVENT_WRITE) for s in active if s.port == target]

    resource = MagicMock(RLIM_INFINITY=-1)
    resource.getrlimit.return_value = (256 if exhaust else 1024, 1024)
    with patch.dict("sys.modules", {"resource": resource}), \
         patch("socket.socket", Socket), patch("selectors.DefaultSelector", Selector), \
         patch.object(adb, "mdns_services", return_value=[]), \
         patch.object(adb, "run_adb_connect", side_effect=lambda ip, port, **kw: port == target), \
         patch.object(adb.time, "monotonic", lambda: clock[0]):
        assert adb.scan_for_adb_port("127.0.0.1", timeout=10) == target
    assert not active
    assert bool(failures) == exhaust
    assert attempted == [5555, 5556, *range(32768, 32768 + len(attempted) - 2)]
