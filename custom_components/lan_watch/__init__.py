"""The LAN Watch integration."""

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN
from .coordinator import LanWatchConfigEntry, LanWatchCoordinator, get_store
from .services import async_setup_services

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = [Platform.BINARY_SENSOR, Platform.SENSOR]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the actions."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: LanWatchConfigEntry) -> bool:
    """Set up a network."""
    coordinator = LanWatchCoordinator(hass, entry)
    await coordinator.async_load()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    # A scan can take over a minute, so it must not hold up startup.
    entry.async_create_background_task(
        hass, coordinator.async_refresh(), f"{DOMAIN} initial scan"
    )
    if coordinator.speedtest:
        entry.async_create_background_task(
            hass, coordinator.speedtest.async_refresh(), f"{DOMAIN} speed test"
        )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: LanWatchConfigEntry) -> bool:
    """Unload a network."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.async_close()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: LanWatchConfigEntry) -> None:
    """Delete the inventory of a removed network."""
    await get_store(hass, entry.entry_id).async_remove()


async def _async_reload(hass: HomeAssistant, entry: LanWatchConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
