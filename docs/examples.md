# Examples

## Quick start from install to first action

| Step | Action | Result |
|---|---|---|
| 1 | Press [![Open your Home Assistant instance and open this repository in HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=heidrickla&repository=ha-culligan-azure&category=integration), choose Download, restart Home Assistant | Culligan (Azure) is listed under Add integration |
| 2 | Press [![Open your Home Assistant instance and start setting up Culligan (Azure).](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=culligan_azure), enter the Culligan Connect email and password | One device per softener appears with its sensors, switches and buttons |
| 3 | Developer tools, Actions, run `culligan_azure.bypass_timed` with `serial_number` set to the serial on the device page and `duration` 30 | The Bypass switch turns on, then off after 30 minutes |

## Examples

Salt is low:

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

Over-regenerating, which the vendor app never mentions:

```yaml
alias: Softener over-regenerating
triggers:
  - trigger: state
    entity_id: binary_sensor.softener_over_regenerating
    to: "on"
    for: "24:00:00"
actions:
  - action: persistent_notification.create
    data:
      title: Softener is over-regenerating
      message: >
        Regenerating every
        {{ states('sensor.softener_regeneration_interval_actual') }} days
        against an expected
        {{ states('sensor.softener_regeneration_interval_expected') }}.
        Check the hardness and capacity settings.
```

Bypass while the irrigation runs, using the action:

```yaml
alias: Bypass softener for irrigation
triggers:
  - trigger: state
    entity_id: switch.irrigation
    to: "on"
actions:
  - action: culligan_azure.bypass_timed
    data:
      serial_number: GBX1-0000AA000W000000000
      duration: 90
```

Entity ids follow the device name; these assume a softener named "Softener".

## Use cases

- Know when to buy salt from the days-remaining figure rather than by lifting the lid.
- Catch a unit that a dealer left over-regenerating, which costs salt and water every day and is invisible in the app.
- Bypass automatically for irrigation or pool filling so softened water is not wasted on the garden.
- Track resin condition over months and plan a resin change before hardness breakthrough.
- Keep the controller clock right, so regeneration happens at the programmed hour rather than whenever the drifted clock thinks 2 a.m. is.
