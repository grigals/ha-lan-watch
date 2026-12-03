"""Hostname lookup via reverse DNS, mDNS and NetBIOS."""

import asyncio
from ipaddress import IPv4Address
import socket
import struct
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from zeroconf import Zeroconf

DNS_PARALLEL: Final = 8
DNS_TIMEOUT: Final = 2.0
UDP_PARALLEL: Final = 32
UDP_TIMEOUT: Final = 1.0

MDNS_PORT: Final = 5353
NETBIOS_PORT: Final = 137

_HEADER: Final = struct.Struct("!6H")
_QUERY_ID: Final = 0x4C57
_CLASS_IN: Final = 1
_TYPE_A: Final = 1
_TYPE_PTR: Final = 12
_TYPE_NBSTAT: Final = 0x21
_NETBIOS_GROUP: Final = 0x8000
_NETBIOS_WILDCARD: Final = b"\x20CK" + b"A" * 30 + b"\x00"
_MAX_NAME_LENGTH: Final = 253
_MAX_LABELS: Final = 128


class NameResolver:
    """Look up hostnames with limited concurrency."""

    def __init__(self) -> None:
        self._dns = asyncio.Semaphore(DNS_PARALLEL)
        self._udp = asyncio.Semaphore(UDP_PARALLEL)

    async def async_resolve(self, ip: str, mdns_name: str | None) -> str | None:
        """Return the hostname of an address, preferring DNS over mDNS."""
        if name := await self._async_reverse_dns(ip) or mdns_name:
            return name
        async with self._udp:
            mdns, netbios = await asyncio.gather(
                _async_query(ip, MDNS_PORT, build_mdns_query(ip)),
                _async_query(ip, NETBIOS_PORT, build_netbios_query()),
            )
        return (mdns and parse_mdns_reply(mdns, ip)) or (
            netbios and parse_netbios_reply(netbios)
        )

    async def _async_reverse_dns(self, ip: str) -> str | None:
        async with self._dns:
            try:
                async with asyncio.timeout(DNS_TIMEOUT):
                    return await asyncio.to_thread(reverse_dns, ip)
            except TimeoutError:
                return None


def reverse_dns(ip: str) -> str | None:
    """Return the reverse DNS name of an address."""
    # Without NI_NAMEREQD, musl returns the address itself if there is no name.
    try:
        name, _ = socket.getnameinfo((ip, 0), socket.NI_NAMEREQD)
    except (OSError, UnicodeError):
        return None
    return _clean(name)


def mdns_names(zeroconf: "Zeroconf") -> dict[str, str]:
    """Return {ip: hostname} of the IPv4 addresses in the mDNS cache."""
    result: dict[str, str] = {}
    for name in zeroconf.cache.names():
        for record in zeroconf.cache.entries_with_name(name):
            if record.type == _TYPE_A and (hostname := _clean(record.name)):
                result[str(IPv4Address(record.address))] = hostname
    return result


def build_mdns_query(ip: str) -> bytes:
    """Return a reverse lookup query."""
    labels = IPv4Address(ip).reverse_pointer.split(".")
    name = b"".join(bytes([len(label)]) + label.encode() for label in labels)
    return _build_query(name + b"\x00", _TYPE_PTR)


def build_netbios_query() -> bytes:
    """Return a node status query."""
    return _build_query(_NETBIOS_WILDCARD, _TYPE_NBSTAT)


def parse_mdns_reply(data: bytes, ip: str) -> str | None:
    """Return the hostname in a reverse lookup reply."""
    reverse = IPv4Address(ip).reverse_pointer
    for name, rtype, start, _ in _answers(data):
        if rtype == _TYPE_PTR and name.lower() == reverse:
            target = _read_name(data, start)
            return _clean(target[0]) if target else None
    return None


def parse_netbios_reply(data: bytes) -> str | None:
    """Return the computer name in a node status reply."""
    for _, rtype, start, end in _answers(data):
        if rtype != _TYPE_NBSTAT or start >= end:
            continue
        for index in range(data[start]):
            offset = start + 1 + index * 18
            if offset + 18 > end:
                break
            (flags,) = struct.unpack_from("!H", data, offset + 16)
            if data[offset + 15] == 0 and not flags & _NETBIOS_GROUP:
                return _clean(data[offset : offset + 15].decode("ascii", "ignore"))
    return None


def _build_query(name: bytes, rtype: int) -> bytes:
    header = _HEADER.pack(_QUERY_ID, 0, 1, 0, 0, 0)
    return header + name + struct.pack("!2H", rtype, _CLASS_IN)


def _answers(data: bytes) -> list[tuple[str, int, int, int]]:
    """Return (name, type, data start, data end) of the answers in a reply."""
    result: list[tuple[str, int, int, int]] = []
    if len(data) < _HEADER.size:
        return result
    _, _, questions, answers, _, _ = _HEADER.unpack_from(data)
    offset = _HEADER.size
    for index in range(questions + answers):
        if (parsed := _read_name(data, offset)) is None:
            break
        name, offset = parsed
        if index < questions:
            offset += 4
            continue
        if offset + 10 > len(data):
            break
        rtype, _, _, length = struct.unpack_from("!2HIH", data, offset)
        offset += 10
        if offset + length > len(data):
            break
        result.append((name, rtype, offset, offset + length))
        offset += length
    return result


def _read_name(data: bytes, offset: int) -> tuple[str, int] | None:
    """Return a possibly compressed name and the offset after it."""
    labels: list[str] = []
    end: int | None = None
    for _ in range(_MAX_LABELS):
        if offset >= len(data):
            return None
        length = data[offset]
        if length & 0xC0 == 0xC0:
            if offset + 2 > len(data):
                return None
            end = end or offset + 2
            offset = struct.unpack_from("!H", data, offset)[0] & 0x3FFF
            continue
        offset += 1
        if length == 0:
            return ".".join(labels), end or offset
        if offset + length > len(data):
            return None
        labels.append(data[offset : offset + length].decode("utf-8", "replace"))
        offset += length
    return None


def _clean(name: str) -> str | None:
    """Return a printable hostname. Names come from untrusted devices."""
    name = "".join(char for char in name if char.isprintable()).strip().rstrip(".")
    return name.removesuffix(".local")[:_MAX_NAME_LENGTH] or None


async def _async_query(ip: str, port: int, query: bytes) -> bytes | None:
    """Send a datagram and return the first reply of the host."""
    loop = asyncio.get_running_loop()
    reply: asyncio.Future[bytes | None] = loop.create_future()
    try:
        transport, _ = await loop.create_datagram_endpoint(
            lambda: _QueryProtocol(reply), remote_addr=(ip, port)
        )
    except OSError:
        return None
    try:
        transport.sendto(query)
        async with asyncio.timeout(UDP_TIMEOUT):
            return await reply
    except TimeoutError:
        return None
    finally:
        transport.close()


class _QueryProtocol(asyncio.DatagramProtocol):
    def __init__(self, reply: asyncio.Future[bytes | None]) -> None:
        self._reply = reply

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if not self._reply.done():
            self._reply.set_result(data)

    def error_received(self, exc: OSError) -> None:
        if not self._reply.done():
            self._reply.set_result(None)
