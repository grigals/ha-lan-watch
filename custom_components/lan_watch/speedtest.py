"""Cloudflare speed test."""

import asyncio
from dataclasses import dataclass
from datetime import timedelta
from itertools import pairwise
import logging
from statistics import mean, median
from time import monotonic
from typing import TYPE_CHECKING, Final

from aiohttp import ClientError, ClientSession, ClientTimeout

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import CONF_SPEEDTEST_INTERVAL, DOMAIN

if TYPE_CHECKING:
    from .coordinator import LanWatchConfigEntry

_LOGGER = logging.getLogger(__name__)

BASE_URL: Final = "https://speed.cloudflare.com"
LATENCY_SAMPLES: Final = 10
DOWNLOAD_BYTES: Final = 10_000_000
# Not timed, since the connection is still speeding up.
WARMUP_BYTES: Final = 2_000_000
UPLOAD_BYTES: Final = 5_000_000
CHUNK_SIZE: Final = 65536
TIMEOUT: Final = ClientTimeout(total=60)


class SpeedtestError(Exception):
    """The speed test could not be completed."""


@dataclass(frozen=True, slots=True)
class SpeedtestResult:
    """Result of a speed test."""

    download: float
    upload: float
    ping: float
    jitter: float


def mbps(size: int, seconds: float) -> float:
    """Return megabits per second."""
    return round(size * 8 / max(seconds, 1e-6) / 1_000_000, 2)


def latency_stats(samples: list[float]) -> tuple[float, float]:
    """Return the median latency and the jitter in milliseconds."""
    jitter = mean(abs(b - a) for a, b in pairwise(samples))
    return round(median(samples), 1), round(jitter, 1)


async def _async_latency(session: ClientSession) -> list[float]:
    samples: list[float] = []
    for _ in range(LATENCY_SAMPLES):
        start = monotonic()
        async with session.get(
            f"{BASE_URL}/__down?bytes=0", timeout=TIMEOUT
        ) as response:
            response.raise_for_status()
            await response.read()
        samples.append((monotonic() - start) * 1000)
    return samples


async def _async_download(session: ClientSession) -> float:
    async with session.get(
        f"{BASE_URL}/__down?bytes={DOWNLOAD_BYTES}", timeout=TIMEOUT
    ) as response:
        response.raise_for_status()
        start = None
        warmup = received = 0
        async for chunk in response.content.iter_chunked(CHUNK_SIZE):
            if start is not None:
                received += len(chunk)
                continue
            warmup += len(chunk)
            if warmup >= WARMUP_BYTES:
                start = monotonic()
    if start is None or received == 0:
        raise SpeedtestError("Incomplete download")
    return mbps(received, monotonic() - start)


async def _async_upload(session: ClientSession, ping: float) -> float:
    start = monotonic()
    async with session.post(
        f"{BASE_URL}/__up", data=bytes(UPLOAD_BYTES), timeout=TIMEOUT
    ) as response:
        response.raise_for_status()
        await response.read()
    # The request and the response each cross the link once.
    return mbps(UPLOAD_BYTES, monotonic() - start - ping / 1000)


async def async_measure(session: ClientSession) -> SpeedtestResult:
    """Measure latency, download and upload speed against Cloudflare."""
    try:
        ping, jitter = latency_stats(await _async_latency(session))
        download = await _async_download(session)
        upload = await _async_upload(session, ping)
    except (ClientError, TimeoutError) as err:
        raise SpeedtestError(str(err) or type(err).__name__) from err
    return SpeedtestResult(download=download, upload=upload, ping=ping, jitter=jitter)


class SpeedtestCoordinator(DataUpdateCoordinator[SpeedtestResult]):
    """Run the speed test on a schedule."""

    config_entry: "LanWatchConfigEntry"

    def __init__(self, hass: HomeAssistant, entry: "LanWatchConfigEntry") -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} speedtest {entry.title}",
            update_interval=timedelta(minutes=entry.options[CONF_SPEEDTEST_INTERVAL]),
        )
        self._lock = asyncio.Lock()

    async def _async_update_data(self) -> SpeedtestResult:
        # Overlapping tests would measure each other.
        async with self._lock:
            try:
                return await async_measure(async_get_clientsession(self.hass))
            except SpeedtestError as err:
                raise UpdateFailed(f"Speed test failed: {err}") from err
