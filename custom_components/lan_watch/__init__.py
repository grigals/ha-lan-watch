"""The LAN Watch integration."""

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN, GROUP_DEVICES, GROUP_SPEEDTEST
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
    _remove_unused_devices(hass, entry)
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    # A scan can take over a minute, so it must not hold up startup.
    entry.async_create_background_task(
        hass, coordinator.async_refresh(), f"{DOMAIN} initial scan"
    )
    if coordinator.internet:
        entry.async_create_background_task(
            hass, coordinator.internet.async_refresh(), f"{DOMAIN} internet check"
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


@callback
def _remove_unused_devices(hass: HomeAssistant, entry: LanWatchConfigEntry) -> None:
    """Remove the devices of 0.4.0b1, and the speed test if it is turned off."""
    used = {(DOMAIN, entry.entry_id), (DOMAIN, f"{entry.entry_id}{GROUP_DEVICES}")}
    if entry.runtime_data.speedtest:
        used.add((DOMAIN, f"{entry.entry_id}{GROUP_SPEEDTEST}"))
    registry = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
        if used & device.identifiers:
            continue
        if hasattr(registry, "async_get_devices"):
            registry.async_remove_device(device.id)
        else:
            # Before Home Assistant 2026.8, integrations could share a device.
            registry.async_update_device(
                device.id, remove_config_entry_id=entry.entry_id
            )


async def _async_reload(hass: HomeAssistant, entry: LanWatchConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
