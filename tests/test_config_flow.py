"""Tests for the config and options flows."""

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.setup import async_setup_component

from custom_components.lan_watch.const import DOMAIN

from .conftest import OPTIONS

ADAPTERS = [
    {
        "enabled": True,
        "ipv4": [
            {"address": "192.168.1.5", "network_prefix": 24},
            {"address": "172.17.0.1", "network_prefix": 16},
        ],
    },
    {"enabled": False, "ipv4": [{"address": "10.0.0.5", "network_prefix": 24}]},
]

pytestmark = pytest.mark.usefixtures("scan")


async def start(hass: HomeAssistant) -> dict[str, Any]:
    """Start the user flow."""
    assert await async_setup_component(hass, DOMAIN, {})
    with patch(
        "custom_components.lan_watch.config_flow.network.async_get_adapters",
        return_value=ADAPTERS,
    ):
        return await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )


async def test_user_flow(hass: HomeAssistant, scan: AsyncMock) -> None:
    """A network can be added using the detected subnets."""
    result = await start(hass)
    assert result["type"] is FlowResultType.FORM
    suggested = {
        key.schema: key.description["suggested_value"]
        for key in result["data_schema"].schema
        if key.description
    }
    assert suggested == {"subnets": "192.168.1.0/24"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "name": "Home",
            "subnets": "192.168.1.7/24",
            "internet_interval": 0,
            "speedtest_interval": 0,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Home"
    assert result["data"] == {}
    assert result["options"] == {
        **OPTIONS,
        "connection_events": False,
        "internet_interval": 0,
        "speedtest_interval": 0,
    }
    assert result["result"].unique_id == "192.168.1.0/24"
    await hass.async_block_till_done(wait_background_tasks=True)
    assert scan.call_count == 1


@pytest.mark.parametrize(
    ("user_input", "errors"),
    [
        ({"subnets": "banana"}, {"subnets": "invalid_subnet"}),
        ({"subnets": "10.0.0.0/8"}, {"subnets": "too_large"}),
        (
            {"subnets": "10.0.0.0/21", "max_hosts": 1000},
            {"subnets": "too_large"},
        ),
        ({"subnets": "fe80::/64"}, {"subnets": "no_ipv4"}),
        (
            {"subnets": "10.0.0.0/24", "ignore": "banana"},
            {"ignore": "invalid_ignore"},
        ),
    ],
)
async def test_errors(
    hass: HomeAssistant, user_input: dict[str, str], errors: dict[str, str]
) -> None:
    """Invalid input is reported and can be corrected."""
    flow_id = (await start(hass))["flow_id"]
    configure = hass.config_entries.flow.async_configure
    result = await configure(flow_id, {"name": "X", **user_input})
    assert result["errors"] == errors
    result = await configure(flow_id, {"name": "X", "subnets": "10.0.0.0/24"})
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_duplicate(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """The same network cannot be added twice."""
    result = await start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"name": "X", "subnets": "192.168.1.128/25,192.168.1.0/25"},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_options(
    hass: HomeAssistant, entry: MockConfigEntry, scan: AsyncMock
) -> None:
    """Options can be changed, reloading the entry once."""
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    scan.reset_mock()
    options = hass.config_entries.options
    result = await options.async_init(entry.entry_id)
    result = await options.async_configure(
        result["flow_id"], {**OPTIONS, "subnets": "banana"}
    )
    assert result["errors"] == {"subnets": "invalid_subnet"}

    new = {
        **OPTIONS,
        "subnets": "10.0.0.0/24",
        "scan_interval": 60,
        "internet_interval": 0,
        "speedtest_interval": 0,
    }
    result = await options.async_configure(result["flow_id"], new)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.options == new
    assert entry.unique_id == "10.0.0.0/24"
    assert scan.call_count == 1


async def test_options_duplicate(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """An entry cannot take the subnets of another entry."""
    MockConfigEntry(domain=DOMAIN, unique_id="10.0.0.0/24").add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**OPTIONS, "subnets": "10.0.0.0/24"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert entry.unique_id == "192.168.1.0/24"
