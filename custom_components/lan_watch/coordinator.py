"""Scan coordinator and device inventory for LAN Watch."""

import asyncio
from dataclasses import replace
from datetime import timedelta
from ipaddress import IPv4Address, IPv4Network
import logging
from time import monotonic
from typing import Any, Final
from uuid import uuid4

import aiooui

from homeassistant.components import zeroconf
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
    CONF_INTERNET_INTERVAL,
    CONF_MAX_HOSTS,
    CONF_SPEEDTEST_INTERVAL,
    CONF_SUBNETS,
    DEFAULT_MAX_HOSTS,
    DOMAIN,
    EVENT_BASELINE,
    EVENT_CONNECTED,
    EVENT_DISCONNECTED,
    EVENT_IP_CHANGED,
    EVENT_MAC_CHANGED,
    EVENT_NEW_DEVICE,
    METHOD_TCP,
    STORAGE_VERSION,
)
from .internet import InternetCoordinator
from .models import Device, IpChange, ScanInfo
from .names import NameResolver, mdns_names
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
from .speedtest import SpeedtestCoordinator

_LOGGER = logging.getLogger(__name__)

SAVE_DELAY: Final = 5
# Phones may use a new random MAC address every few weeks.
RANDOM_MAC_KEEP: Final = timedelta(days=30)
# Default names that many devices share, so they do not identify one.
GENERIC_HOSTNAMES: Final = {"android", "ipad", "iphone", "localhost", "unknown"}

type LanWatchConfigEntry = ConfigEntry[LanWatchCoordinator]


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
        networks = parse_subnets(
            options[CONF_SUBNETS], options.get(CONF_MAX_HOSTS, DEFAULT_MAX_HOSTS)
        )
        self._method: str = options[CONF_METHOD]
        self._hosts_scanned = sum(map(host_count, networks))
        self._scanner = _create_scanner(self._method, networks)
        self._consider_home = timedelta(seconds=options[CONF_CONSIDER_HOME])
        self._connection_events: bool = options[CONF_CONNECTION_EVENTS]
        self._ignore = IgnoreList.parse(options.get(CONF_IGNORE, ""))

        self.internet = (
            InternetCoordinator(hass, entry)
            if options.get(CONF_INTERNET_INTERVAL, 0) > 0
            else None
        )
        self.speedtest = (
            SpeedtestCoordinator(hass, entry)
            if options.get(CONF_SPEEDTEST_INTERVAL, 0) > 0
            else None
        )

        self._store = get_store(hass, entry.entry_id)
        self._devices: dict[str, Device] = {}
        self._online: set[str] = set()
        self._baseline_done = False
        self._last_new_key: str | None = None
        self._last_ip_change: IpChange | None = None

        self._resolver = NameResolver()
        self._names_tried: set[str] = set()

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
        return self._visible_device(self._last_new_key)

    @property
    def last_ip_change(self) -> tuple[Device, IpChange] | None:
        """Return the most recent IP change and its device."""
        if (change := self._last_ip_change) is None:
            return None
        device = self._visible_device(change.key)
        return None if device is None else (device, change)

    async def async_load(self) -> None:
        """Load the vendor database and the inventory from storage."""
        await aiooui.async_load()
        if (data := await self._store.async_load()) is None:
            return
        self._baseline_done = data["baseline_done"]
        self._last_new_key = data["last_new_key"]
        if change := data.get("last_ip_change"):
            self._last_ip_change = IpChange.from_dict(change)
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
                    key: self._keep_current_ip(host)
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
        """Return hostnames for devices that may have gained one.

        New devices and changed addresses are always looked up. Devices without
        a name are retried once per start, and whenever mDNS has heard of them.
        """
        known = mdns_names(await zeroconf.async_get_instance(self.hass))

        def needs_lookup(host: Host) -> bool:
            device = self._devices.get(host.key)
            if device is None or device.dns_checked_ip != host.ip:
                return True
            return device.hostname is None and (
                host.key not in self._names_tried or host.ip in known
            )

        pending = [host for host in hosts.values() if needs_lookup(host)]
        names = await asyncio.gather(
            *(
                self._resolver.async_resolve(host.ip, known.get(host.ip))
                for host in pending
            )
        )
        self._names_tried.update(host.key for host in pending)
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
        events: list[tuple[str, Device, dict[str, str]]] = []
        uids = {device.uid for device in self._devices.values()}

        for key, host in hosts.items():
            device = self._devices.get(key)
            if device is None and (
                device := self._find_previous(host, hostnames.get(key), hosts)
            ):
                old_mac = device.mac or ""
                self._change_mac(device, key)
                events.append((EVENT_MAC_CHANGED, device, {"old_mac": old_mac}))
            if device is None:
                device = self._devices[key] = Device(
                    mac=host.mac,
                    ip=host.ip,
                    random_mac=is_random_mac(host.mac),
                    acknowledged=baseline,
                    first_seen=now,
                    last_seen=now,
                    uid=uuid4().hex if key in uids else key,
                )
                if not baseline:
                    self._last_new_key = key
                    events.append((EVENT_NEW_DEVICE, device, {}))
            else:
                if key not in self._online:
                    events.append((EVENT_CONNECTED, device, {}))
                if device.ip != host.ip:
                    self._last_ip_change = IpChange(key, device.ip, host.ip, now)
                    events.append((EVENT_IP_CHANGED, device, {"old_ip": device.ip}))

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
                events.append((EVENT_DISCONNECTED, device, {}))

        for device in list(self._devices.values()):
            if (
                device.random_mac
                and device.name is None
                and device.key not in self._online
                and now - device.last_seen > RANDOM_MAC_KEEP
            ):
                self._drop(device)

        self._baseline_done = True
        self._schedule_save()

        if baseline:
            self.hass.bus.async_fire(
                EVENT_BASELINE, {**self._event_source, "count": len(hosts)}
            )
        optional = (EVENT_CONNECTED, EVENT_DISCONNECTED)
        for event, device, extra in events:
            if event not in optional or self._connection_events:
                self.hass.bus.async_fire(event, {**self._event_data(device), **extra})

    def _find_previous(
        self, host: Host, hostname: str | None, hosts: dict[str, Host]
    ) -> Device | None:
        """Return the device that now uses a new random MAC address, if any.

        Only an unambiguous hostname counts, since a wrong match would hide a
        new device.
        """
        if not is_random_mac(host.mac) or not hostname:
            return None
        name = hostname.lower()
        if name.partition(".")[0] in GENERIC_HOSTNAMES:
            return None
        matches = [
            device
            for device in self._devices.values()
            if device.hostname and device.hostname.lower() == name
        ]
        if len(matches) != 1:
            return None
        device = matches[0]
        if not device.random_mac or device.key in hosts or self._is_ignored(device):
            return None
        return device

    @callback
    def _change_mac(self, device: Device, mac: str) -> None:
        """Move a device to a new MAC address."""
        old = device.key
        del self._devices[old]
        device.mac = mac
        self._devices[mac] = device
        if old in self._online:
            self._online.remove(old)
            self._online.add(mac)
        if self._last_new_key == old:
            self._last_new_key = mac
        if self._last_ip_change and self._last_ip_change.key == old:
            self._last_ip_change = replace(self._last_ip_change, key=mac)

    def is_online(self, device: Device) -> bool:
        """Return whether a device was seen within the consider-home time."""
        return device.key in self._online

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
        self._drop(device)
        self._changed()

    @callback
    def _drop(self, device: Device) -> None:
        self._devices.pop(device.key, None)
        self._online.discard(device.key)
        if self._last_new_key == device.key:
            self._last_new_key = None
        if self._last_ip_change and self._last_ip_change.key == device.key:
            self._last_ip_change = None
        self._names_tried.discard(device.key)

    @callback
    def reset_baseline(self) -> None:
        """Clear the inventory. The next scan is a new baseline."""
        self._devices.clear()
        self._online.clear()
        self._last_new_key = None
        self._last_ip_change = None
        self._names_tried.clear()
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
            "last_ip_change": (
                self._last_ip_change.as_dict() if self._last_ip_change else None
            ),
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

    def _visible_device(self, key: str | None) -> Device | None:
        device = self._devices.get(key or "")
        return None if device is None or self._is_ignored(device) else device

    def _keep_current_ip(self, host: Host) -> Host:
        """Keep the known IP of a device that answers on several addresses."""
        device = self._devices.get(host.key)
        if device is not None and device.ip in host.other_ips:
            return replace(host, ip=device.ip)
        return host

    def _is_ignored(self, item: Device | Host) -> bool:
        return self._ignore.matches(item.ip, item.mac)


def get_store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    """Return the inventory store of a config entry."""
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}")


def _create_scanner(method: str, networks: list[IPv4Network]) -> Scanner:
    return TcpScanner(networks) if method == METHOD_TCP else ArpScanner(networks)
