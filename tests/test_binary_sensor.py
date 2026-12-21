"""Tests for the per-device sensors."""

from datetime import timedelta
from unittest.mock import AsyncMock

from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.lan_watch.const import DOMAIN

from .conftest import hosts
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


async def test_links_existing_device(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    scan: AsyncMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """A device with the same MAC is reused, so its area stays."""
    other = MockConfigEntry(domain="other")
    other.add_to_hass(hass)
    existing = device_registry.async_get_or_create(
        config_entry_id=other.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, A[1])},
        name="Living room TV",
    )

    scan.return_value = hosts(A)
    await setup(hass, entry)

    entity = er.async_get(hass).async_get(_entity_id(hass, A[1]))
    assert entity.device_id == existing.id
    assert device_registry.async_get(existing.id).name == "Living room TV"
    assert len(device_registry.devices) == 2  # the TV and the network


async def test_forget_removes_device(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    scan: AsyncMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Forgetting a device removes its entity."""
    scan.return_value = hosts(A, B)
    await setup(hass, entry)
    assert _entity_id(hass, B[1])

    scan.return_value = hosts(A)
    await call(hass, "forget_device", device=B[1])
    await hass.async_block_till_done()
    assert _entity_id(hass, B[1]) is None
