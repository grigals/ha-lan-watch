"""Tests for the per-device sensors."""

from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import Event, HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from custom_components.lan_watch.const import DOMAIN

from .conftest import OPTIONS, hosts
from .test_coordinator import A, B, call, setup


def _entity_id(hass: HomeAssistant, mac: str) -> str | None:
    return er.async_get(hass).async_get_entity_id(
        "binary_sensor", DOMAIN, f"{_entry_id(hass)}_{mac}_online"
    )


def _entry_id(hass: HomeAssistant) -> str:
    return hass.config_entries.async_entries(DOMAIN)[0].entry_id


async def test_device_entities(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    scan: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Each device gets an entity that follows its online state."""
    scan.return_value = hosts(A, B)
    await setup(hass, entry)

    entity_id = _entity_id(hass, A[1])
    assert entity_id
    assert hass.states.get(entity_id).state == "on"
    assert hass.states.get(entity_id).attributes["ip"] == A[0]

    # A device that appears later is added.
    scan.return_value = hosts(A, B, ("192.168.1.20", "00:00:00:00:00:0c"))
    await call(hass, "scan_now")
    assert _entity_id(hass, "00:00:00:00:00:0c")

    # It goes offline after consider_home.
    scan.return_value = hosts(B)
    freezer.tick(timedelta(seconds=301))
    await call(hass, "scan_now")
    assert hass.states.get(entity_id).state == "off"


async def _reload(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_stays_under_lan_watch(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    scan: AsyncMock,
    device_registry: dr.DeviceRegistry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Entities belong to the network, even if the MAC is known elsewhere."""
    other = MockConfigEntry(domain="other")
    other.add_to_hass(hass)
    tv = device_registry.async_get_or_create(
        config_entry_id=other.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, A[1])},
        name="Living room TV",
    )
    scan.return_value = hosts(A, B)
    await setup(hass, entry)
    groups = {
        device.name: device.id
        for device in dr.async_entries_for_config_entry(device_registry, entry.entry_id)
    }
    assert set(groups) == {"Home", "Home devices"}
    for mac in (A[1], B[1]):
        entity = er.async_get(hass).async_get(_entity_id(hass, mac))
        assert entity.device_id == groups["Home devices"]
    assert device_registry.async_get(tv.id).name == "Living room TV"
    assert "Detected that custom integration" not in caplog.text


async def test_ip_change(
    hass: HomeAssistant, entry: MockConfigEntry, scan: AsyncMock
) -> None:
    """A new IP with the same MAC updates the entity and its history."""
    scan.return_value = hosts(A)
    await setup(hass, entry)
    entity_id = _entity_id(hass, A[1])
    assert entity_id == "binary_sensor.home_00_00_00_00_00_0a"
    scan.return_value = hosts(("192.168.1.77", A[1]))
    await call(hass, "scan_now")
    await _reload(hass, entry)

    assert hass.states.async_entity_ids("binary_sensor") == [entity_id]
    state = hass.states.get(entity_id)
    assert state.state == "on"
    assert state.name == "Home devices 192.168.1.77"
    assert state.attributes["ip"] == "192.168.1.77"
    assert state.attributes["ip_history"] == [A[0], "192.168.1.77"]


async def test_name(
    hass: HomeAssistant, entry: MockConfigEntry, scan: AsyncMock, resolve: AsyncMock
) -> None:
    """The entity is named after the hostname, and follows renames."""
    resolve.return_value = "phone"
    scan.return_value = hosts(A)
    await setup(hass, entry)
    assert _entity_id(hass, A[1]) == "binary_sensor.home_phone"
    await call(hass, "rename_device", device=A[1], name="Anna's phone")
    assert (
        hass.states.get("binary_sensor.home_phone").name == "Home devices Anna's phone"
    )


async def test_upgrade(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    scan: AsyncMock,
    device_registry: dr.DeviceRegistry,
    hass_storage: dict[str, Any],
) -> None:
    """Entities of 0.4.0b1 move to the network, keeping their settings."""
    old = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, f"{entry.entry_id}_{A[1]}")},
        connections={(dr.CONNECTION_NETWORK_MAC, A[1])},
    )
    registry = er.async_get(hass)
    entity_id = registry.async_get_or_create(
        "binary_sensor",
        DOMAIN,
        f"{entry.entry_id}_{A[1]}_online",
        config_entry=entry,
        device_id=old.id,
        suggested_object_id="phone_lan_watch",
    ).entity_id
    registry.async_update_entity(entity_id, name="Custom")
    # The inventory of 0.4.0b1 is already stored.
    scan.return_value = hosts(A)
    now = dt_util.utcnow().isoformat()
    hass_storage[f"{DOMAIN}.{entry.entry_id}"] = {
        "version": 1,
        "data": {
            "baseline_done": True,
            "last_new_key": None,
            "devices": {
                A[1]: {"ip": A[0], "mac": A[1], "first_seen": now, "last_seen": now}
            },
        },
    }
    await setup(hass, entry)

    entity = registry.async_get(entity_id)
    assert entity.name == "Custom"
    assert device_registry.async_get(entity.device_id).name == "Home devices"
    assert device_registry.async_get(old.id) is None


async def test_ignore_removes_entity(
    hass: HomeAssistant, entry: MockConfigEntry, scan: AsyncMock
) -> None:
    """Ignoring a known device in the options removes its entity."""
    scan.return_value = hosts(A, B)
    await setup(hass, entry)
    hass.config_entries.async_update_entry(entry, options={**OPTIONS, "ignore": B[1]})
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _entity_id(hass, A[1])
    assert _entity_id(hass, B[1]) is None


async def test_forget_removes_device(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    scan: AsyncMock,
) -> None:
    """Forgetting a device removes its entity."""
    scan.return_value = hosts(A, B)
    await setup(hass, entry)
    assert _entity_id(hass, B[1])

    scan.return_value = hosts(A)
    await call(hass, "forget_device", device=B[1])
    await hass.async_block_till_done()
    assert _entity_id(hass, B[1]) is None


async def test_no_needless_writes(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    scan: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Scans without changes do not write states, which would be recorded."""
    scan.return_value = hosts(A, B)
    await setup(hass, entry)
    entity_id = _entity_id(hass, A[1])
    seen = entry.runtime_data.find_device(A[1]).last_seen
    assert "last_seen" not in hass.states.get(entity_id).attributes

    changes: list[Event] = []
    hass.bus.async_listen(EVENT_STATE_CHANGED, changes.append)
    scan.return_value = hosts(B)
    for _ in range(3):
        freezer.tick(timedelta(seconds=60))
        await call(hass, "scan_now")
    assert not [e for e in changes if e.data["entity_id"].startswith("binary_sensor.")]

    freezer.tick(timedelta(seconds=300))
    await call(hass, "scan_now")
    assert hass.states.get(entity_id).attributes["last_seen"] == seen.isoformat()
