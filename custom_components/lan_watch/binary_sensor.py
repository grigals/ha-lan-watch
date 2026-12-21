"""Per-device online/offline sensors for LAN Watch."""

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import MATCH_ALL
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import (
    CONNECTION_NETWORK_MAC,
    DeviceInfo,
)
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import Device, LanWatchConfigEntry, LanWatchCoordinator

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LanWatchConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create an entity for every device and follow the inventory."""
    coordinator = entry.runtime_data
    tracked: set[str] = set()

    @callback
    def _sync() -> None:
        devices = {d.key: d for d in coordinator.known_devices}
        if new := [d for key, d in devices.items() if key not in tracked]:
            tracked.update(d.key for d in new)
            async_add_entities(LanWatchDeviceSensor(coordinator, d) for d in new)
        if gone := tracked - devices.keys():
            tracked.difference_update(gone)
            registry = dr.async_get(hass)
            for key in gone:
                if device := registry.async_get_device(
                    identifiers={(DOMAIN, _identifier(entry.entry_id, key))}
                ):
                    registry.async_update_device(
                        device.id, remove_config_entry_id=entry.entry_id
                    )

    _sync()
    entry.async_on_unload(coordinator.async_add_listener(_sync))


def _identifier(entry_id: str, key: str) -> str:
    return f"{entry_id}_{key}"


class LanWatchDeviceSensor(CoordinatorEntity[LanWatchCoordinator], BinarySensorEntity):
    """Whether a device is on the network.

    The device is linked to an existing Home Assistant device by MAC address,
    so that its area and name follow the one the user has already set up.
    """

    _attr_has_entity_name = True
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_translation_key = "device_online"
    _unrecorded_attributes = frozenset({MATCH_ALL})

    def __init__(self, coordinator: LanWatchCoordinator, device: Device) -> None:
        super().__init__(coordinator)
        self._key = device.key
        entry = coordinator.config_entry
        identifier = _identifier(entry.entry_id, device.key)
        self._attr_unique_id = f"{identifier}_online"

        self._lookup: dict[str, Any] = {"identifiers": {(DOMAIN, identifier)}}
        info = DeviceInfo(
            identifiers={(DOMAIN, identifier)},
            via_device=(DOMAIN, entry.entry_id),
        )
        if device.mac:
            info["connections"] = {(CONNECTION_NETWORK_MAC, device.mac)}
        # Do not rename or relabel a device that another integration owns.
        self._named = not self._owned_elsewhere(coordinator, device)
        if self._named:
            info["name"] = device.label
            if vendor := device.vendor:
                info["manufacturer"] = vendor
        self._attr_device_info = info

    @staticmethod
    def _owned_elsewhere(coordinator: LanWatchCoordinator, device: Device) -> bool:
        if not device.mac:
            return False
        existing = dr.async_get(coordinator.hass).async_get_device(
            connections={(CONNECTION_NETWORK_MAC, device.mac)}
        )
        return (
            existing is not None
            and coordinator.config_entry.entry_id not in existing.config_entries
        )

    @property
    def _device(self) -> Device | None:
        return self.coordinator.find_device(self._key)

    @property
    def available(self) -> bool:
        """Return whether the device is still in the inventory."""
        return super().available and self._device is not None

    @callback
    def _handle_coordinator_update(self) -> None:
        """Keep the device name in step with renames and new hostnames."""
        device = self._device
        if device is not None and self._named:
            registry = dr.async_get(self.hass)
            if (entry := registry.async_get_device(**self._lookup)) and (
                entry.name != device.label
            ):
                registry.async_update_device(entry.id, name=device.label)
        super()._handle_coordinator_update()

    @property
    def is_on(self) -> bool | None:
        """Return whether the device is online."""
        device = self._device
        return None if device is None else self.coordinator.is_online(device)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return the device details."""
        if (device := self._device) is None:
            return None
        return {
            "ip": device.ip,
            "mac": device.mac,
            "hostname": device.hostname,
            "vendor": device.vendor,
            "first_seen": device.first_seen.isoformat(),
            "last_seen": device.last_seen.isoformat(),
            "acknowledged": device.acknowledged,
        }
