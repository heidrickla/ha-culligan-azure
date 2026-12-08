# Changelog

All notable changes to this integration are recorded here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), newest first, and the version numbers match `manifest.json`.

## [Unreleased]

### Changed

- Breaking: the `bypass_timed` action now takes only 30, 60, 90, 120, or 180 minutes, the lengths the app offers, from a list. An automation or script that passes any other length, or a part minute, now fails with an invalid-data error instead of reporting success. On a GBX2 the cloud accepted 15, 45, and 240, but the softener never entered bypass, so those calls never worked.
- The Bypass switch shows the commanded state for up to 5 minutes after a command, until the unit reports it. The unit reports a change about one poll later, and until then a second press repeated the command instead of reversing it. A timed bypass started in that time replaces the switch's command. After an on and then an off, it shows off until the unit has reported both, so a report from before the commands cannot end it early. At 5 minutes it returns to the reported state without waiting for the next poll.
- Requires Home Assistant 2026.9.0. The integration imports probatio, the schema library Home Assistant replaced voluptuous with in 2026.9, instead of relying on Home Assistant aliasing `voluptuous` to it at startup.
- Tests run against Home Assistant 2026.10.4 (pytest-homeassistant-custom-component 0.13.375), and look devices up with `async_get_devices` and `async_get_device_by_identifier`, since `async_get_device` raises there.

### Fixed

- A request to the cloud that times out now fails with the integration's own error, as other connection failures do. It raised a bare TimeoutError, which a command showed untranslated.
- On a GBX2, turning the Bypass switch on during a timed bypass now makes it permanent, and `bypass_timed` during a permanent bypass now starts the timer. The unit ignores either command while the other kind of bypass runs, so the integration ends the running one first and sends the new one 5 s later. Both were tested on a GBX2: the command alone changed nothing, and with the off first it worked. The switch reads on throughout. The running kind is the one last commanded until the unit reports it, so a timed bypass right after the switch turned on still ends the permanent one first. A bypass whose kind the unit does not report is ended too. A command sent during the 5 s gap replaces the start, which is then not sent. Bypass commands to one softener go out one at a time, in the order given, so the cloud queues them in that order. Whether to end the running bypass is decided when the start's turn comes, so a refused off ahead of it is taken into account. A report counts only for commands already sent, and a report of the other kind of bypass does not count for a start: the kind is then unknown, so the next start ends the running bypass first. A report the unit was already giving when the start was recorded does not count as that. If the off is accepted and the new start is refused or times out, the error says the running bypass ended and the softener is going back into service.
- The Bypass switch reads the bypass the unit is in. It read `actual_state_dealer_bypass`, which stays 0 through a bypass set from the app. It now reads `valve_position_1` (5) and `unit_status_tank_1` (6), measured on a GBX2. It reads on during a timed bypass too, with `mode` and `minutes_remaining` attributes. Every other model, the GBX1 included, still reads the dealer flag and the raw position timer first, in case its protocol is different, since nobody has measured a bypass on one yet. It falls through to the GBX2 readings when they show a bypass the flag missed, or when the flag is not reported.
- On a GBX2, Regenerating no longer reads on during a bypass, and Regeneration time remaining reads 0 instead of the bypass timer or 4294967295.
- On a GBX2, an `actual_state_dealer_bypass` of 0 on its own no longer reads as "not bypassed": it stays 0 through a bypass set from the app. With no valve position or unit status reported, Bypass reads unknown, and so do Regenerating and Regeneration time remaining while the timer runs.
- When both `valve_position_1` and `unit_status_tank_1` are reported, both must say bypass, so a regeneration step that shares one code with bypass cannot read as one.
- Readings of `nan` or `inf` are treated as missing.

## [0.3.5] - 2026-12-03

### Changed

- The README opens with a docs, license and requirements table, the setup screenshot and a three-step quick start with the expected result of each step. Its stale Windows test remarks are removed, and "Known limitations" is now "Behavior notes".
- The setup screenshot is retaken on Home Assistant 2026.11.
- `docs/development.md` holds the contribution rules.

## [0.3.4] - 2026-10-30

### Changed

- The README's Installation starts with the My Home Assistant buttons that open this repository in HACS and start the setup, then the setup screen. The repository is in the HACS default list, so the custom-repository step is gone.
- Only `translations/en.json` ships; `strings.json` is removed. `tools/validate_local.py` reads `translations/en.json` and refuses a `strings.json` or a `[%key:...]` reference.
- The README, the brand notes and this changelog carry no bold emphasis.

## [0.3.3] - 2026-10-22

### Changed

- The `culligan_azure.set_clock` action registers as an administrator action. The Sync controller clock button and the Salt level number refuse a signed-in user who is not an administrator. Automations and scripts are unaffected; away mode, bypass and regeneration stay open to every user.
- A refused login or command reports the response's error code and message only.
- `.gitignore` lists `AGENTS.md`, `CONTRIBUTING.md` and `.cursorrules`.

## [0.3.2] - 2026-10-01

### Changed

- Requires Home Assistant 2026.8.0. A softener that leaves the account has its device removed with `async_remove_device`; the `remove_config_entry_id` parameter it replaces is removed in Home Assistant 2027.8.

## [0.3.1] - 2026-09-29

### Changed

- The `bypass_timed` action's duration field states its range, 1 to 1440 minutes, beside the durations the app offers.
- The README and `docs/culligan_azure_api.md` state current facts only. The API document's auth summary matches the measured behaviour: login repeated on 401, no refresh token.

### Development

- The forge's hassfest job uses the same action pin as GitHub's.

## [0.3.0] - 2026-09-04

Home Assistant 2026.3.0 is now the minimum. That is the first release which serves an integration's own brand images, and this integration's icon and logo ship in-repo; on anything older the icon was a placeholder.

### Added

- A repair for a wrong controller clock, one per softener, with a Fix button that sets the clock to Home Assistant's local time. It clears itself on the poll that shows the clock right or the softener gone, and stays open if the command is refused. Deleting the entry closes any repairs it raised.
- Device classes on the readings that had none: duration on the day and minute sensors, stored volume on the gallon readings. A household set to metric now sees these converted rather than raw gallons and days. *Average daily use* keeps none: it is gallons per day, and no volume device class means that.
- Manual device deletion. A softener the account no longer lists can be removed from the integration page; one the account still returns is refused, so a live device cannot be deleted from under its own entities.
- Every action, option and config-flow field, removal instructions, example automations, use cases and troubleshooting in the README.
- An offline validator (`tools/validate_local.py`) that checks the manifest, translations, icons, actions, exceptions and the quality scale against the pinned rule list, and refuses a rule filed `done` whose mechanism is not in the tree.

### Changed

- A softener that leaves the account is now removed on the poll that loses it. Previously that check ran once at setup, so a sold or re-registered unit kept its device and entities until the next restart. A failed poll still removes nothing: an empty result is a failed read, not an emptied account.
- Passwords are entered through a password field in every flow. Reconfigure no longer prefills the stored password; leave the field blank to keep it.
- Setup and poll failures are translated. `ConfigEntryAuthFailed`, `UpdateFailed` and every action error now carry a translation key instead of an English message assembled in code.
- The `/device/data` fallback for firmware that omits telemetry logs once when it starts failing and once when it recovers, instead of on every poll.
- The valve controller's firmware is reported as the device's software version, and the Wi-Fi module's firmware moved to diagnostics. It was previously reported as a hardware version, which it is not.
- Diagnostics now carry the connection state, model, both firmware versions, the capability verdicts with the readings behind each one and the derived health values, still with no credentials and no serial numbers.
- Commands go out one at a time per softener (`PARALLEL_UPDATES = 1` on the button, number and switch platforms); previously any number could be in flight at once.
- Entities take their icon from their device class where one fits; icons are kept only where several entities on a device page would otherwise look alike.
- *Wi-Fi signal*, *Last power up*, *Regenerations lifetime*, *Capacity per regeneration (lifetime avg)* and both raw Aqua-Sensor readings (*Aqua-Sensor ratio* and *Aqua-Sensor minimum*) are now registered disabled by default, so a fresh install no longer gets those six entities. Enable one from Settings, Devices & services, the softener, the entity, the cog, *Enabled*. The default applies when an entity is first registered, so an existing install keeps the ones it already has.

### Removed

- The paragraphs of English explanation that shipped as state attributes are gone: `interpretation` on *Regeneration efficiency* and *Resin cycle age*, `note` on *Excess regenerations per year* and *Resin capacity fade*, `method` on *Resin life remaining*, and `meaning` on *Over-regenerating* and *Controller clock wrong*. Attributes are for values; those explanations are in the README now, where they can be read once and translated. A template or automation reading one of them, such as `state_attr('sensor.softener_resin_life_remaining', 'method')`, now gets `None`. The numeric attributes on the same entities (`actual_days_between_regens`, `expected_days_between_regens`, `baseline_capacity`, `current_capacity`, `status`, `samples`, `last_power_up_time` and the rest) are unchanged.

### Fixed

- The bypass switch read the raw datapoint for truthiness, so a telemetry value of `"0"` (this API returns numbers as strings on some fields) reported the house as bypassed. It now reads the number.
- *Regenerating* reported off when the softener had not sent its position timer at all. It reports unknown until the timer arrives.
- *Resin replacement due* no longer fires on a low-confidence trend, which is what the README always described.
- The reconfigure flow accepted credentials for a different account in one branch; it now aborts and asks you to add that account as its own entry.
- The second README inside the component folder, which shipped to every install and pointed at a protocol document that does not exist, is gone. The one at the repository root is the only one.

### Development

- The GitHub `Tests` workflow runs the Home Assistant suite, `mypy --strict` with Home Assistant installed, the offline validator and `ruff` on every push, and fails under 95% test coverage, in total and for every module on its own, checked by `tools/check_module_coverage.py`, because an aggregate gate lets one thinly covered platform hide behind the rest.
- `api.py` is covered against a local HTTP server, including the reactive re-authentication on 401 and its one-retry limit.
- `mypy` runs strict with nothing switched back off; the run is scoped to the integration by `pyproject.toml` rather than by a per-module relaxation. Two went for the same reason: `follow_imports = "silent"`, then `disable_error_code = ["import-not-found", "import-untyped"]`. With Home Assistant installed the run passes identically without either, and `import-untyped` is the code `ignore_missing_imports` suppresses, so keeping it was that relaxation under another name. `tools/validate_local.py` now refuses `strict-typing` filed done if either shape comes back.

Earlier in this version, before the work above: the integration was rebuilt to the Integration Quality Scale. It brought coordinator state on `entry.runtime_data`, actions registered once at component setup so an automation calling one while the entry is unloaded gets a translated refusal, a reconfigure flow, and accessory detection so a unit without an Aqua-Sensor, a second tank, a chemical feed or an external filter no longer gets entities reporting zero (or, for *Capacity remaining*, a confident negative number).

## [0.1.0] - 2026-08-12

First working version: cloud polling of `uniapi.culliganiot.com`, one device per softener, the derived health metrics, the resin-life estimate, and the controls and actions the Culligan Connect app exposes.
