"""Shared fixtures."""

from collections.abc import Generator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.core import HomeAssistant

from custom_components.lan_watch.const import DOMAIN
from custom_components.lan_watch.scanner import Host

OPTIONS = {
    "subnets": "192.168.1.0/24",
    "method": "arp",
    "scan_interval": 120,
    "consider_home": 300,
    "connection_events": True,
    "max_hosts": 1024,
}


@pytest.fixture(autouse=True)
def _enable_custom_integrations(
    enable_custom_integrations: None, mock_async_zeroconf: MagicMock
) -> None:
    """Enable custom integrations."""


@pytest.fixture(autouse=True)
def resolve() -> Generator[AsyncMock]:
    """Disable name lookups."""
    with patch(
        "custom_components.lan_watch.coordinator.NameResolver.async_resolve",
        return_value=None,
    ) as mock:
        yield mock


@pytest.fixture(autouse=True)
def mdns() -> Generator[dict[str, str]]:
    """Mock the names in the mDNS cache."""
    names: dict[str, str] = {}
    with patch(
        "custom_components.lan_watch.coordinator.mdns_names", return_value=names
    ):
        yield names


@pytest.fixture(autouse=True)
def internet() -> Generator[AsyncMock]:
    """Mock the internet check."""
    with patch(
        "custom_components.lan_watch.internet.async_check_internet",
        new_callable=AsyncMock,
        return_value=True,
    ) as mock:
        yield mock


@pytest.fixture
def scan() -> Generator[AsyncMock]:
    """Mock the ARP scan."""
    with patch(
        "custom_components.lan_watch.coordinator.ArpScanner.async_scan",
        new_callable=AsyncMock,
        return_value={},
    ) as mock:
        yield mock


@pytest.fixture
def entry(hass: HomeAssistant) -> MockConfigEntry:
    """Return a config entry."""
    entry = MockConfigEntry(
        domain=DOMAIN, title="Home", unique_id=OPTIONS["subnets"], options=OPTIONS
    )
    entry.add_to_hass(hass)
    return entry


def hosts(*items: tuple[str, str | None]) -> dict[str, Host]:
    """Return a scan result from (ip, mac) pairs."""
    return {(host := Host(ip, mac)).key: host for ip, mac in items}
