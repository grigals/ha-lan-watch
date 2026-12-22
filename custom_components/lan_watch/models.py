"""Data models of LAN Watch."""

from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Final, Self

import aiooui

from .scanner import Host

IP_HISTORY_SIZE: Final = 5


@dataclass(slots=True, kw_only=True)
class Device:
    """A device in the inventory."""

    mac: str | None
    ip: str
    ip_history: list[str] = field(default_factory=list)
    hostname: str | None = None
    dns_checked_ip: str | None = None
    name: str | None = None
    random_mac: bool = False
    acknowledged: bool = False
    first_seen: datetime
    last_seen: datetime
    # Identifies the entity. Unlike the key, it survives a change of MAC address.
    uid: str = ""

    def __post_init__(self) -> None:
        """Use the first key as the identifier."""
        self.uid = self.uid or self.key

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Self:
        """Create a device from stored data."""
        return cls(
            **{
                **data,
                "first_seen": datetime.fromisoformat(data["first_seen"]),
                "last_seen": datetime.fromisoformat(data["last_seen"]),
            }
        )

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON serialisable representation."""
        return {
            **asdict(self),
            "first_seen": self.first_seen.isoformat(),
            "last_seen": self.last_seen.isoformat(),
        }

    @property
    def key(self) -> str:
        """Return the device identity."""
        return Host(self.ip, self.mac).key

    @property
    def label(self) -> str:
        """Return the display name."""
        return self.name or self.hostname or self.ip

    @property
    def vendor(self) -> str | None:
        """Return the manufacturer. Randomised MACs do not have one."""
        if self.mac is None or self.random_mac:
            return None
        return aiooui.get_vendor(self.mac)

    def set_ip(self, ip: str) -> None:
        """Set the current IP, keeping the last distinct addresses."""
        self.ip = ip
        history = [item for item in self.ip_history if item != ip]
        self.ip_history = [*history, ip][-IP_HISTORY_SIZE:]


@dataclass(frozen=True, slots=True)
class IpChange:
    """An IP address change of a device."""

    key: str
    old_ip: str
    new_ip: str
    changed: datetime

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Self:
        """Create a change from stored data."""
        return cls(**{**data, "changed": datetime.fromisoformat(data["changed"])})

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON serialisable representation."""
        return {**asdict(self), "changed": self.changed.isoformat()}


@dataclass(frozen=True, slots=True)
class ScanInfo:
    """Details of the last completed scan."""

    finished: datetime
    duration: float
    hosts_scanned: int
    method: str
