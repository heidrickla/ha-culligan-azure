# Culligan (Azure) for Home Assistant

[![Tests](https://github.com/heidrickla/ha-culligan-azure/actions/workflows/tests.yml/badge.svg)](https://github.com/heidrickla/ha-culligan-azure/actions/workflows/tests.yml) [![Validate](https://github.com/heidrickla/ha-culligan-azure/actions/workflows/validate.yml/badge.svg)](https://github.com/heidrickla/ha-culligan-azure/actions/workflows/validate.yml) [![hacs](https://img.shields.io/badge/HACS-default-41BDF5.svg)](https://hacs.xyz) [![License](https://img.shields.io/badge/license-GPL--3.0-blue.svg)](LICENSE)

Monitor and control a Culligan water softener on the Azure IoT backend (`culliganiot.com`) from Home Assistant: salt, water use, regeneration, bypass, and resin and regeneration health the Culligan Connect app does not show.

![Culligan softener device page with salt level, controls, water use and regeneration readings](docs/images/device.png)

The Home Assistant device page shows example readings.

## Install

[![Open your Home Assistant instance and open this repository in HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=heidrickla&repository=ha-culligan-azure&category=integration)

Press the button, choose Download, and restart Home Assistant when it asks.

Manual install: copy `custom_components/culligan_azure/` into your configuration's `custom_components` folder and restart.

Then start the setup:

[![Open your Home Assistant instance and start setting up Culligan (Azure).](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=culligan_azure)

## Requirements

| Need | Detail |
|---|---|
| Device | A Culligan softener served by `uniapi.culliganiot.com`. Tested on GBX1 (Smart HE 9") and GBX2. See [supported devices](docs/reference.md#supported-devices). |
| Account | A Culligan Connect app account with the softener paired to it. |
| Network | Internet access to Culligan's cloud; the softener has no local interface. |
| Home Assistant | 2026.9.0 or newer. |

## Setup

| Field | What to enter |
|---|---|
| Email | The email address of your Culligan Connect app account. |
| Password | The password for that account. |

Every softener on the account is added as one device.

After setup, Configure (Settings, Devices & services, Culligan (Azure)) offers:

- Polling interval: 30 to 3600 seconds, default 120.
- Always show: hardware groups to treat as fitted (Aqua-Sensor, Second tank, Chemical feed, External filter).
- Never show: hardware groups to hide even if detected.

Reconfigure changes the password or corrects the email of the same account.

![The Culligan account setup screen asking for the email and password](docs/images/setup.png)

## What you get

On a GBX2, starting a timed bypass during a permanent bypass, or switching from timed to permanent, ends the current bypass before starting the new one. Existing automations that call `culligan_azure.bypass_timed` must use one of the durations listed below.

| Kind | Name | What it shows or does |
|---|---|---|
| sensor | Current flow rate, Water used today, Average daily use | Water use. |
| sensor | Salt level, Salt days remaining | Salt as you last set it, and how long it lasts. |
| sensor | Last regeneration, Next regeneration, Regeneration time remaining, Days since last regeneration | Regeneration timing. |
| sensor | Regeneration efficiency, Regeneration interval (actual and expected), Excess regenerations per year | Whether the unit regenerates more often than it needs to. |
| sensor | Resin life remaining, Resin capacity fade, Capacity per regeneration, Resin cycle age | Resin condition measured from capacity fade. |
| sensor | Capacity remaining, Working capacity | Aqua-Sensor units only. |
| sensor | Fault log entries, Days since service, Hardness setting, Wi-Fi signal and others | Diagnostics; some disabled by default. |
| binary sensor | Connected, Away mode, Regenerating, Regeneration pending tonight | Device state. |
| binary sensor | Over-regenerating, Fault present, Resin replacement due, Service overdue, Controller clock wrong | Problems worth acting on. |
| switch | Away mode, Bypass | Vacation mode; permanent bypass. Off ends either kind of bypass. Bypass reads on during a timed bypass too, with the minutes left as an attribute. |
| number | Salt level | Tell the unit how full the tank is after a refill (admin). |
| button | Regenerate now, Schedule regeneration | Regenerate immediately or at the next scheduled time. |
| button | Refresh telemetry | Asks the unit to push fresh readings. |
| button | Sync controller clock | Sets the controller clock to Home Assistant's time (admin). |
| action | `culligan_azure.bypass_timed` | Bypass for 30, 60, 90, 120, or 180 minutes, then return to softening. |
| action | `culligan_azure.set_clock` | Sets the controller clock (admin). |
| repair | The controller clock is wrong | Fix sets the clock. |

Admin means a signed-in user who is not an administrator gets an authorization error; automations and scripts run it. Every entity, metric and attribute is described in [docs/reference.md](docs/reference.md).

## Example

Get a notification a week before the salt runs out:

```yaml
alias: Softener salt low
triggers:
  - trigger: numeric_state
    entity_id: sensor.softener_salt_days_remaining
    below: 7
actions:
  - action: notify.notify
    data:
      message: >
        The softener has {{ states('sensor.softener_salt_days_remaining') }}
        days of salt left.
```

## Documentation

| Page | Covers |
|---|---|
| [docs/configuration.md](docs/configuration.md) | Installation, options, reconfigure, repairs, removing a softener or the integration |
| [docs/reference.md](docs/reference.md) | Supported devices, every entity and action, health metrics, resin life, behavior notes |
| [docs/examples.md](docs/examples.md) | Automations and use cases |
| [docs/troubleshooting.md](docs/troubleshooting.md) | Symptoms and fixes, debug logging, diagnostics |
| [docs/how-it-works.md](docs/how-it-works.md) | Why this exists, polling and sign-in |
| [docs/culligan_azure_api.md](docs/culligan_azure_api.md) | The cloud API write-up |
| [docs/development.md](docs/development.md) | Tests, checks and contributing |
| [Issues](https://github.com/heidrickla/ha-culligan-azure/issues) | Bug reports and requests |
| [CHANGELOG.md](CHANGELOG.md) | Changes by version |
| [LICENSE](LICENSE) | GPL-3.0 |

Not affiliated with, endorsed by, or supported by Culligan. "Culligan" is used only to identify the hardware this integration works with. The API is undocumented and may change without notice.
