"""Constants for LAN Watch."""

from typing import Final

DOMAIN: Final = "lan_watch"

# Suffixes of the service devices that keep the entities of a network apart.
GROUP_DEVICES: Final = "_devices"
GROUP_SPEEDTEST: Final = "_speedtest"

CONF_CONNECTION_EVENTS: Final = "connection_events"
CONF_CONSIDER_HOME: Final = "consider_home"
CONF_IGNORE: Final = "ignore"
CONF_INTERNET_INTERVAL: Final = "internet_interval"
CONF_MAX_HOSTS: Final = "max_hosts"
CONF_SPEEDTEST_INTERVAL: Final = "speedtest_interval"
CONF_SUBNETS: Final = "subnets"

METHOD_ARP: Final = "arp"
METHOD_TCP: Final = "tcp"
METHODS: Final = [METHOD_ARP, METHOD_TCP]

DEFAULT_CONSIDER_HOME: Final = 300
DEFAULT_NAME: Final = "LAN Watch"
DEFAULT_SCAN_INTERVAL: Final = 120
MIN_SCAN_INTERVAL: Final = 30
MAX_SCAN_INTERVAL: Final = 3600
MAX_CONSIDER_HOME: Final = 86400
DEFAULT_INTERNET_INTERVAL: Final = 10
MAX_INTERNET_INTERVAL: Final = 3600
DEFAULT_MAX_HOSTS: Final = 1024
MIN_MAX_HOSTS: Final = 1
MAX_MAX_HOSTS: Final = 65534
DEFAULT_SPEEDTEST_INTERVAL: Final = 360
MAX_SPEEDTEST_INTERVAL: Final = 10080

EVENT_BASELINE: Final = "lan_watch_baseline"
EVENT_CONNECTED: Final = "lan_watch_device_connected"
EVENT_DISCONNECTED: Final = "lan_watch_device_disconnected"
EVENT_IP_CHANGED: Final = "lan_watch_ip_changed"
EVENT_MAC_CHANGED: Final = "lan_watch_mac_changed"
EVENT_NEW_DEVICE: Final = "lan_watch_new_device"

STORAGE_VERSION: Final = 1
