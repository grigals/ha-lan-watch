"""Config flow for LAN Watch."""

from typing import Any

import voluptuous as vol

from homeassistant.components import network
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_METHOD, CONF_NAME, CONF_SCAN_INTERVAL
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
)

from .const import (
    CONF_CONNECTION_EVENTS,
    CONF_CONSIDER_HOME,
    CONF_IGNORE,
    CONF_MAX_HOSTS,
    CONF_SPEEDTEST_INTERVAL,
    CONF_SUBNETS,
    DEFAULT_CONSIDER_HOME,
    DEFAULT_MAX_HOSTS,
    DEFAULT_NAME,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_SPEEDTEST_INTERVAL,
    DOMAIN,
    MAX_CONSIDER_HOME,
    MAX_MAX_HOSTS,
    MAX_SCAN_INTERVAL,
    MAX_SPEEDTEST_INTERVAL,
    METHOD_ARP,
    METHODS,
    MIN_MAX_HOSTS,
    MIN_SCAN_INTERVAL,
)
from .scanner import IgnoreList, SubnetError, format_subnets, parse_subnets


def _seconds(minimum: int, maximum: int) -> vol.All:
    return vol.All(
        NumberSelector(
            NumberSelectorConfig(
                min=minimum,
                max=maximum,
                step=1,
                unit_of_measurement="s",
                mode=NumberSelectorMode.BOX,
            )
        ),
        vol.Coerce(int),
    )


OPTIONS_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_SUBNETS): TextSelector(),
        vol.Required(CONF_METHOD, default=METHOD_ARP): SelectSelector(
            SelectSelectorConfig(options=METHODS, translation_key=CONF_METHOD)
        ),
        vol.Required(CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL): _seconds(
            MIN_SCAN_INTERVAL, MAX_SCAN_INTERVAL
        ),
        vol.Required(CONF_CONSIDER_HOME, default=DEFAULT_CONSIDER_HOME): _seconds(
            0, MAX_CONSIDER_HOME
        ),
        vol.Required(CONF_CONNECTION_EVENTS, default=False): BooleanSelector(),
        vol.Required(CONF_MAX_HOSTS, default=DEFAULT_MAX_HOSTS): vol.All(
            NumberSelector(
                NumberSelectorConfig(
                    min=MIN_MAX_HOSTS,
                    max=MAX_MAX_HOSTS,
                    step=1,
                    mode=NumberSelectorMode.BOX,
                )
            ),
            vol.Coerce(int),
        ),
        vol.Optional(CONF_IGNORE): TextSelector(),
        vol.Required(
            CONF_SPEEDTEST_INTERVAL, default=DEFAULT_SPEEDTEST_INTERVAL
        ): vol.All(
            NumberSelector(
                NumberSelectorConfig(
                    min=0,
                    max=MAX_SPEEDTEST_INTERVAL,
                    step=1,
                    unit_of_measurement="min",
                    mode=NumberSelectorMode.BOX,
                )
            ),
            vol.Coerce(int),
        ),
    }
)
USER_SCHEMA = vol.Schema(
    {vol.Required(CONF_NAME, default=DEFAULT_NAME): TextSelector()}
).extend(OPTIONS_SCHEMA.schema)


def _validate(user_input: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """Return normalised input and form errors."""
    data = dict(user_input)
    errors: dict[str, str] = {}
    try:
        data[CONF_SUBNETS] = format_subnets(
            parse_subnets(data[CONF_SUBNETS], data[CONF_MAX_HOSTS])
        )
    except SubnetError as err:
        errors[CONF_SUBNETS] = err.code
    try:
        IgnoreList.parse(data.get(CONF_IGNORE, ""))
    except ValueError:
        errors[CONF_IGNORE] = "invalid_ignore"
    return data, errors


async def _async_default_subnets(hass: HomeAssistant) -> str:
    """Return the scannable subnets of the enabled network adapters."""
    subnets = ""
    for adapter in await network.async_get_adapters(hass):
        if not adapter["enabled"]:
            continue
        for ip in adapter["ipv4"]:
            candidate = f"{subnets},{ip['address']}/{ip['network_prefix']}"
            try:
                subnets = format_subnets(parse_subnets(candidate))
            except SubnetError:
                continue
    return subnets


class LanWatchConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the config flow."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow."""
        return LanWatchOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the user step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            data, errors = _validate(user_input)
            if not errors:
                await self.async_set_unique_id(data[CONF_SUBNETS])
                self._abort_if_unique_id_configured()
                title = data.pop(CONF_NAME)
                return self.async_create_entry(title=title, data={}, options=data)
        else:
            user_input = {CONF_SUBNETS: await _async_default_subnets(self.hass)}

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(USER_SCHEMA, user_input),
            errors=errors,
        )


class LanWatchOptionsFlow(OptionsFlow):
    """Handle the options flow."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the options step."""
        entry = self.config_entry
        errors: dict[str, str] = {}
        if user_input is not None:
            data, errors = _validate(user_input)
            if not errors:
                unique_id = data[CONF_SUBNETS]
                if any(
                    other.unique_id == unique_id and other.entry_id != entry.entry_id
                    for other in self.hass.config_entries.async_entries(DOMAIN)
                ):
                    return self.async_abort(reason="already_configured")
                # Update both together so the entry reloads only once.
                self.hass.config_entries.async_update_entry(
                    entry, unique_id=unique_id, options=data
                )
                return self.async_create_entry(data=data)

        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                OPTIONS_SCHEMA, user_input or entry.options
            ),
            errors=errors,
        )
