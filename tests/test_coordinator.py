"""Tests for detection, storage, sensors and actions."""

from collections.abc import Awaitable, Callable
from datetime import timedelta
import socket
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from custom_components.lan_watch import coordinator
from custom_components.lan_watch.const import (
    DOMAIN,
    EVENT_BASELINE,
    EVENT_CONNECTED,
    EVENT_DISCONNECTED,
    EVENT_NEW_DEVICE,
)
from custom_components.lan_watch.scanner import Host, ScanError

from .conftest import OPTIONS, hosts

A = ("192.168.1.10", "00:00:00:00:00:0a")
B = ("192.168.1.9", "02:00:00:00:00:0b")

# Imported before the autouse fixture replaces it.
REVERSE_LOOKUP = coordinator._reverse_lookup

type Scan = Callable[..., Awaitable[None]]


@pytest.fixture
def events(hass: HomeAssistant) -> list[Event]:
    """Record all LAN Watch events."""
    result: list[Event] = []
    for event in (
        EVENT_BASELINE,
        EVENT_CONNECTED,
        EVENT_DISCONNECTED,
        EVENT_NEW_DEVICE,
    ):
        hass.bus.async_listen(event, result.append)
    return result


@pytest.fixture
def run_scan(
    hass: HomeAssistant, scan: AsyncMock, freezer: FrozenDateTimeFactory
) -> Scan:
    """Return a function that advances time and scans."""

    async def run(*items: tuple[str, str | None], after: int = 60) -> None:
        freezer.tick(timedelta(seconds=after))
        scan.return_value = hosts(*items)
        await call(hass, "scan_now")

    return run


async def setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Set up an entry and wait for the initial scan."""
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


async def call(hass: HomeAssistant, action: str, **data: Any) -> None:
    """Call an action."""
    await hass.services.async_call(DOMAIN, action, data, blocking=True)
    await hass.async_block_till_done()


def types(events: list[Event]) -> list[str]:
    """Return and clear the recorded event types."""
    result = [str(event.event_type) for event in events]
    events.clear()
    return result


def state(hass: HomeAssistant, name: str) -> Any:
    """Return a sensor."""
    return hass.states.get(f"sensor.lan_watch_home_{name}")


async def test_baseline(
    hass: HomeAssistant, entry: MockConfigEntry, scan: AsyncMock, events: list[Event]
) -> None:
    """The first scan with devices is the baseline."""
    await setup(hass, entry)
    assert events == []

    scan.return_value = hosts(A, B)
    await call(hass, "scan_now")
    assert [(e.event_type, e.data) for e in events] == [
        (EVENT_BASELINE, {"entry_id": entry.entry_id, "site": "Home", "count": 2})
    ]
    assert state(hass, "devices_online").state == "2"
    assert state(hass, "known_devices").state == "2"
    assert state(hass, "unacknowledged").state == "0"
    assert state(hass, "last_new_device").state == "unknown"
    assert state(hass, "last_scan").attributes["hosts_scanned"] == 254
    devices = state(hass, "devices_online").attributes["devices"]
    assert [d["ip"] for d in devices] == [B[0], A[0]]


async def test_new_device(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    run_scan: Scan,
    events: list[Event],
    reverse_lookup: MagicMock,
) -> None:
    """A new device fires exactly one event."""
    await setup(hass, entry)
    await run_scan(A)
    events.clear()

    reverse_lookup.return_value = "phone"
    await run_scan(A, B)
    await run_scan(A, B)
    assert len(events) == 1
    data = dict(events[0].data)
    assert data.pop("first_seen") == data.pop("last_seen")
    assert data == {
        "entry_id": entry.entry_id,
        "site": "Home",
        "key": B[1],
        "mac": B[1],
        "ip": B[0],
        "hostname": "phone",
        "name": None,
        "vendor": None,
        "random_mac": True,
    }
    assert state(hass, "last_new_device").state == "phone"
    assert state(hass, "unacknowledged").state == "1"
    assert reverse_lookup.call_count == 2


async def test_ip_change(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    run_scan: Scan,
    events: list[Event],
    reverse_lookup: MagicMock,
) -> None:
    """An IP change updates the history without an event."""
    await setup(hass, entry)
    await run_scan(A)
    events.clear()
    for last in range(20, 26):
        await run_scan((f"192.168.1.{last}", A[1]))
    assert events == []
    assert reverse_lookup.call_count == 7
    device = entry.runtime_data.find_device(A[1])
    assert device.ip_history == [f"192.168.1.{last}" for last in range(21, 26)]


async def test_connection_events(
    hass: HomeAssistant, entry: MockConfigEntry, run_scan: Scan, events: list[Event]
) -> None:
    """Connected and disconnected respect consider_home."""
    await setup(hass, entry)
    await run_scan(A, B)
    events.clear()

    await run_scan(A, after=300)
    assert state(hass, "devices_online").state == "2"
    assert types(events) == []
    await run_scan(A, after=1)
    assert state(hass, "devices_online").state == "1"
    assert types(events) == [EVENT_DISCONNECTED]
    await run_scan(A, B)
    assert types(events) == [EVENT_CONNECTED]


async def test_connection_events_off(
    hass: HomeAssistant, entry: MockConfigEntry, run_scan: Scan, events: list[Event]
) -> None:
    """Connection events are optional."""
    hass.config_entries.async_update_entry(
        entry, options={**OPTIONS, "connection_events": False}
    )
    await setup(hass, entry)
    await run_scan(A, B)
    await run_scan(A, after=400)
    await run_scan(A, B)
    assert types(events) == [EVENT_BASELINE]


async def test_empty_scan(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    run_scan: Scan,
    events: list[Event],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An empty scan is logged once and changes nothing."""
    await setup(hass, entry)
    await run_scan(A)
    events.clear()
    before = entry.runtime_data.find_device(A[1]).last_seen
    await run_scan(after=1000)
    await run_scan(after=1000)
    assert events == []
    assert entry.runtime_data.find_device(A[1]).last_seen == before
    assert state(hass, "devices_online").state == "1"
    assert caplog.text.count("found no devices") == 1


async def test_failed_scan(
    hass: HomeAssistant, entry: MockConfigEntry, run_scan: Scan, scan: AsyncMock
) -> None:
    """A failed scan makes the sensors unavailable until it recovers."""
    await setup(hass, entry)
    scan.side_effect = ScanError("boom")
    with pytest.raises(HomeAssistantError):
        await run_scan()
    assert state(hass, "devices_online").state == "unavailable"
    scan.side_effect = None
    await run_scan(A)
    assert state(hass, "devices_online").state == "1"


async def test_timer(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    scan: AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Scans run on the configured interval."""
    await setup(hass, entry)
    assert scan.call_count == 1
    freezer.tick(timedelta(seconds=122))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert scan.call_count == 2


async def test_persistence(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    run_scan: Scan,
    scan: AsyncMock,
    events: list[Event],
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    """The inventory survives a long restart without spurious events."""
    await setup(hass, entry)
    await run_scan(A)
    await run_scan(A, B)
    key = f"lan_watch.{entry.entry_id}"
    assert await hass.config_entries.async_unload(entry.entry_id)
    stored = hass_storage[key]["data"]
    assert stored["baseline_done"]
    assert stored["last_new_key"] == B[1]
    assert set(stored["devices"]) == {A[1], B[1]}
    events.clear()

    freezer.tick(timedelta(hours=1))
    scan.return_value = hosts(A)
    await setup(hass, entry)
    assert types(events) == [EVENT_DISCONNECTED]
    assert state(hass, "last_new_device").state == B[0]

    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert key not in hass_storage


async def test_ignore(
    hass: HomeAssistant, entry: MockConfigEntry, run_scan: Scan, events: list[Event]
) -> None:
    """Ignored devices are never reported, even if already known."""
    await setup(hass, entry)
    await run_scan(A, B)
    events.clear()
    hass.config_entries.async_update_entry(
        entry, options={**OPTIONS, "ignore": f"{B[1]}, 192.168.1.99"}
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    await run_scan(A, B, ("192.168.1.99", "00:00:00:00:00:99"))
    await run_scan(A, after=1000)
    assert events == []
    assert state(hass, "known_devices").state == "1"


async def test_actions(
    hass: HomeAssistant, entry: MockConfigEntry, run_scan: Scan, events: list[Event]
) -> None:
    """Devices can be acknowledged, renamed, forgotten and reset."""
    await setup(hass, entry)
    await run_scan(A)
    await run_scan(A, B, ("192.168.1.50", None))
    assert state(hass, "unacknowledged").state == "2"

    await call(hass, "rename_device", device="02-00-00-00-00-0B", name=" Phone ")
    assert entry.runtime_data.find_device(B[0]).label == "Phone"
    await call(hass, "rename_device", device=B[0], name="")
    assert entry.runtime_data.find_device(B[0]).label == B[0]

    await call(hass, "acknowledge", device="ip:192.168.1.50")
    assert state(hass, "unacknowledged").state == "1"
    await call(hass, "acknowledge", device="all")
    assert state(hass, "unacknowledged").state == "0"

    await call(hass, "forget_device", device=B[0])
    assert state(hass, "known_devices").state == "2"
    events.clear()
    await run_scan(A, B)
    assert types(events) == [EVENT_NEW_DEVICE]

    await call(hass, "reset_baseline", config_entry_id=entry.entry_id)
    assert state(hass, "known_devices").state == "0"
    assert state(hass, "last_new_device").state == "unknown"
    await run_scan(A, B)
    assert types(events) == [EVENT_BASELINE]


async def test_action_errors(
    hass: HomeAssistant, entry: MockConfigEntry, run_scan: Scan
) -> None:
    """Unknown and ambiguous targets are rejected."""
    other = MockConfigEntry(
        domain=DOMAIN, title="Other", options={**OPTIONS, "subnets": "192.168.1.0/25"}
    )
    other.add_to_hass(hass)
    await setup(hass, entry)
    await run_scan(A)

    async def error(action: str, **data: str) -> str | None:
        with pytest.raises(ServiceValidationError) as err:
            await call(hass, action, **data)
        return err.value.translation_key

    assert await error("acknowledge", device="1.2.3.4") == "unknown_device"
    assert await error("forget_device", device=A[0]) == "ambiguous_device"
    assert await error("scan_now", config_entry_id="nope") == "entry_not_loaded"
    await call(hass, "forget_device", device=A[0], config_entry_id=entry.entry_id)
    assert entry.runtime_data.find_device(A[0]) is None
    assert other.runtime_data.find_device(A[0]) is not None


async def test_reused_ip(
    hass: HomeAssistant, entry: MockConfigEntry, run_scan: Scan
) -> None:
    """An IP resolves to its most recent holder."""
    await setup(hass, entry)
    await run_scan(A)
    await run_scan((A[0], B[1]))
    assert entry.runtime_data.find_device(A[0]).key == Host(*B).key


@pytest.mark.parametrize(
    ("result", "expected"),
    [([("phone.lan.", "0")], "phone.lan"), (socket.gaierror, None)],
)
def test_reverse_lookup(result: Any, expected: str | None) -> None:
    """Only real names are used as hostnames."""
    with patch.object(
        coordinator.socket, "getnameinfo", side_effect=result
    ) as getnameinfo:
        assert REVERSE_LOOKUP("192.168.1.10") == expected
    getnameinfo.assert_called_once_with(("192.168.1.10", 0), socket.NI_NAMEREQD)


async def test_vendor(
    hass: HomeAssistant, entry: MockConfigEntry, run_scan: Scan, events: list[Event]
) -> None:
    """The manufacturer is known for globally unique MACs only."""
    await setup(hass, entry)
    await run_scan(A)
    events.clear()
    await run_scan(("192.168.1.2", "e8:48:b8:00:00:01"), B, ("192.168.1.50", None))
    vendors = {event.data["ip"]: event.data["vendor"] for event in events}
    assert "TP-Link" in vendors.pop("192.168.1.2")
    assert vendors == {B[0]: None, "192.168.1.50": None}
    devices = state(hass, "known_devices").attributes["devices"]
    assert "TP-Link" in devices[0]["vendor"]
