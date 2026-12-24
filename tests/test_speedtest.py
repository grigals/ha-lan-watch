"""Tests for the speed test."""

from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

from aiohttp import ClientError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.lan_watch.const import DOMAIN
from custom_components.lan_watch.speedtest import (
    BASE_URL,
    DOWNLOAD_BYTES,
    LATENCY_SAMPLES,
    UPLOAD_BYTES,
    WARMUP_BYTES,
    SpeedtestError,
    SpeedtestResult,
    async_measure,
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


def _mock_server(aioclient_mock: AiohttpClientMocker, download: bytes) -> None:
    aioclient_mock.get(f"{BASE_URL}/__down?bytes=0")
    aioclient_mock.get(f"{BASE_URL}/__down?bytes={DOWNLOAD_BYTES}", content=download)
    aioclient_mock.post(f"{BASE_URL}/__up")


async def test_measure(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Latency, download and upload are measured in turn."""
    _mock_server(aioclient_mock, bytes(DOWNLOAD_BYTES))
    result = await async_measure(async_get_clientsession(hass))
    assert result.download > 0
    assert result.upload > 0
    assert result.ping >= 0
    methods = [call[0].lower() for call in aioclient_mock.mock_calls]
    assert methods == ["get"] * (LATENCY_SAMPLES + 1) + ["post"]
    assert len(aioclient_mock.mock_calls[-1][2]) == UPLOAD_BYTES


@pytest.mark.parametrize("size", [0, WARMUP_BYTES])
async def test_measure_incomplete_download(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, size: int
) -> None:
    """A download that ends before it is timed is an error, not a speed."""
    _mock_server(aioclient_mock, bytes(size))
    with pytest.raises(SpeedtestError, match="Incomplete download"):
        await async_measure(async_get_clientsession(hass))


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"exc": ClientError("no route")}, "no route"),
        ({"exc": TimeoutError()}, "TimeoutError"),
        ({"status": 429}, "429"),
    ],
)
async def test_measure_error(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    kwargs: dict[str, Any],
    message: str,
) -> None:
    """Connection and server errors are reported with a reason."""
    aioclient_mock.get(f"{BASE_URL}/__down?bytes=0", **kwargs)
    with pytest.raises(SpeedtestError, match=message):
        await async_measure(async_get_clientsession(hass))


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
    assert hass.states.get("sensor.home_speed_test_download_speed").state == "312.5"
    assert hass.states.get("sensor.home_speed_test_upload_speed").state == "41.2"
    assert hass.states.get("sensor.home_speed_test_ping").state == "11.0"
    assert hass.states.get("sensor.home_speed_test_jitter").state == "1.5"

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
    assert hass.states.get("sensor.home_speed_test_download_speed") is None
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
    assert (
        hass.states.get("sensor.home_speed_test_download_speed").state == "unavailable"
    )


async def test_group(
    hass: HomeAssistant,
    speed_entry: MockConfigEntry,
    scan: AsyncMock,
    measure: AsyncMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """The sensors move to a group of their own, which goes when turned off."""
    registry = er.async_get(hass)
    network = device_registry.async_get_or_create(
        config_entry_id=speed_entry.entry_id,
        identifiers={(DOMAIN, speed_entry.entry_id)},
    )
    entity_id = registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{speed_entry.entry_id}_speedtest_ping",
        config_entry=speed_entry,
        device_id=network.id,
        suggested_object_id="home_ping",
    ).entity_id
    await setup(hass, speed_entry)

    def groups() -> set[str | None]:
        return {
            device.name
            for device in dr.async_entries_for_config_entry(
                device_registry, speed_entry.entry_id
            )
        }

    assert hass.states.get(entity_id).state == "11.0"
    group = device_registry.async_get(registry.async_get(entity_id).device_id)
    assert group.name == "Home speed test"
    assert groups() == {"Home", "Home speed test"}

    hass.config_entries.async_update_entry(speed_entry, options=OPTIONS)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert groups() == {"Home"}
    assert registry.async_get(entity_id) is None
