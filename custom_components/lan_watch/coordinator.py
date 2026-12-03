"""Scan coordinator and device inventory for LAN Watch."""

import asyncio
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from ipaddress import IPv4Address, IPv4Network
import logging
import socket
from time import monotonic
from typing import Any, Final, Self

import aiooui

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_METHOD, CONF_SCAN_INTERVAL
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    CONF_CONNECTION_EVENTS,
    CONF_CONSIDER_HOME,
    CONF_IGNORE,
    CONF_SUBNETS,
    DOMAIN,
    EVENT_BASELINE,
    EVENT_CONNECTED,
    EVENT_DISCONNECTED,
    EVENT_NEW_DEVICE,
    METHOD_TCP,
    STORAGE_VERSION,
)
from .scanner import (
    ArpScanner,
    Host,
    IgnoreList,
    ScanError,
    Scanner,
    TcpScanner,
    host_count,
    is_random_mac,
    normalize_mac,
    parse_subnets,
)

_LOGGER = logging.getLogger(__name__)

DNS_PARALLEL: Final = 8
DNS_TIMEOUT: Final = 2
IP_HISTORY_SIZE: Final = 5
SAVE_DELAY: Final = 5

type LanWatchConfigEntry = ConfigEntry[LanWatchCoordinator]


@dataclass(slots=True, kw_only=True)
class Device:
    """A device in the inventory."""

    mac: str | None
    ip: str
    ip_history: list[str] = field(default_factory=list)
    hostname: str | None = None
    dns_checked_ip: str | None = None
    name: str | None = None
    random_mac: bool = False
    acknowledged: bool = False
    first_seen: datetime
    last_seen: datetime

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Self:
        """Create a device from stored data."""
        return cls(
            **{
                **data,
                "first_seen": datetime.fromisoformat(data["first_seen"]),
                "last_seen": datetime.fromisoformat(data["last_seen"]),
            }
        )

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON serialisable representation."""
        return {
            **asdict(self),
            "first_seen": self.first_seen.isoformat(),
            "last_seen": self.last_seen.isoformat(),
        }

    @property
    def key(self) -> str:
        """Return the device identity."""
        return Host(self.ip, self.mac).key

    @property
    def label(self) -> str:
        """Return the display name."""
        return self.name or self.hostname or self.ip

    @property
    def vendor(self) -> str | None:
        """Return the manufacturer. Randomised MACs do not have one."""
        if self.mac is None or self.random_mac:
            return None
        return aiooui.get_vendor(self.mac)

    def set_ip(self, ip: str) -> None:
        """Set the current IP, keeping the last distinct addresses."""
        self.ip = ip
        history = [item for item in self.ip_history if item != ip]
        self.ip_history = [*history, ip][-IP_HISTORY_SIZE:]


@dataclass(frozen=True, slots=True)
class ScanInfo:
    """Details of the last completed scan."""

    finished: datetime
    duration: float
    hosts_scanned: int
    method: str


class LanWatchCoordinator(DataUpdateCoordinator[ScanInfo | None]):
    """Scan a network, maintain its inventory and fire events."""

    config_entry: LanWatchConfigEntry

    def __init__(self, hass: HomeAssistant, entry: LanWatchConfigEntry) -> None:
        options = entry.options
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {entry.title}",
            update_interval=timedelta(seconds=options[CONF_SCAN_INTERVAL]),
        )
        networks = parse_subnets(options[CONF_SUBNETS])
        self._method: str = options[CONF_METHOD]
        self._hosts_scanned = sum(map(host_count, networks))
        self._scanner = _create_scanner(self._method, networks)
        self._consider_home = timedelta(seconds=options[CONF_CONSIDER_HOME])
        self._connection_events: bool = options[CONF_CONNECTION_EVENTS]
        self._ignore = IgnoreList.parse(options.get(CONF_IGNORE, ""))

        self._store = get_store(hass, entry.entry_id)
        self._devices: dict[str, Device] = {}
        self._online: set[str] = set()
        self._baseline_done = False
        self._last_new_key: str | None = None

        self._scan_lock = asyncio.Lock()
        self._empty_scan_logged = False
        self._closed = False

    @property
    def known_devices(self) -> list[Device]:
        """Return all devices that are not ignored, sorted by IP."""
        return sorted(
            (d for d in self._devices.values() if not self._is_ignored(d)),
            key=lambda device: IPv4Address(device.ip),
        )

    @property
    def online_devices(self) -> list[Device]:
        """Return online devices, sorted by IP."""
        return [d for d in self.known_devices if d.key in self._online]

    @property
    def unacknowledged_devices(self) -> list[Device]:
        """Return unacknowledged devices, sorted by IP."""
        return [d for d in self.known_devices if not d.acknowledged]

    @property
    def last_new_device(self) -> Device | None:
        """Return the most recently discovered device."""
        device = self._devices.get(self._last_new_key or "")
        return None if device is None or self._is_ignored(device) else device

    async def async_load(self) -> None:
        """Load the vendor database and the inventory from storage."""
        await aiooui.async_load()
        if (data := await self._store.async_load()) is None:
            return
        self._baseline_done = data["baseline_done"]
        self._last_new_key = data["last_new_key"]
        self._devices = {
            key: Device.from_dict(item) for key, item in data["devices"].items()
        }
        # Restore the state as of the last scan, so that a restart longer than
        # `consider_home` does not report every device as reconnected.
        if devices := self.known_devices:
            cutoff = max(d.last_seen for d in devices) - self._consider_home
            self._online = {d.key for d in devices if d.last_seen >= cutoff}

    async def async_close(self) -> None:
        """Write the inventory to storage and stop saving."""
        self._closed = True
        await self._store.async_save(self._storage_data())

    async def _async_update_data(self) -> ScanInfo:
        """Scan the network and process the result."""
        async with self._scan_lock:
            started = monotonic()
            try:
                hosts = await self._scanner.async_scan()
            except (ScanError, OSError) as err:
                raise UpdateFailed(f"Scan failed: {err}") from err

            if hosts:
                self._empty_scan_logged = False
                hosts = {
                    key: host
                    for key, host in hosts.items()
                    if not self._is_ignored(host)
                }
                hostnames = await self._async_resolve(hosts)
                self._process(hosts, hostnames)
            elif self._baseline_done and not self._empty_scan_logged:
                self._empty_scan_logged = True
                _LOGGER.warning(
                    "Scan of %s found no devices; keeping the last known state",
                    self.config_entry.title,
                )

            return ScanInfo(
                finished=dt_util.utcnow(),
                duration=round(monotonic() - started, 1),
                hosts_scanned=self._hosts_scanned,
                method=self._method,
            )

    async def _async_resolve(self, hosts: dict[str, Host]) -> dict[str, str | None]:
        """Return hostnames for devices that are new or changed their IP."""
        semaphore = asyncio.Semaphore(DNS_PARALLEL)

        async def resolve(ip: str) -> str | None:
            async with semaphore:
                try:
                    async with asyncio.timeout(DNS_TIMEOUT):
                        return await self.hass.async_add_executor_job(
                            _reverse_lookup, ip
                        )
                except TimeoutError:
                    return None

        pending = [
            host
            for key, host in hosts.items()
            if (device := self._devices.get(key)) is None
            or device.dns_checked_ip != host.ip
        ]
        names = await asyncio.gather(*(resolve(host.ip) for host in pending))
        return {host.key: name for host, name in zip(pending, names, strict=True)}

    @callback
    def _process(
        self, hosts: dict[str, Host], hostnames: dict[str, str | None]
    ) -> None:
        """Merge a scan into the inventory and fire the resulting events."""
        baseline = not self._baseline_done
        if baseline and not hosts:
            return
        now = dt_util.utcnow()
        events: list[tuple[str, Device]] = []

        for key, host in hosts.items():
            if (device := self._devices.get(key)) is None:
                device = self._devices[key] = Device(
                    mac=host.mac,
                    ip=host.ip,
                    random_mac=is_random_mac(host.mac),
                    acknowledged=baseline,
                    first_seen=now,
                    last_seen=now,
                )
                if not baseline:
                    self._last_new_key = key
                    events.append((EVENT_NEW_DEVICE, device))
            elif key not in self._online:
                events.append((EVENT_CONNECTED, device))

            device.last_seen = now
            device.set_ip(host.ip)
            if key in hostnames:
                device.hostname = hostnames[key] or device.hostname
                device.dns_checked_ip = host.ip
            self._online.add(key)

        for key in self._online - hosts.keys():
            device = self._devices[key]
            if now - device.last_seen > self._consider_home:
                self._online.discard(key)
                events.append((EVENT_DISCONNECTED, device))

        self._baseline_done = True
        self._schedule_save()

        if baseline:
            self.hass.bus.async_fire(
                EVENT_BASELINE, {**self._event_source, "count": len(hosts)}
            )
        for event, device in events:
            if event == EVENT_NEW_DEVICE or self._connection_events:
                self.hass.bus.async_fire(event, self._event_data(device))

    def find_device(self, identifier: str) -> Device | None:
        """Return the device matching a MAC, `ip:` key or current IP."""
        identifier = identifier.strip().lower()
        if device := self._devices.get(normalize_mac(identifier) or identifier):
            return device
        # An address may have been reused: the most recent holder is current.
        matches = [d for d in self._devices.values() if d.ip == identifier]
        return max(matches, key=lambda d: d.last_seen, default=None)

    @callback
    def acknowledge(self, *devices: Device) -> None:
        """Mark devices as known."""
        for device in devices:
            device.acknowledged = True
        self._changed()

    @callback
    def rename(self, device: Device, name: str | None) -> None:
        """Set or clear the user-given name."""
        device.name = name
        self._changed()

    @callback
    def forget(self, device: Device) -> None:
        """Remove a device from the inventory."""
        self._devices.pop(device.key, None)
        self._online.discard(device.key)
        if self._last_new_key == device.key:
            self._last_new_key = None
        self._changed()

    @callback
    def reset_baseline(self) -> None:
        """Clear the inventory. The next scan is a new baseline."""
        self._devices.clear()
        self._online.clear()
        self._last_new_key = None
        self._baseline_done = False
        self._changed()

    @callback
    def _changed(self) -> None:
        self._schedule_save()
        self.async_update_listeners()

    @callback
    def _schedule_save(self) -> None:
        if not self._closed:
            self._store.async_delay_save(self._storage_data, SAVE_DELAY)

    @callback
    def _storage_data(self) -> dict[str, Any]:
        return {
            "baseline_done": self._baseline_done,
            "last_new_key": self._last_new_key,
            "devices": {key: d.as_dict() for key, d in self._devices.items()},
        }

    @property
    def _event_source(self) -> dict[str, str]:
        entry = self.config_entry
        return {"entry_id": entry.entry_id, "site": entry.title}

    def _event_data(self, device: Device) -> dict[str, Any]:
        return {
            **self._event_source,
            "key": device.key,
            "mac": device.mac,
            "ip": device.ip,
            "hostname": device.hostname,
            "name": device.name,
            "vendor": device.vendor,
            "random_mac": device.random_mac,
            "first_seen": device.first_seen.isoformat(),
            "last_seen": device.last_seen.isoformat(),
        }

    def _is_ignored(self, item: Device | Host) -> bool:
        return self._ignore.matches(item.ip, item.mac)


def get_store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    """Return the inventory store of a config entry."""
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}")


def _create_scanner(method: str, networks: list[IPv4Network]) -> Scanner:
    return TcpScanner(networks) if method == METHOD_TCP else ArpScanner(networks)


def _reverse_lookup(ip: str) -> str | None:
    # Without NI_NAMEREQD, musl returns the address itself if there is no name.
    try:
        name, _ = socket.getnameinfo((ip, 0), socket.NI_NAMEREQD)
    except (OSError, UnicodeError):
        return None
    return name.rstrip(".") or None
