# Swidget — Home Assistant Custom Integration

Home Assistant custom integration for [Swidget](https://swidget.com) smart home devices (outlets, switches, dimmers, timer switches). Built on top of the [`python-swidget`](https://pypi.org/project/python-swidget/) SDK for local control over HTTP and websockets.

## Features

- Local control — no cloud required
- Realtime state updates via websockets
- SSDP autodiscovery
- Supports the full Swidget device lineup:
  - Outlets
  - Switches
  - Dimmers
  - Timer switches
  - Panasonic ERV / fan controllers (FV-05/15/20, Intelli-Balance IB150/IB160)

ERV models expose different sensor complements (e.g. an IB150 without an indoor
temperature sensor still declares `indoors` in its summary). The firmware reports
an absent or currently unreadable sensor as `127` (`0x7F`) or `255` (`0xFF`) — this
also happens to all temperature readings while the ERV is off/standby. The
integration shows the entity as unavailable instead of publishing the sentinel as
127 °C / 255 %.

Beyond the core controls, the ERV surface includes duty-cycle control, child
lock, power averages, Wi-Fi diagnostics (SNR / ping / packet loss), device
automations visibility, restart/identify/factory-reset buttons, and the
firmware's advanced configuration flags (LED, reporting, power save, logging,
timezone/location, and device name). Diagnostics and rarely-used configuration
entities are registry-disabled by default; enable them from the entity settings
when needed.

### Advanced: raw commands

`swidget.send_raw` sends a raw passthrough command to a host component:

```yaml
action: swidget.send_raw
data:
  device_id: <device registry id>
  command: "C,G,6"
  # component: "0"   # optional; defaults to the first component with raw
```

This reaches appliance commands the high-level API does not expose. Treat it as
a diagnostic escape hatch — malformed commands can leave the appliance in an
unexpected state.

## Installation

### HACS (recommended)

1. Open HACS in Home Assistant.
2. Go to **Integrations** → **⋮** → **Custom repositories**.
3. Add this repository's URL with category **Integration**.
4. Install **Swidget** from the HACS integrations list.
5. Restart Home Assistant.

### Manual

1. Copy `custom_components/swidget/` into your Home Assistant `config/custom_components/` directory.
2. Restart Home Assistant.

## Configuration

After installation, add the integration via **Settings → Devices & Services → Add Integration → Swidget**. Discovered devices will be offered automatically; otherwise enter the device's host and credentials manually.

You will need:
- Device host/IP
- Token name (header)
- Secret key

## Development

This integration depends on [`python-swidget`](https://github.com/swidget/python-swidget). The library lives at `../python-swidget` relative to this repo during local development.

## License

GPL-3.0-or-later
