"""Network scanning backends. Pure stdlib, independent of Home Assistant."""

import asyncio
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass, replace
from ipaddress import IPv4Address, IPv4Network, collapse_addresses
from itertools import batched
from pathlib import Path
import re
import socket
from typing import Final, Protocol, Self

from .const import DEFAULT_MAX_HOSTS

ARP_TABLE: Final = Path("/proc/net/arp")
ARP_FLAG_COMPLETE: Final = 0x2
ARP_PASS_DELAY: Final = 1.5
ARP_SETTLE_DELAY: Final = 2.0
# Datagrams awaiting address resolution count against the socket send buffer,
# so each socket only carries a limited number of them.
ARP_HOSTS_PER_SOCKET: Final = 128
# The kernel keeps about 1000 addresses, answered or not, and silently ignores
# the rest. Larger networks are therefore scanned in parts.
ARP_HOSTS_PER_PASS: Final = 256
DISCARD_PORT: Final = 9

TCP_PORTS: Final = (
    80, 443, 22, 23, 53, 139, 445, 554, 1883, 8000, 8008, 8080, 8443, 62078,
)  # fmt: skip
TCP_PARALLEL_HOSTS: Final = 16
TCP_TIMEOUT: Final = 1.0

PING_PASSES: Final = 2
PING_HOSTS_PER_BURST: Final = 64
PING_BURST_DELAY: Final = 0.05
PING_TIMEOUT: Final = 1.5
# Echo request with sequence number 1. The kernel fills in the identifier and
# the checksum.
PING_REQUEST: Final = b"\x08\x00\x00\x00\x00\x00\x00\x01"

_INVALID_MACS: Final = {"00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff"}


class ScanError(Exception):
    """A scan could not be performed."""


class SubnetError(ValueError):
    """Invalid subnet configuration. `code` is a config flow error key."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class Host:
    """A host that responded to a scan."""

    ip: str
    mac: str | None = None
    other_ips: tuple[str, ...] = ()

    @property
    def key(self) -> str:
        """Return the device identity."""
        return self.mac or f"ip:{self.ip}"


class Scanner(Protocol):
    """Interface of a scanner backend."""

    async def async_scan(self) -> dict[str, Host]:
        """Return responding hosts by key."""


@dataclass(frozen=True, slots=True)
class IgnoreList:
    """MAC addresses and networks that are never reported."""

    macs: frozenset[str]
    networks: tuple[IPv4Network, ...]

    @classmethod
    def parse(cls, text: str) -> Self:
        """Parse comma separated MACs, IPs and CIDRs, raising ValueError."""
        macs: set[str] = set()
        networks: list[IPv4Network] = []
        for item in _split(text):
            if mac := normalize_mac(item):
                macs.add(mac)
            else:
                networks.append(IPv4Network(item, strict=False))
        return cls(frozenset(macs), tuple(networks))

    def matches(self, ip: str, mac: str | None) -> bool:
        """Return whether a device is ignored."""
        if mac in self.macs:
            return True
        address = IPv4Address(ip)
        return any(address in network for network in self.networks)


def _split(text: str) -> list[str]:
    return [item for part in text.split(",") if (item := part.strip())]


def normalize_mac(value: str) -> str | None:
    """Return a MAC as aa:bb:cc:dd:ee:ff, or None if it is not a MAC."""
    digits = re.sub(r"[:\-.\s]", "", value).lower()
    if not re.fullmatch(r"[0-9a-f]{12}", digits):
        return None
    return ":".join(digits[i : i + 2] for i in range(0, 12, 2))


def is_random_mac(mac: str | None) -> bool:
    """Return whether the locally administered bit is set."""
    return mac is not None and bool(int(mac[:2], 16) & 0x02)


def host_count(network: IPv4Network) -> int:
    """Return the number of usable hosts in a network."""
    total = network.num_addresses
    return total if network.prefixlen >= 31 else total - 2


def parse_subnets(text: str, max_hosts: int = DEFAULT_MAX_HOSTS) -> list[IPv4Network]:
    """Parse comma separated IPv4 CIDRs into a sorted, merged list."""
    networks: list[IPv4Network] = []
    for item in _split(text):
        if ":" in item:
            raise SubnetError("no_ipv4")
        try:
            networks.append(IPv4Network(item, strict=False))
        except ValueError as err:
            raise SubnetError("invalid_subnet") from err
    if not networks:
        raise SubnetError("no_ipv4")
    merged = list(collapse_addresses(networks))
    if sum(map(host_count, merged)) > max_hosts:
        raise SubnetError("too_large")
    return merged


def format_subnets(networks: Iterable[IPv4Network]) -> str:
    """Return the canonical text form of a subnet list."""
    return ", ".join(map(str, networks))


def parse_arp_table(text: str, networks: Iterable[IPv4Network]) -> dict[str, str]:
    """Return {ip: mac} for complete entries inside the networks."""
    networks = list(networks)
    result: dict[str, str] = {}
    for line in text.splitlines()[1:]:
        fields = line.split()
        if len(fields) < 6:
            continue
        try:
            address = IPv4Address(fields[0])
            flags = int(fields[2], 16)
        except ValueError:
            continue
        mac = normalize_mac(fields[3])
        if (
            flags & ARP_FLAG_COMPLETE
            and mac
            and mac not in _INVALID_MACS
            and any(address in network for network in networks)
        ):
            result[str(address)] = mac
    return result


def _list_hosts(networks: Iterable[IPv4Network]) -> list[str]:
    return [str(ip) for network in networks for ip in network.hosts()]


def _by_key(hosts: Iterable[Host]) -> dict[str, Host]:
    """Index hosts by key. The lowest IP wins if a MAC has several."""
    result: dict[str, Host] = {}
    for host in sorted(hosts, key=lambda host: IPv4Address(host.ip)):
        if first := result.get(host.key):
            result[host.key] = replace(first, other_ips=(*first.other_ips, host.ip))
        else:
            result[host.key] = host
    return result


def _send_probes(hosts: Iterable[str]) -> None:
    """Send an empty datagram to every host to trigger address resolution."""
    sent = False
    error: OSError | None = None
    for batch in batched(hosts, ARP_HOSTS_PER_SOCKET):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.setblocking(False)
            for host in batch:
                try:
                    sock.sendto(b"", (host, DISCARD_PORT))
                    sent = True
                except OSError as err:
                    error = err
    if not sent:
        raise ScanError(f"Unable to send probes: {error}") from error


class ArpScanner:
    """Discover hosts on directly attached networks via the ARP table."""

    def __init__(self, networks: list[IPv4Network]) -> None:
        self._networks = networks
        self._hosts = _list_hosts(networks)

    async def async_scan(self) -> dict[str, Host]:
        """Scan the networks."""
        table: dict[str, str] = {}
        error: ScanError | None = None
        sent = False
        for hosts in batched(self._hosts, ARP_HOSTS_PER_PASS):
            try:
                await asyncio.to_thread(_send_probes, hosts)
                await asyncio.sleep(ARP_PASS_DELAY)
                await asyncio.to_thread(_send_probes, hosts)
            except ScanError as err:
                # Other parts may belong to a network that is reachable.
                error = err
                continue
            sent = True
            await asyncio.sleep(ARP_SETTLE_DELAY)
            table |= await self._async_read_table()
        if error and not sent:
            raise error
        return _by_key(Host(ip, mac) for ip, mac in table.items())

    async def _async_read_table(self) -> dict[str, str]:
        try:
            text = await asyncio.to_thread(ARP_TABLE.read_text)
        except OSError as err:
            raise ScanError(f"Unable to read {ARP_TABLE}: {err}") from err
        return parse_arp_table(text, self._networks)


class TcpScanner:
    """Discover hosts on routed networks by ping and common TCP ports."""

    def __init__(self, networks: list[IPv4Network]) -> None:
        self._networks = networks
        self._hosts = _list_hosts(networks)

    async def async_scan(self) -> dict[str, Host]:
        """Scan the networks."""
        answered = await _async_ping(self._hosts)
        semaphore = asyncio.Semaphore(TCP_PARALLEL_HOSTS)

        async def probe(ip: str) -> bool:
            if ip in answered:
                return True
            async with semaphore:
                return await _is_alive(ip)

        alive = await asyncio.gather(*map(probe, self._hosts))
        table = await self._async_arp_table()
        return _by_key(
            Host(ip, table.get(ip))
            for ip, is_up in zip(self._hosts, alive, strict=True)
            if is_up
        )

    async def _async_arp_table(self) -> dict[str, str]:
        try:
            text = await asyncio.to_thread(ARP_TABLE.read_text)
        except OSError:
            return {}
        return parse_arp_table(text, self._networks)


async def _async_ping(hosts: list[str]) -> set[str]:
    """Return the hosts that answer a ping, or none if ping is not permitted."""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_ICMP)
    except OSError:
        return set()
    loop = asyncio.get_running_loop()
    answered: set[str] = set()

    def receive() -> None:
        try:
            data, (ip, _) = sock.recvfrom(1024)
        except OSError:
            return
        if data[:1] == b"\x00":  # Echo reply
            answered.add(ip)

    with sock:
        sock.setblocking(False)
        loop.add_reader(sock, receive)
        try:
            for _ in range(PING_PASSES):
                pending = [host for host in hosts if host not in answered]
                for burst in batched(pending, PING_HOSTS_PER_BURST):
                    for host in burst:
                        # Unreachable hosts are left to the TCP probes.
                        with suppress(OSError):
                            sock.sendto(PING_REQUEST, (host, 0))
                    await asyncio.sleep(PING_BURST_DELAY)
                await asyncio.sleep(PING_TIMEOUT)
        finally:
            loop.remove_reader(sock)
    return answered.intersection(hosts)


async def _is_alive(ip: str) -> bool:
    """Return whether any probed port accepts or refuses a connection."""
    tasks = [asyncio.create_task(_port_responds(ip, port)) for port in TCP_PORTS]
    try:
        for result in asyncio.as_completed(tasks):
            if await result:
                return True
        return False
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _port_responds(ip: str, port: int) -> bool:
    try:
        async with asyncio.timeout(TCP_TIMEOUT):
            _, writer = await asyncio.open_connection(ip, port)
    except ConnectionRefusedError:
        return True
    except OSError:  # Includes TimeoutError
        return False
    writer.close()
    return True
