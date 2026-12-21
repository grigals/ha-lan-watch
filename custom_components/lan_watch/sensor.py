"""Sensors for LAN Watch."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    MATCH_ALL,
    EntityCategory,
    UnitOfDataRate,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import Device, LanWatchConfigEntry, LanWatchCoordinator
from .speedtest import SpeedtestCoordinator, SpeedtestResult

PARALLEL_UPDATES = 0

type Attributes = dict[str, Any] | None
type Value = int | str | datetime | None


@dataclass(frozen=True, kw_only=True)
class LanWatchSensorDescription(SensorEntityDescription):
    """Describes a LAN Watch sensor."""

    value_fn: Callable[[LanWatchCoordinator], Value]
    attributes_fn: Callable[[LanWatchCoordinator], Attributes]


def _summary(device: Device) -> dict[str, Any]:
    return {
        "name": device.label,
        "ip": device.ip,
        "mac": device.mac,
        "hostname": device.hostname,
        "vendor": device.vendor,
    }


def _details(device: Device) -> dict[str, Any]:
    return {
        **_summary(device),
        "first_seen": device.first_seen.isoformat(),
        "last_seen": device.last_seen.isoformat(),
    }


def _last_new_attributes(coordinator: LanWatchCoordinator) -> Attributes:
    if (device := coordinator.last_new_device) is None:
        return None
    return {
        "mac": device.mac,
        "ip": device.ip,
        "hostname": device.hostname,
        "vendor": device.vendor,
        "first_seen": device.first_seen.isoformat(),
    }


def _last_ip_change_attributes(coordinator: LanWatchCoordinator) -> Attributes:
    if (last := coordinator.last_ip_change) is None:
        return None
    device, change = last
    return {
        "mac": device.mac,
        "hostname": device.hostname,
        "vendor": device.vendor,
        "old_ip": change.old_ip,
        "new_ip": change.new_ip,
        "changed": change.changed.isoformat(),
    }


def _last_scan_attributes(coordinator: LanWatchCoordinator) -> Attributes:
    if (scan := coordinator.data) is None:
        return None
    return {
        "duration_s": scan.duration,
        "hosts_scanned": scan.hosts_scanned,
        "method": scan.method,
    }


SENSORS = (
    LanWatchSensorDescription(
        key="devices_online",
        translation_key="devices_online",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda c: len(c.online_devices),
        attributes_fn=lambda c: {"devices": [_summary(d) for d in c.online_devices]},
    ),
    LanWatchSensorDescription(
        key="known_devices",
        translation_key="known_devices",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda c: len(c.known_devices),
        attributes_fn=lambda c: {"devices": [_details(d) for d in c.known_devices]},
    ),
    LanWatchSensorDescription(
        key="unacknowledged",
        translation_key="unacknowledged",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda c: len(c.unacknowledged_devices),
        attributes_fn=lambda c: {
            "devices": [_details(d) for d in c.unacknowledged_devices]
        },
    ),
    LanWatchSensorDescription(
        key="last_new_device",
        translation_key="last_new_device",
        value_fn=lambda c: d.label if (d := c.last_new_device) else None,
        attributes_fn=_last_new_attributes,
    ),
    LanWatchSensorDescription(
        key="last_ip_change",
        translation_key="last_ip_change",
        value_fn=lambda c: c.last_ip_change[0].label if c.last_ip_change else None,
        attributes_fn=_last_ip_change_attributes,
    ),
    LanWatchSensorDescription(
        key="last_scan",
        translation_key="last_scan",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda c: c.data.finished if c.data else None,
        attributes_fn=_last_scan_attributes,
    ),
)


@dataclass(frozen=True, kw_only=True)
class SpeedtestSensorDescription(SensorEntityDescription):
    """Describes a speed test sensor."""

    value_fn: Callable[[SpeedtestResult], float]


SPEEDTEST_SENSORS = (
    SpeedtestSensorDescription(
        key="speedtest_download",
        translation_key="speedtest_download",
        device_class=SensorDeviceClass.DATA_RATE,
        native_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda r: r.download,
    ),
    SpeedtestSensorDescription(
        key="speedtest_upload",
        translation_key="speedtest_upload",
        device_class=SensorDeviceClass.DATA_RATE,
        native_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda r: r.upload,
    ),
    SpeedtestSensorDescription(
        key="speedtest_ping",
        translation_key="speedtest_ping",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MILLISECONDS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda r: r.ping,
    ),
    SpeedtestSensorDescription(
        key="speedtest_jitter",
        translation_key="speedtest_jitter",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MILLISECONDS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda r: r.jitter,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LanWatchConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the sensors."""
    coordinator = entry.runtime_data
    async_add_entities(LanWatchSensor(coordinator, d) for d in SENSORS)
    if coordinator.speedtest:
        async_add_entities(
            LanWatchSpeedtestSensor(coordinator.speedtest, d) for d in SPEEDTEST_SENSORS
        )


def _service_device(entry: LanWatchConfigEntry) -> DeviceInfo:
    return DeviceInfo(
        entry_type=DeviceEntryType.SERVICE,
        identifiers={(DOMAIN, entry.entry_id)},
        name=entry.title,
    )


class LanWatchSpeedtestSensor(CoordinatorEntity[SpeedtestCoordinator], SensorEntity):
    """A speed test result."""

    _attr_has_entity_name = True
    entity_description: SpeedtestSensorDescription

    def __init__(
        self,
        coordinator: SpeedtestCoordinator,
        description: SpeedtestSensorDescription,
    ) -> None:
        super().__init__(coordinator)
        entry = coordinator.config_entry
        self.entity_description = description
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = _service_device(entry)

    @property
    def native_value(self) -> float | None:
        """Return the state."""
        if (result := self.coordinator.data) is None:
            return None
        return self.entity_description.value_fn(result)


class LanWatchSensor(CoordinatorEntity[LanWatchCoordinator], SensorEntity):
    """A LAN Watch sensor."""

    _attr_has_entity_name = True
    _unrecorded_attributes = frozenset({MATCH_ALL})
    entity_description: LanWatchSensorDescription

    def __init__(
        self,
        coordinator: LanWatchCoordinator,
        description: LanWatchSensorDescription,
    ) -> None:
        super().__init__(coordinator)
        entry = coordinator.config_entry
        self.entity_description = description
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = _service_device(entry)

    @property
    def native_value(self) -> Value:
        """Return the state."""
        return self.entity_description.value_fn(self.coordinator)

    @property
    def extra_state_attributes(self) -> Attributes:
        """Return the attributes."""
        return self.entity_description.attributes_fn(self.coordinator)
