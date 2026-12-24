"""Tests for the internet check."""

from collections.abc import Generator
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, call, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from homeassistant.core import HomeAssistant

from custom_components.lan_watch.internet import PORT, TARGETS, async_check_internet

from .conftest import OPTIONS
from .test_coordinator import setup

ENTITY_ID = "binary_sensor.home_internet"
CONNECTED = (MagicMock(), MagicMock())


@pytest.fixture
def connect() -> Generator[AsyncMock]:
    """Mock the connection attempts."""
    with patch(
        "custom_components.lan_watch.internet.asyncio.open_connection",
        new_callable=AsyncMock,
        return_value=CONNECTED,
    ) as mock:
        yield mock


@pytest.mark.parametrize(
    ("results", "online", "attempts"),
    [
        ([CONNECTED], True, 1),
        ([TimeoutError(), CONNECTED], True, 2),
        ([OSError("unreachable"), TimeoutError()], False, 2),
    ],
)
async def test_check(
    connect: AsyncMock, results: list[object], online: bool, attempts: int
) -> None:
    """The second target is only tried if the first does not answer."""
    connect.side_effect = results
    assert await async_check_internet() is online
    assert connect.mock_calls == [call(host, PORT) for host in TARGETS[:attempts]]


async def test_entity(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    scan: AsyncMock,
    internet: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The entity follows the connection, and goes when turned off."""
    hass.config_entries.async_update_entry(
        entry, options={**OPTIONS, "internet_interval": 10}
    )
    await setup(hass, entry)
    assert hass.states.get(ENTITY_ID).state == "on"

    async def tick() -> str:
        freezer.tick(timedelta(seconds=11))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)
        return hass.states.get(ENTITY_ID).state

    internet.return_value = False
    assert await tick() == "off"
    internet.return_value = True
    assert await tick() == "on"

    hass.config_entries.async_update_entry(entry, options=OPTIONS)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(ENTITY_ID) is None


async def test_disabled(
    hass: HomeAssistant, entry: MockConfigEntry, scan: AsyncMock, internet: AsyncMock
) -> None:
    """Networks without the option are not checked."""
    await setup(hass, entry)
    assert hass.states.get(ENTITY_ID) is None
    internet.assert_not_called()
