# Configuration

## Installation

[![Open your Home Assistant instance and open this repository in HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=heidrickla&repository=ha-culligan-azure&category=integration)

1. Press the button above, then Download in HACS, and restart Home Assistant when it asks.
2. Press this button to start the setup:

[![Open your Home Assistant instance and start setting up Culligan (Azure).](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=culligan_azure)

The setup is one screen:

1. Culligan account: enter the email address and password you use in the Culligan Connect app, and press Submit. Every softener on the account is added.

Without the buttons: in HACS, search for Culligan (Azure), download it and restart; then Settings, Devices & services, Add integration, Culligan (Azure). Manual install: copy `custom_components/culligan_azure/` into your configuration's `custom_components` folder and restart.

There is no discovery to wait for. The softener has no local interface, so nothing on the network announces it.

Requires Home Assistant 2026.9.0 or newer, the first release with probatio, the schema library the integration imports. A device belongs to one config entry from 2026.8, and a softener that leaves the account has its device removed with `async_remove_device`, the call that replaces the config-entry parameters removed in 2027.8. The brand images ship in-repo, which Home Assistant serves from 2026.3.

### Installation parameters

| Field | Description |
|---|---|
| Email | The email address of your Culligan Connect app account |
| Password | The password for that account |

The flow signs in and lists the account's devices before creating the entry, so a wrong password, an unreachable API or an account with no softeners is reported on the form. One entry per account; adding the same email twice is refused.

## Options

Settings, Devices & services, Culligan (Azure), Configure.

| Option | Default | Description |
|---|---|---|
| Polling interval (seconds) | 120 | How often to poll the Culligan cloud, 30 to 3600. A softener changes slowly and the API is undocumented, so the default is gentle |
| Always show | none | Hardware groups to treat as fitted even when nothing in the telemetry says so: Aqua-Sensor, Second tank, Chemical feed, External filter |
| Never show | none | Hardware groups to hide even if detected. Takes precedence over Always show |

Detection reads a group as present as soon as any of its datapoints reports a non-zero value, so the overrides are only for a unit the rule gets wrong. Changing any option reloads the entry.

## Reconfiguring and re-authentication

Reconfigure (the entry's menu, Reconfigure) changes the password, or corrects the email address, of the same account. Leave the password blank to keep the stored one. Credentials for a different account are refused; add that account as a new entry instead.

When Culligan rejects the stored credentials, after a password change for example, the entry asks for the new password and reloads once it is accepted. Nothing else needs to be done.

## Repairs

Some conditions are worth more than a sensor because you can fix them in one click. They appear under Settings, System, Repairs.

| Repair | When it appears | What Fix does |
|---|---|---|
| *The controller clock is wrong* | The softener's last power-up stamp is in the future, or two or more years in the past | Sets the valve controller's clock to Home Assistant's local time |

The valve controller keeps its own clock, separate from the Wi-Fi module's NTP-synced one, and nothing syncs it, which is why it drifts and why setting it is a manual command.

The clock repair is raised per softener and clears itself on the poll that shows the clock right, or that shows the softener has left the account. If the command is refused (the unit is offline, for example), the repair stays open rather than reporting a fix that did not happen. Rejected credentials do not raise a repair of their own: they start re-authentication, which Home Assistant already surfaces on the integration page.

## Removing a softener

A softener sold, moved to another account or deleted in the Culligan Connect app disappears from Home Assistant on the next poll that no longer lists it, along with its entities. A poll that fails removes nothing: an empty result is a failed read, not an emptied account.

If polls keep failing and a device you no longer have is still listed, open it on the integration page and choose Delete. Home Assistant refuses that for a softener the account still returns, so a live device cannot be deleted from under its own entities.

## Removing the integration

1. Settings, Devices & services, Culligan (Azure): open the entry's menu and choose Delete. This removes the devices and entities, closes any repairs it raised, and deletes the entry's resin-history store from `.storage`, so the measured resin trend is gone with it.
2. If you no longer want the code: in HACS, open Culligan (Azure) and choose Remove, or delete `config/custom_components/culligan_azure/` by hand. Restart Home Assistant.

Nothing is changed on the softener or in the Culligan account.
