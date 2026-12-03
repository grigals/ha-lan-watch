"""Tests for hostname lookup."""

import asyncio
import socket
import struct
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from zeroconf import DNSAddress, DNSCache

from custom_components.lan_watch import names
from custom_components.lan_watch.names import (
    NameResolver,
    build_mdns_query,
    build_netbios_query,
    mdns_names,
    parse_mdns_reply,
    parse_netbios_reply,
    reverse_dns,
)

IP = "192.168.1.10"


def mdns_reply(target: bytes = b"\x05phone\x05local\x00") -> bytes:
    """Return a reply that repeats the question and compresses the name."""
    question = build_mdns_query(IP)[12:]
    answer = struct.pack("!H2HIH", 0xC00C, 12, 1, 120, len(target)) + target
    return struct.pack("!6H", 0x4C57, 0x8400, 1, 1, 0, 0) + question + answer


def netbios_reply(*entries: tuple[str, int, int]) -> bytes:
    """Return a node status reply with (name, suffix, flags) entries."""
    table = bytes([len(entries)]) + b"".join(
        name.ljust(15).encode() + struct.pack("!BH", suffix, flags)
        for name, suffix, flags in entries
    )
    name = build_netbios_query()[12:46]
    answer = name + struct.pack("!2HIH", 0x21, 1, 0, len(table)) + table
    return struct.pack("!6H", 0x4C57, 0x8400, 0, 1, 0, 0) + answer


def test_parse_mdns() -> None:
    """The name is returned for the requested address only."""
    assert parse_mdns_reply(mdns_reply(), IP) == "phone"
    assert parse_mdns_reply(mdns_reply(b"\x04a\x1b\nb\x00"), IP) == "ab"
    assert parse_mdns_reply(mdns_reply(), "192.168.1.11") is None


def test_parse_netbios() -> None:
    """The unique workstation name is returned."""
    reply = netbios_reply(("WORKGROUP", 0, 0x8400), ("X", 0x20, 0), ("NAS", 0, 0x400))
    assert parse_netbios_reply(reply) == "NAS"
    assert parse_netbios_reply(netbios_reply(("GROUP", 0, 0x8400))) is None


def test_malformed_replies() -> None:
    """Truncated and looping replies are handled."""
    for reply in (mdns_reply(), netbios_reply(("NAS", 0, 0))):
        for length in range(len(reply)):
            parse_mdns_reply(reply[:length], IP)
            parse_netbios_reply(reply[:length])
    loop = struct.pack("!6H", 0, 0, 0, 1, 0, 0) + b"\xc0\x0c"
    assert parse_mdns_reply(loop, IP) is None
    overrun = bytearray(netbios_reply(("GROUP", 0, 0x8400)))
    overrun[56] = 255
    assert parse_netbios_reply(bytes(overrun)) is None


def test_mdns_cache() -> None:
    """IPv4 addresses are collected from the cache."""
    cache = DNSCache()
    cache.async_add_records(
        [
            DNSAddress("TV.local.", 1, 1, 120, socket.inet_aton(IP)),
            DNSAddress("TV.local.", 28, 1, 120, bytes(16)),
        ]
    )
    assert mdns_names(MagicMock(cache=cache)) == {IP: "TV"}


@pytest.mark.parametrize(
    ("result", "expected"),
    [([("phone.lan.", "0")], "phone.lan"), (socket.gaierror, None)],
)
def test_reverse_dns(result: Any, expected: str | None) -> None:
    """Only real names are used as hostnames."""
    with patch.object(names.socket, "getnameinfo", side_effect=result) as mock:
        assert reverse_dns(IP) == expected
    mock.assert_called_once_with((IP, 0), socket.NI_NAMEREQD)


# Bound before the autouse fixture replaces it.
ASYNC_RESOLVE = NameResolver.async_resolve


@pytest.mark.parametrize(
    ("dns", "cached", "mdns", "netbios", "expected"),
    [
        ("dns", "cached", mdns_reply(), None, "dns"),
        (None, "cached", mdns_reply(), None, "cached"),
        (None, None, mdns_reply(), netbios_reply(("NAS", 0, 0)), "phone"),
        (None, None, None, netbios_reply(("NAS", 0, 0)), "NAS"),
        (None, None, b"junk", None, None),
        (TimeoutError, None, None, None, None),
    ],
)
async def test_resolve_order(
    dns: Any,
    cached: str | None,
    mdns: bytes | None,
    netbios: bytes | None,
    expected: str | None,
) -> None:
    """DNS is preferred, followed by mDNS and NetBIOS."""
    replies = {names.MDNS_PORT: mdns, names.NETBIOS_PORT: netbios}

    async def query(ip: str, port: int, data: bytes) -> bytes | None:
        return replies[port]

    with (
        patch.object(names, "reverse_dns", side_effect=[dns]),
        patch.object(names, "_async_query", query),
    ):
        assert await ASYNC_RESOLVE(NameResolver(), IP, cached) == expected


class Responder(asyncio.DatagramProtocol):
    """Echo every datagram."""

    def connection_made(self, transport: asyncio.DatagramTransport) -> None:
        """Store the transport."""
        self.transport = transport

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        """Echo."""
        self.transport.sendto(data, addr)


@pytest.mark.usefixtures("socket_enabled")
async def test_query() -> None:
    """Replies are returned; refused, lost and unsendable queries are not."""
    loop = asyncio.get_running_loop()
    for protocol, expected in ((Responder, b"x"), (asyncio.DatagramProtocol, None)):
        transport, _ = await loop.create_datagram_endpoint(
            protocol, local_addr=("127.0.0.1", 0)
        )
        port = transport.get_extra_info("sockname")[1]
        with patch.object(names, "UDP_TIMEOUT", 0.2):
            assert await names._async_query("127.0.0.1", port, b"x") == expected
        transport.close()
    await asyncio.sleep(0)
    assert await names._async_query("127.0.0.1", port, b"x") is None
    with patch.object(loop, "create_datagram_endpoint", side_effect=OSError):
        assert await names._async_query("127.0.0.1", port, b"x") is None
