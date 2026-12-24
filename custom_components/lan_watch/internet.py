"""Internet connection check."""

import asyncio
from datetime import timedelta
import logging
from typing import TYPE_CHECKING, Final

from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import CONF_INTERNET_INTERVAL, DOMAIN

if TYPE_CHECKING:
    from .coordinator import LanWatchConfigEntry

_LOGGER = logging.getLogger(__name__)

# Addresses, so that a DNS problem does not count as an outage. The second is
# only tried if the first does not answer.
TARGETS: Final = ("8.8.8.8", "1.1.1.1")
# Routers often answer port 53 themselves, even without a connection.
PORT: Final = 443
TIMEOUT: Final = 3.0


async def _async_reachable(host: str) -> bool:
    try:
        async with asyncio.timeout(TIMEOUT):
            _, writer = await asyncio.open_connection(host, PORT)
    except OSError:  # Includes TimeoutError
        return False
    writer.close()
    return True


async def async_check_internet() -> bool:
    """Return whether any target accepts a connection."""
    for host in TARGETS:
        if await _async_reachable(host):
            return True
    return False


class InternetCoordinator(DataUpdateCoordinator[bool]):
    """Check the internet connection on a schedule."""

    config_entry: "LanWatchConfigEntry"

    def __init__(self, hass: HomeAssistant, entry: "LanWatchConfigEntry") -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} internet {entry.title}",
            update_interval=timedelta(seconds=entry.options[CONF_INTERNET_INTERVAL]),
            always_update=False,
        )

    async def _async_update_data(self) -> bool:
        return await async_check_internet()
