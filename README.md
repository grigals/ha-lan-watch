<picture>
  <source media="(prefers-color-scheme: dark)" srcset="custom_components/lan_watch/brand/dark_logo@2x.png">
  <img src="custom_components/lan_watch/brand/logo@2x.png" alt="LAN Watch" width="320">
</picture>

# LAN Watch

Home Assistant integration that scans your networks, keeps a persistent inventory of every device seen, and fires an event when a device appears for the first time. It works independently of the router and needs no external tools. Hostnames come from reverse DNS, mDNS or NetBIOS. Manufacturers are looked up offline from the MAC address.

Requires Home Assistant 2025.1 or newer.

## Installation

1. Go to **Settings → Marketplace → Add from link**, enter `grigals/ha-lan-watch` and select **Add**. On Home Assistant versions before 2026.11, add it in HACS as a custom repository of type *Integration*.
2. Install **LAN Watch** and restart Home Assistant.
3. Go to **Settings → Devices & services → Add integration → LAN Watch**.

Add one entry per network.

## Scan methods

| Method | Use for | Identity |
|---|---|---|
| ARP | Networks directly attached to the Home Assistant host. Containers need host networking. | MAC address |
| TCP | Routed networks, such as a remote site over VPN. Finds only hosts that answer on common ports. | MAC address if visible, otherwise IP address |

The first successful scan is the baseline: devices found are stored as known without individual events. The Home Assistant host itself is not listed in ARP mode.

## Events

| Event | Fired when |
|---|---|
| `lan_watch_new_device` | A device is seen for the first time |
| `lan_watch_device_connected` | A known device returns (if *Connection events* is on) |
| `lan_watch_device_disconnected` | A device has been away longer than *Consider home* (if *Connection events* is on) |
| `lan_watch_ip_changed` | A known device changes its IP address (adds `old_ip`) |
| `lan_watch_baseline` | The baseline is complete (`entry_id`, `site`, `count`) |

Device events contain `entry_id`, `site`, `key`, `mac`, `ip`, `hostname`, `name`, `vendor`, `random_mac`, `first_seen` and `last_seen`.

```yaml
alias: LAN Watch New Device
description: Sends a notification when a device is seen for the first time
triggers:
  - trigger: event
    event_type: lan_watch_new_device
conditions: []
actions:
  - action: persistent_notification.create
    data:
      title: New device on {{ trigger.event.data.site }}
      message: |
        {% set d = trigger.event.data -%}
        {% set t = as_timestamp(d.first_seen) -%}
        - Host: {{ d.name or d.hostname or 'unknown' }}
        - Vendor: {{ d.vendor or 'unknown' }}
        - IP: {{ d.ip }}
        - MAC: {{ d.mac or 'n/a' }}
        - Randomised MAC: {{ 'yes' if d.random_mac else 'no' }}
        - First seen: {{ t | timestamp_custom('%Y-%m-%d %H:%M') }}
mode: queued
max: 50
```

To use another channel, such as Telegram, replace the action and keep the message.

## Devices

Every device found gets its own Home Assistant device with a **LAN Watch** connectivity entity that is on while the device is online and off once it has been away longer than *Consider home*. The entity carries IP, MAC, hostname, vendor, first seen and last seen as attributes.

Devices are linked by MAC address. If another integration already has a device with that MAC, LAN Watch attaches its entity to it, so the name and area you set there are kept. Otherwise a new device is created, and you can set its area like any other. Forgetting or ignoring a device removes it.

## Sensors

Devices online, known devices, unacknowledged, last new device, last IP change and last scan. Device lists are available as attributes and are not recorded.

![LAN Watch sensors](docs/sensors.png)

## Speed test

Set *Speed test interval* (minutes, 0 turns it off) to measure the internet connection with Cloudflare's speed test (speed.cloudflare.com). Each run transfers about 35 MB and provides download, upload, ping and jitter sensors. Enable it on one network only, since every network with an interval runs its own test from the Home Assistant host.

## Actions

| Action | Effect |
|---|---|
| `lan_watch.scan_now` | Scan immediately |
| `lan_watch.run_speedtest` | Run the speed test now |
| `lan_watch.acknowledge` | Mark a device, or `all`, as known |
| `lan_watch.rename_device` | Set or clear a friendly name |
| `lan_watch.forget_device` | Delete a device, so it is reported as new when seen again |
| `lan_watch.reset_baseline` | Delete all devices and start over with the next scan |

`device` accepts a MAC address, an `ip:<address>` key or a current IP address.

## License

[MIT](LICENSE)
