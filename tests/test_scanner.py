"""Tests for the scanner."""

import asyncio
from ipaddress import IPv4Network
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from custom_components.lan_watch import scanner
from custom_components.lan_watch.scanner import (
    ArpScanner,
    Host,
    IgnoreList,
    ScanError,
    SubnetError,
    TcpScanner,
    format_subnets,
    is_random_mac,
    normalize_mac,
    parse_arp_table,
    parse_subnets,
)

ARP = """\
IP address       HW type     Flags       HW address            Mask     Device
192.168.1.42     0x1         0x2         AA:bb:cc:dd:ee:ff     *        eth0
192.168.1.9      0x1         0x2         aa:bb:cc:dd:ee:ff     *        eth0
192.168.1.43     0x1         0x0         aa:bb:cc:dd:ee:01     *        eth0
192.168.1.44     0x1         0x2         00:00:00:00:00:00     *        eth0
10.0.0.1         0x1         0x2         aa:bb:cc:dd:ee:02     *        eth1
malformed
not-an-ip        0x1         0x2         aa:bb:cc:dd:ee:03     *        eth0
"""
NETWORKS = [IPv4Network("192.168.1.0/24")]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("192.168.1.7/24", "192.168.1.0/24"),
        ("10.0.1.0/24, 10.0.0.0/24", "10.0.0.0/23"),
        ("10.0.0.0/22", "10.0.0.0/22"),
        ("10.0.0.5", "10.0.0.5/32"),
    ],
)
def test_parse_subnets(text: str, expected: str) -> None:
    """Subnets are normalised."""
    assert format_subnets(parse_subnets(text)) == expected


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("", "no_ipv4"),
        ("fe80::/64", "no_ipv4"),
        ("banana", "invalid_subnet"),
        ("10.0.0.0/33", "invalid_subnet"),
        ("10.0.0.0/21", "too_large"),
        ("10.0.0.0/22,10.1.0.0/24", "too_large"),
    ],
)
def test_parse_subnets_error(text: str, code: str) -> None:
    """Invalid subnets are rejected."""
    with pytest.raises(SubnetError) as err:
        parse_subnets(text)
    assert err.value.code == code


def test_parse_subnets_max_hosts() -> None:
    """The host limit can be raised or lowered."""
    assert format_subnets(parse_subnets("10.0.0.0/21", 2046)) == "10.0.0.0/21"
    with pytest.raises(SubnetError):
        parse_subnets("10.0.0.0/21", 2045)


def test_parse_arp_table() -> None:
    """Only complete entries inside the networks are returned."""
    assert parse_arp_table(ARP, NETWORKS) == {
        "192.168.1.42": "aa:bb:cc:dd:ee:ff",
        "192.168.1.9": "aa:bb:cc:dd:ee:ff",
    }


@pytest.mark.parametrize(
    "value", ["AA-BB-CC-DD-EE-FF", "aabb.ccdd.eeff", "aabbccddeeff"]
)
def test_normalize_mac(value: str) -> None:
    """Any separator is accepted."""
    assert normalize_mac(value) == "aa:bb:cc:dd:ee:ff"


def test_mac_helpers() -> None:
    """Invalid and randomised MACs are detected."""
    assert normalize_mac("192.168.1.1") is None
    assert is_random_mac("02:00:00:00:00:01")
    assert not is_random_mac("00:11:22:33:44:55")
    assert not is_random_mac(None)
    assert Host("10.0.0.1").key == "ip:10.0.0.1"


def test_ignore_list() -> None:
    """MACs, IPs and CIDRs are matched."""
    ignore = IgnoreList.parse("AA-BB-CC-DD-EE-FF, 10.0.0.1, 10.1.0.0/24")
    assert ignore.matches("1.1.1.1", "aa:bb:cc:dd:ee:ff")
    assert ignore.matches("10.0.0.1", None)
    assert ignore.matches("10.1.0.9", None)
    assert not ignore.matches("10.0.0.2", None)
    with pytest.raises(ValueError, match="banana"):
        IgnoreList.parse("banana")


async def test_arp_scan(tmp_path: Path) -> None:
    """Every host is probed twice and the lowest IP of a MAC is used."""
    table = tmp_path / "arp"
    table.write_text(ARP)
    sock = MagicMock()
    sock.__enter__.return_value = sock
    with (
        patch.multiple(scanner, ARP_TABLE=table, ARP_PASS_DELAY=0, ARP_SETTLE_DELAY=0),
        patch.object(scanner.socket, "socket", return_value=sock),
    ):
        result = await ArpScanner(NETWORKS).async_scan()
        assert result == {
            "aa:bb:cc:dd:ee:ff": Host(
                "192.168.1.9", "aa:bb:cc:dd:ee:ff", ("192.168.1.42",)
            )
        }
        assert sock.sendto.call_count == 2 * 254

        table.unlink()
        with pytest.raises(ScanError, match="read"):
            await ArpScanner(NETWORKS).async_scan()

        sock.sendto.side_effect = OSError("unreachable")
        with pytest.raises(ScanError, match="unreachable"):
            await ArpScanner(NETWORKS).async_scan()


async def test_tcp_scan(tmp_path: Path) -> None:
    """Hosts that accept or refuse are alive; others are not."""
    table = tmp_path / "arp"
    table.write_text(ARP)
    writer = MagicMock()

    async def connect(ip: str, port: int) -> tuple[MagicMock, MagicMock]:
        if ip == "192.168.1.42" and port == 443:
            return MagicMock(), writer
        if ip == "192.168.1.50" and port == 22:
            raise ConnectionRefusedError
        if ip == "192.168.1.51":
            raise OSError("unreachable")
        await asyncio.sleep(10)
        raise AssertionError

    networks = [IPv4Network("192.168.1.40/29"), IPv4Network("192.168.1.48/29")]
    with (
        patch.multiple(scanner, ARP_TABLE=table, TCP_TIMEOUT=0.05),
        patch.object(scanner.asyncio, "open_connection", connect),
    ):
        result = await TcpScanner(networks).async_scan()
        table.unlink()
        without_arp = await TcpScanner(networks).async_scan()

    assert result == {
        "aa:bb:cc:dd:ee:ff": Host("192.168.1.42", "aa:bb:cc:dd:ee:ff"),
        "ip:192.168.1.50": Host("192.168.1.50"),
    }
    assert set(without_arp) == {"ip:192.168.1.42", "ip:192.168.1.50"}
    assert writer.close.call_count == 2
