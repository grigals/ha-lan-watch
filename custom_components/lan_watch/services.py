"""Actions for LAN Watch."""

import voluptuous as vol

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_DEVICE, CONF_NAME
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN
from .coordinator import Device, LanWatchCoordinator

ATTR_CONFIG_ENTRY_ID = "config_entry_id"
DEVICE_ALL = "all"
MAX_NAME_LENGTH = 100

ENTRY_SCHEMA = vol.Schema({vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string})
DEVICE_SCHEMA = ENTRY_SCHEMA.extend({vol.Required(CONF_DEVICE): cv.string})
RENAME_SCHEMA = DEVICE_SCHEMA.extend(
    {
        vol.Required(CONF_NAME): vol.All(
            cv.string, vol.Strip, vol.Length(max=MAX_NAME_LENGTH)
        )
    }
)
RESET_SCHEMA = vol.Schema({vol.Required(ATTR_CONFIG_ENTRY_ID): cv.string})


def _coordinators(call: ServiceCall) -> list[LanWatchCoordinator]:
    """Return the targeted coordinators, or all if no entry is given."""
    entry_id = call.data.get(ATTR_CONFIG_ENTRY_ID)
    coordinators = [
        entry.runtime_data
        for entry in call.hass.config_entries.async_entries(DOMAIN)
        if entry.state is ConfigEntryState.LOADED and entry_id in (None, entry.entry_id)
    ]
    if not coordinators:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="entry_not_loaded"
        )
    return coordinators


def _device(call: ServiceCall) -> tuple[LanWatchCoordinator, Device]:
    """Return the targeted device, which must be unique."""
    identifier: str = call.data[CONF_DEVICE]
    matches = [
        (coordinator, device)
        for coordinator in _coordinators(call)
        if (device := coordinator.find_device(identifier))
    ]
    if len(matches) != 1:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="ambiguous_device" if matches else "unknown_device",
            translation_placeholders={"device": identifier},
        )
    return matches[0]


async def _async_scan_now(call: ServiceCall) -> None:
    coordinators = _coordinators(call)
    for coordinator in coordinators:
        await coordinator.async_refresh()
    if failed := [c for c in coordinators if not c.last_update_success]:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="scan_failed",
            translation_placeholders={
                "sites": ", ".join(c.config_entry.title for c in failed)
            },
        )


async def _async_run_speedtest(call: ServiceCall) -> None:
    tests = [c.speedtest for c in _coordinators(call) if c.speedtest]
    if not tests:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="speedtest_disabled"
        )
    for test in tests:
        await test.async_refresh()
    if failed := [t for t in tests if not t.last_update_success]:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="speedtest_failed",
            translation_placeholders={"error": str(failed[0].last_exception)},
        )


async def _async_acknowledge(call: ServiceCall) -> None:
    if call.data[CONF_DEVICE].strip().lower() == DEVICE_ALL:
        for coordinator in _coordinators(call):
            coordinator.acknowledge(*coordinator.unacknowledged_devices)
        return
    coordinator, device = _device(call)
    coordinator.acknowledge(device)


async def _async_rename_device(call: ServiceCall) -> None:
    coordinator, device = _device(call)
    coordinator.rename(device, call.data[CONF_NAME] or None)


async def _async_forget_device(call: ServiceCall) -> None:
    coordinator, device = _device(call)
    coordinator.forget(device)


async def _async_reset_baseline(call: ServiceCall) -> None:
    for coordinator in _coordinators(call):
        coordinator.reset_baseline()


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the actions."""
    register = hass.services.async_register
    register(DOMAIN, "scan_now", _async_scan_now, ENTRY_SCHEMA)
    register(DOMAIN, "run_speedtest", _async_run_speedtest, ENTRY_SCHEMA)
    register(DOMAIN, "acknowledge", _async_acknowledge, DEVICE_SCHEMA)
    register(DOMAIN, "rename_device", _async_rename_device, RENAME_SCHEMA)
    register(DOMAIN, "forget_device", _async_forget_device, DEVICE_SCHEMA)
    register(DOMAIN, "reset_baseline", _async_reset_baseline, RESET_SCHEMA)
