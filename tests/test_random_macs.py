"""Tests for devices that change their random MAC address."""

from datetime import timedelta
from unittest.mock import AsyncMock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
)

from homeassistant.core import HomeAssistant

from custom_components.lan_watch.const import EVENT_MAC_CHANGED, EVENT_NEW_DEVICE

from .conftest import hosts
from .test_coordinator import A, call, setup

OLD = "02:00:00:00:00:01"
NEW = "02:00:00:00:00:02"
OLDER_IP = "192.168.1.30"
NEW_IP = "192.168.1.31"


@pytest.fixture(autouse=True)
def names(resolve: AsyncMock) -> dict[str, str]:
    """Return the hostnames by IP address."""
    result = {OLDER_IP: "annas-phone", NEW_IP: "Annas-Phone"}
    resolve.side_effect = lambda ip, mdns: result.get(ip)
    return result


def entities(hass: HomeAssistant) -> list[str]:
    """Return the device entities."""
    return hass.states.async_entity_ids("binary_sensor")


async def test_same_phone(
    hass: HomeAssistant, entry: MockConfigEntry, scan: AsyncMock
) -> None:
    """A phone keeps its entity, name and history, also after a restart."""
    new = async_capture_events(hass, EVENT_NEW_DEVICE)
    changed = async_capture_events(hass, EVENT_MAC_CHANGED)
    scan.return_value = hosts(A)
    await setup(hass, entry)
    scan.return_value = hosts(A, (OLDER_IP, OLD))
    await call(hass, "scan_now")
    await call(hass, "rename_device", device=OLD, name="Anna")
    before = entities(hass)
    assert len(before) == 2

    scan.return_value = hosts(A, (NEW_IP, NEW))
    await call(hass, "scan_now")
    assert len(new) == 1
    assert [(e.data["old_mac"], e.data["mac"]) for e in changed] == [(OLD, NEW)]
    for _ in range(2):
        assert entities(hass) == before
        state = hass.states.get("binary_sensor.home_annas_phone")
        assert state.state == "on"
        assert state.name == "Home devices Anna"
        assert state.attributes["mac"] == NEW
        assert state.attributes["ip_history"] == [OLDER_IP, NEW_IP]
        assert hass.states.get("sensor.home_last_new_device").state == "Anna"
        change = hass.states.get("sensor.home_last_ip_change")
        assert change.attributes["old_ip"] == OLDER_IP
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    # A different device that later uses the old address has its own entity.
    scan.return_value = hosts(A, (NEW_IP, NEW), ("192.168.1.32", OLD))
    await call(hass, "scan_now")
    assert len(entities(hass)) == 3
    assert len(new) == 2


@pytest.mark.parametrize(
    ("known", "arriving", "hostname"),
    [
        # Many phones share this name.
        ([(OLDER_IP, OLD)], [(NEW_IP, NEW)], "iPhone"),
        ([(OLDER_IP, OLD)], [(NEW_IP, NEW)], "iPhone.lan"),
        ([(OLDER_IP, OLD)], [(NEW_IP, NEW)], None),
        # Both are present.
        ([(OLDER_IP, OLD)], [(OLDER_IP, OLD), (NEW_IP, NEW)], "phone"),
        # The known device has a permanent address.
        ([(OLDER_IP, A[1])], [(NEW_IP, NEW)], "phone"),
        # The new device has a permanent address.
        ([(OLDER_IP, OLD)], [(NEW_IP, A[1])], "phone"),
        # Two known devices share the name.
        (
            [(OLDER_IP, OLD), ("192.168.1.33", "02:00:00:00:00:03")],
            [(NEW_IP, NEW)],
            "phone",
        ),
    ],
)
async def test_not_the_same(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    scan: AsyncMock,
    names: dict[str, str],
    known: list[tuple[str, str]],
    arriving: list[tuple[str, str]],
    hostname: str | None,
) -> None:
    """Without certainty a device is reported as new."""
    for ip in (OLDER_IP, NEW_IP, "192.168.1.33"):
        names[ip] = hostname
    new = async_capture_events(hass, EVENT_NEW_DEVICE)
    scan.return_value = hosts(*known)
    await setup(hass, entry)
    scan.return_value = hosts(*arriving)
    await call(hass, "scan_now")
    assert len(new) == 1
    assert len(entities(hass)) == len(known) + 1


async def test_forget_stale(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    scan: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Unnamed random MACs are forgotten after 30 days; others are kept."""
    named = "02:00:00:00:00:04"
    permanent = "00:00:00:00:00:05"
    scan.return_value = hosts(
        A, (OLDER_IP, OLD), ("192.168.1.34", named), ("192.168.1.35", permanent)
    )
    await setup(hass, entry)
    await call(hass, "rename_device", device=named, name="Tablet")
    scan.return_value = hosts(A)
    freezer.tick(timedelta(days=29))
    await call(hass, "scan_now")
    assert len(entities(hass)) == 4
    freezer.tick(timedelta(days=2))
    await call(hass, "scan_now")
    find = entry.runtime_data.find_device
    assert find(OLD) is None
    assert find(named)
    assert find(permanent)
    assert len(entities(hass)) == 3
