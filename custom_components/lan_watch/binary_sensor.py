"""Device and internet connectivity sensors for LAN Watch."""

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import MATCH_ALL, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import slugify

from .const import DOMAIN, GROUP_DEVICES
from .coordinator import Device, LanWatchConfigEntry, LanWatchCoordinator
from .internet import InternetCoordinator

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LanWatchConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create the internet entity and one for every device in the inventory."""
    coordinator = entry.runtime_data
    registry = er.async_get(hass)
    tracked: set[str] = set()

    @callback
    def _sync() -> None:
        devices = {d.uid: d for d in coordinator.known_devices}
        if new := [d for uid, d in devices.items() if uid not in tracked]:
            tracked.update(d.uid for d in new)
            async_add_entities(LanWatchDeviceSensor(coordinator, d) for d in new)
        for uid in tracked - devices.keys():
            tracked.discard(uid)
            if entity_id := registry.async_get_entity_id(
                Platform.BINARY_SENSOR, DOMAIN, _unique_id(entry.entry_id, uid)
            ):
                registry.async_remove(entity_id)

    # Devices may have been ignored since their entities were created.
    known = {_unique_id(entry.entry_id, d.uid) for d in coordinator.known_devices}
    if coordinator.internet:
        internet = LanWatchInternetSensor(coordinator.internet)
        known.add(internet.unique_id)
        async_add_entities([internet])
    for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
        if entity.domain == Platform.BINARY_SENSOR and entity.unique_id not in known:
            registry.async_remove(entity.entity_id)

    _sync()
    entry.async_on_unload(coordinator.async_add_listener(_sync))


def _unique_id(entry_id: str, uid: str) -> str:
    return f"{entry_id}_{uid}_online"


class LanWatchInternetSensor(
    CoordinatorEntity[InternetCoordinator], BinarySensorEntity
):
    """Whether the internet can be reached."""

    _attr_has_entity_name = True
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_translation_key = "internet"

    def __init__(self, coordinator: InternetCoordinator) -> None:
        super().__init__(coordinator)
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry.entry_id}_internet"
        self._attr_device_info = DeviceInfo(
            entry_type=DeviceEntryType.SERVICE,
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
        )

    @property
    def is_on(self) -> bool | None:
        """Return whether the internet can be reached."""
        return self.coordinator.data


class LanWatchDeviceSensor(CoordinatorEntity[LanWatchCoordinator], BinarySensorEntity):
    """Whether a device is on the network."""

    _attr_has_entity_name = True
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_translation_key = "device_online"
    _unrecorded_attributes = frozenset({MATCH_ALL})

    def __init__(self, coordinator: LanWatchCoordinator, device: Device) -> None:
        super().__init__(coordinator)
        entry = coordinator.config_entry
        self._device = device
        self._attr_name = device.label
        self._attr_unique_id = _unique_id(entry.entry_id, device.uid)
        self._attr_device_info = DeviceInfo(
            entry_type=DeviceEntryType.SERVICE,
            identifiers={(DOMAIN, f"{entry.entry_id}{GROUP_DEVICES}")},
            name=f"{entry.title} devices",
        )
        # Not the IP address, which may change, while entity IDs do not.
        name = device.name or device.hostname or device.key
        self.entity_id = f"{Platform.BINARY_SENSOR}.{slugify(f'{entry.title} {name}')}"

    @callback
    def _handle_coordinator_update(self) -> None:
        """Keep the name in step with renames, new hostnames and IP changes."""
        self._attr_name = self._device.label
        super()._handle_coordinator_update()

    @property
    def is_on(self) -> bool:
        """Return whether the device is online."""
        return self.coordinator.is_online(self._device)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the device details."""
        device = self._device
        attributes = {
            "ip": device.ip,
            "mac": device.mac,
            "hostname": device.hostname,
            "vendor": device.vendor,
            "ip_history": list(device.ip_history),
            "first_seen": device.first_seen.isoformat(),
            "acknowledged": device.acknowledged,
        }
        # It changes with every scan while online, and each change is recorded as
        # a new state, even though the attributes themselves are not.
        if not self.is_on:
            attributes["last_seen"] = device.last_seen.isoformat()
        return attributes
