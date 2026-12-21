"""Tests for the speed test."""

from datetime import timedelta
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from custom_components.lan_watch.const import DOMAIN
from custom_components.lan_watch.speedtest import (
    SpeedtestError,
    SpeedtestResult,
    latency_stats,
    mbps,
)

from .conftest import OPTIONS
from .test_coordinator import call, setup

RESULT = SpeedtestResult(download=312.5, upload=41.2, ping=11.0, jitter=1.5)


@pytest.fixture
def measure() -> AsyncMock:
    """Mock the measurement."""
    with patch(
        "custom_components.lan_watch.speedtest.async_measure",
        new_callable=AsyncMock,
        return_value=RESULT,
    ) as mock:
        yield mock


@pytest.fixture
def speed_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Return an entry with a speed test every 30 minutes."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Home",
        unique_id=OPTIONS["subnets"],
        options={**OPTIONS, "speedtest_interval": 30},
    )
    entry.add_to_hass(hass)
    return entry


def test_maths() -> None:
    """Rates and latency statistics."""
    assert mbps(25_000_000, 1.0) == 200.0
    assert latency_stats([10, 12, 10, 14]) == (11.0, 2.7)


async def test_scheduled(
    hass: HomeAssistant,
    speed_entry: MockConfigEntry,
    scan: AsyncMock,
    measure: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The test runs at start and then at the configured interval."""
    await setup(hass, speed_entry)
    assert measure.call_count == 1
    assert hass.states.get("sensor.home_download_speed").state == "312.5"
    assert hass.states.get("sensor.home_upload_speed").state == "41.2"
    assert hass.states.get("sensor.home_ping").state == "11.0"
    assert hass.states.get("sensor.home_jitter").state == "1.5"

    freezer.tick(timedelta(minutes=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert measure.call_count == 2


async def test_disabled(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    scan: AsyncMock,
    measure: AsyncMock,
) -> None:
    """Without an interval there are no speed test sensors or runs."""
    await setup(hass, entry)
    assert hass.states.get("sensor.home_download_speed") is None
    with pytest.raises(ServiceValidationError):
        await call(hass, "run_speedtest")
    measure.assert_not_called()


async def test_action(
    hass: HomeAssistant,
    speed_entry: MockConfigEntry,
    scan: AsyncMock,
    measure: AsyncMock,
) -> None:
    """The action runs a test, and reports a failure."""
    await setup(hass, speed_entry)
    await call(hass, "run_speedtest")
    assert measure.call_count == 2

    measure.side_effect = SpeedtestError("offline")
    with pytest.raises(HomeAssistantError, match="offline"):
        await call(hass, "run_speedtest")
    assert hass.states.get("sensor.home_download_speed").state == "unavailable"
