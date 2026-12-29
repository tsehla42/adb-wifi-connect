import socket
from unittest.mock import MagicMock

import pytest

from adb_wifi_connect import flow, mdns, ui, watch


def service(ip=None, port=37000, name="Android.local."):
    info = MagicMock(server="Android.local.", port=port)
    info.name = name
    info.parsed_addresses.return_value = [ip] if ip else []
    return info


@pytest.fixture
def advertise(monkeypatch):
    """Deliver records synchronously without DNS, zeroconf or adb I/O."""
    records = {}

    def browse(types, timeout, on_info, grace=None, zc=None, stop_event=None):
        for kind in types:
            for info in records.get(kind, []):
                if on_info(kind, info):
                    return

    monkeypatch.setattr(socket, "gethostbyname", MagicMock(side_effect=socket.gaierror))
    monkeypatch.setattr(mdns, "Zeroconf", MagicMock())
    monkeypatch.setattr(mdns, "_browse", browse)
    monkeypatch.setattr(flow, "_browse", browse)
    monkeypatch.setattr(mdns, "connected_serials", set)
    monkeypatch.setattr(mdns, "mdns_services", list)
    return records


def test_service_ip_prefers_first_packet_ipv4(advertise):
    info = service()
    info.parsed_addresses.return_value = ["192.168.88.249", "10.0.0.5"]
    assert mdns._service_ip(info) == "192.168.88.249"
    info.parsed_addresses.assert_called_once_with(mdns.IPVersion.V4Only)
    socket.gethostbyname.assert_not_called()


def test_service_ip_falls_back_to_successful_lookup(advertise, monkeypatch):
    monkeypatch.setattr(socket, "gethostbyname", lambda server: "10.0.0.5")
    assert mdns._service_ip(service()) == "10.0.0.5"


def test_discovery_groups_by_packet_ip(advertise):
    advertise[mdns.MDNS_CONNECT_TYPE] = [service("192.168.88.249")]
    pairing = service("192.168.88.249")
    pairing.server = "phone.local."
    advertise[mdns.MDNS_TYPE] = [pairing]
    assert [r[0] for r in mdns.discover_all_phones()] == ["192.168.88.249"]


def test_list_groups_host_variants_and_never_dials_ready_phone(advertise, monkeypatch, capsys):
    from adb_wifi_connect import adb, cli
    pairing = service("10.0.0.1")
    pairing.server = "phone.local."
    advertise[mdns.MDNS_TYPE] = [pairing]
    advertise[mdns.MDNS_CONNECT_TYPE] = [service("10.0.0.1"), service("10.0.0.2")]
    live = {"10.0.0.1:37000"}
    monkeypatch.setattr(mdns, "connected_serials", lambda: live)
    monkeypatch.setattr(adb, "connected_serials", lambda: live)
    monkeypatch.setattr(adb, "read_identity", lambda serial: None)
    monkeypatch.setattr(adb, "warm_adb", lambda: None)
    monkeypatch.setattr(flow, "run_adb_connect", MagicMock(return_value=False))
    monkeypatch.setattr("sys.argv", ["awc", "-l"])
    cli.main()
    out = capsys.readouterr().out
    assert "Found 2 devices:" in out
    assert out.count("10.0.0.1") == 1
    assert "10.0.0.1:37000   Connected" in out
    assert "10.0.0.2   Ready" in out
    assert ".local" not in out and "Paired" not in out
    flow.run_adb_connect.assert_not_called()


def test_discovery_skips_unresolved_services(advertise):
    advertise[mdns.MDNS_TYPE] = [service()]
    advertise[mdns.MDNS_CONNECT_TYPE] = [service()]
    assert mdns.discover_all_phones() == []
    assert mdns.discover_pairing_service() is None
    assert mdns.discover_connection_port() == (None, None)


def test_pairing_waits_for_address(advertise):
    advertise[mdns.MDNS_TYPE] = [service(), service("10.0.0.5", 38000)]
    assert mdns.discover_pairing_service() == ("10.0.0.5", 38000)


def test_connection_port_filters_by_ip(advertise):
    advertise[mdns.MDNS_CONNECT_TYPE] = [service("10.0.0.4"), service("10.0.0.5", 38000)]
    assert mdns.discover_connection_port(ip="10.0.0.5") == ("10.0.0.5", 38000)
    assert mdns.discover_connection_port(ip="10.0.0.6") == (None, None)


def test_watch_tracks_packet_ip_only(advertise):
    listener = watch.WatchListener({})
    zc = MagicMock()
    zc.get_service_info.side_effect = [service(), service("10.0.0.5")]
    listener.add_service(zc, mdns.MDNS_CONNECT_TYPE, "bad")
    listener.add_service(zc, mdns.MDNS_CONNECT_TYPE, "good")
    assert listener.state == {"10.0.0.5": True}


def test_scan_skips_unresolved_service_in_same_tick(advertise):
    session = flow.PairingSession()
    good = service("10.0.0.5", name=session.pair_name)
    good.server = None
    advertise[mdns.MDNS_TYPE] = [service(name=session.pair_name), good]
    assert session._next_pairing_service() == (good, "10.0.0.5")


def test_scan_uses_packet_ip_for_pair_and_connect(advertise, monkeypatch):
    session = flow.PairingSession()
    advertise[mdns.MDNS_CONNECT_TYPE] = [service("10.0.0.5", 38000)]
    monkeypatch.setattr(flow, "run_adb_pair", MagicMock(return_value=True))
    monkeypatch.setattr(flow, "run_adb_connect", MagicMock(return_value=True))
    monkeypatch.setattr(flow.adb, "read_identity", MagicMock(return_value=None))
    info = service("10.0.0.5", name=session.pair_name)
    advertise[mdns.MDNS_TYPE] = [service(name=session.pair_name), info]
    session._serve_scan(*session._next_pairing_service())
    info.parsed_addresses.assert_called_once()
    assert flow.run_adb_pair.call_count == 1
    assert flow.run_adb_pair.call_args[0][0] == "10.0.0.5"
    assert session.events.get_nowait()["target"] == "10.0.0.5:38000"


def test_browse_cancels_browser_but_leaves_shared_zeroconf_open(monkeypatch):
    zc, browser = MagicMock(), MagicMock()
    monkeypatch.setattr(mdns, "ServiceBrowser", browser)
    mdns._browse([mdns.MDNS_TYPE], 0, MagicMock(), zc=zc)
    assert browser.call_args.args[0] is zc
    browser.return_value.cancel.assert_called_once()
    zc.close.assert_not_called()


def test_verbose_list_strips_trailing_dot(advertise, capsys):
    advertise[mdns.MDNS_CONNECT_TYPE] = [service("10.0.0.5")]
    ui._print_device_list(mdns.discover_all_phones(), verbose=True)
    assert "mdns:    Android.local\n" in capsys.readouterr().out


@pytest.mark.parametrize("timeout, expected", [(5, 2.0), (1.75, 1.75)])
def test_grace_restarts_only_for_new_services(monkeypatch, timeout, expected):
    now = 0.0
    listener = None
    zc = MagicMock()
    zc.get_service_info.side_effect = lambda kind, name: service("10.0.0." + name, name=name)

    def browser(zc, kind, callback):
        nonlocal listener
        listener = callback
        if kind == mdns.MDNS_CONNECT_TYPE:
            listener.add_service(zc, kind, "1")
        return MagicMock()

    def sleep(delay):
        nonlocal now
        now += delay
        if now in (0.5, 1.0):  # new service, then duplicate
            listener.add_service(zc, mdns.MDNS_CONNECT_TYPE, "2")

    monkeypatch.setattr(mdns, "connected_serials", set)
    monkeypatch.setattr(mdns, "mdns_services", list)
    monkeypatch.setattr(socket, "gethostbyname", lambda server: "10.0.0.1")
    monkeypatch.setattr(mdns, "Zeroconf", lambda: zc)
    monkeypatch.setattr(mdns, "ServiceBrowser", browser)
    clock = MagicMock()
    clock.time = clock.monotonic = lambda: now
    clock.sleep = sleep
    monkeypatch.setattr(mdns, "time", clock)
    mdns.discover_all_phones(timeout=timeout)
    assert now == expected
