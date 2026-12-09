# Reference

## Supported devices

Any softener that appears in the Culligan Connect app and is served by `uniapi.culliganiot.com`. Every device on the account becomes one Home Assistant device; a softener added to the account later appears on the next poll without a reload, and one that leaves the account disappears on the next poll that no longer lists it.

The device page carries the manufacturer, the model, the serial number and the valve controller's firmware as the software version. The Wi-Fi module runs its own separate firmware; that is in the diagnostics download, not on the device page, because it is firmware and not a hardware revision.

Tested on a `GBX1` (Smart HE 9") and a `GBX2`. Timed and permanent bypass transitions were measured on the GBX2. The Culligan Connect app also carries device classes for `Advantage`, `Mon`, `Sro` and `Nova`. Reports from those models are welcome.

Accessories are detected from the telemetry. A unit reports the same datapoints whether or not it has an Aqua-Sensor, a second tank, a chemical feed or an external filter; the ones for absent hardware read zero. Entities that only mean something with the hardware fitted are created only when it is detected, and the [options](configuration.md#options) can force a group on or off.

## Entities and actions

### Sensors

| Entity | Unit | Notes |
|---|---|---|
| Current flow rate | gal/min | |
| Water used today | gal | |
| Water used lifetime | gal | Diagnostic |
| Average daily use | gal | |
| Capacity remaining | gal | Aqua-Sensor units only; see [known limitations](#behavior-notes) |
| Working capacity | gal | Aqua-Sensor units only |
| Salt level | % | What you last told the unit; it has no salt sensor |
| Salt days remaining | d | |
| Regeneration time remaining | min | Counts down during a cycle. On a GBX2 it reads 0 otherwise, including during a bypass, and unknown while a timer runs on a unit that reports no valve position or unit status, since it could be timing a bypass. Other models show the raw position timer, except during a bypass the valve readings show |
| Days since last regeneration | d | |
| Last regeneration | timestamp | Stamped by the controller clock |
| Next regeneration | timestamp | Stamped by the controller clock |
| Regeneration interval (actual) | d | How often it really cycles |
| Regeneration interval (expected) | d | How often capacity and usage imply it should |
| Regeneration efficiency | % | Actual divided by expected |
| Excess regenerations per year | | Cycles beyond what is needed |
| Resin life remaining | years | Measured from capacity fade; see below |
| Resin capacity fade | % | Drop in gallons per cycle since tracking began |
| Capacity per regeneration | gal | Gallons treated per cycle, currently |
| Resin cycle age | years | Years of normal cycling the resin has experienced |
| Fault log entries | | Diagnostic |
| Days since service | d | Diagnostic |
| Hardness setting | gpg | Diagnostic |
| Wi-Fi signal | dBm | Diagnostic, disabled by default |
| Last power up | timestamp | Diagnostic, disabled by default |
| Regenerations lifetime | | Diagnostic, disabled by default |
| Capacity per regeneration (lifetime avg) | gal | Diagnostic, disabled by default |
| Aqua-Sensor ratio, Aqua-Sensor minimum | | Aqua-Sensor units only, diagnostic, disabled by default |

Disabled entities are still registered. Enable one from its entity settings (Settings, Devices & services, the softener, the entity, the cog, Enabled).

State attributes carry values. The explanation of each derived metric is under [Health metrics](#health-metrics) and [Resin life](#resin-life).

Units in the table are what the softener reports. The volume, duration, flow, timestamp and signal readings carry a device class, so a household set to metric sees litres and the rest converted to match; *Average daily use* does not, because it is gallons per day and no volume device class means that.

### Binary sensors

| Entity | Class | Notes |
|---|---|---|
| Connected | connectivity | Diagnostic |
| Away mode | | |
| Regenerating | | On while the position timer runs. Unknown until the unit reports it. On a GBX2 a bypass does not count, and it also reads unknown while a timer runs and the bypass state is unknown |
| Regeneration pending tonight | | |
| Aqua-Sensor auto rinse | | Aqua-Sensor units only, diagnostic |
| Over-regenerating | problem | Cycles more than twice as often as capacity and usage justify |
| Fault present | problem | Active error flags; most frequent code as an attribute |
| Resin replacement due | problem | Under one year of resin life on a confident trend |
| Service overdue | problem | Past 365 days since last service |
| Controller clock wrong | problem | The controller's clock is years out; see [troubleshooting](troubleshooting.md) |

### Controls

| Entity | Type | What it does |
|---|---|---|
| Away mode | switch | Vacation mode on or off |
| Bypass | switch | Turns a permanent bypass on or off, and off also ends a timed one. On a GBX2, turning it on during a timed bypass ends that first and starts the permanent one 5 s later, since the unit ignores a permanent bypass while a timed one runs. It goes by the last command until the unit reports it, or that kind of bypass, ends a bypass of unknown kind too (including when the unit newly reports the other kind than the pending start), and skips the start if another command comes in during the 5 s. Commands to one softener go out one at a time, in the order given. On a GBX2 it reads on during either kind of bypass, with attributes `mode` (`permanent` or `timed`) and `minutes_remaining` (timed only, as of the unit's last report). Other models read the `actual_state_dealer_bypass` flag first, and the valve readings when those show a bypass or the flag is not reported. After a command from the switch or the `bypass_timed` action, it shows the commanded state for up to 5 minutes, until the unit reports it. While bypassed the house receives unsoftened water |
| Salt level | number | Tell the unit how full the tank is after a refill: 0, 25, 50, 75 or 100 % |
| Regenerate now | button | Starts a cycle immediately. Uses salt and backwash water |
| Schedule regeneration | button | Regenerates at the next scheduled time |
| Refresh telemetry | button | Asks the unit to push fresh readings, then polls |
| Sync controller clock | button | Sets the controller clock to Home Assistant's local time |

Commands are acknowledged, not confirmed: a success from the cloud means it queued the request, not that the device acted. Every control refreshes afterwards so entities reflect what the device reports, not what was asked.

Salt level, Sync controller clock and the `culligan_azure.set_clock` action reprogram the controller and are for administrators. A signed-in user who is not an administrator gets an authorization error and nothing is sent. Automations and scripts run without a user and are unaffected. Away mode, bypass and regeneration are open to every user.

### Actions

Both actions name the softener by serial number. The serial is on the device page in Home Assistant and in the Culligan Connect app.

#### `culligan_azure.bypass_timed`

Bypass for a fixed number of minutes, after which the unit returns to softening on its own. While bypassed the house receives unsoftened water. On a GBX2 in a permanent bypass, the action ends that first and starts the timed one 5 s later, since the unit ignores a timed bypass while a permanent one runs. The same goes for a permanent bypass the switch has started that the unit has not reported yet, and for a bypass of unknown kind. If the off is accepted and the timed bypass is refused or times out, the error says the running bypass ended and the softener is going back into service. During a timed bypass it sends the new one as it is; whether the unit takes a new length then has not been tested.

| Field | Required | Description |
|---|---|---|
| `serial_number` | yes | The softener's serial, e.g. `GBX1-0000AA000W000000000` |
| `duration` | yes | 30, 60, 90, 120, or 180 minutes, the lengths the app offers. The action editor preselects 30, but a YAML or REST call must give it. The softener ignores other lengths (15, 45, and 240 were tested on a GBX2), so the action refuses them, along with a part minute such as 30.5 |

#### `culligan_azure.set_clock`

Sets the valve controller's clock to Home Assistant's current local time. The controller keeps its own clock, separate from the Wi-Fi module's NTP-synced one, and nothing else syncs it. The change is not visible until the device next powers up.

| Field | Required | Description |
|---|---|---|
| `serial_number` | yes | The softener's serial |

## Health metrics

The softener reports no health state of its own. These metrics are derived from the relationships between its readings.

- Regeneration efficiency is the actual interval between regenerations divided by the interval capacity and usage imply. 100 % means the unit regenerates exactly as often as its capacity implies; below 100 % means it regenerates more often than needed and is wasting salt and backwash water.
- Excess regenerations per year counts the cycles beyond what capacity and usage imply. Multiply by your salt dose and backwash volume per cycle for the annual waste.
- Over-regenerating fires when the efficiency falls under 50 %. That is usually a hardness, resin-capacity or flow-meter configuration problem.
- Resin cycle age is the years of *normal* cycling the resin has experienced, from the regeneration count alone. Compare it with the `calendar_age_years` attribute: a higher value means the resin is being cycled harder than it should be. It covers osmotic shock and backwash attrition only; oxidation by chlorine scales with treated volume, which regeneration frequency does not change, so this is an upper bound on accelerated ageing, not a total.

The Culligan Connect app shows none of these metrics.

### Resin life

The device exposes no resin-life datapoint, so this is derived from observed capacity fade. Each poll records cumulative treated volume and regeneration count; the difference between samples gives working capacity at that moment:

```
capacity_per_cycle = Δgallons / Δregenerations
```

A least-squares fit of that series against time gives the fade rate, extrapolated to 60 % of the observed baseline.

It needs history: roughly three weeks before it reports anything, and it keeps narrowing for months. Until then the resin sensors are unavailable and the `status` attribute on *Resin life remaining* says why:

| `status` | Meaning |
|---|---|
| `insufficient_data` | Fewer samples than a fit needs |
| `collecting` | Samples exist but the span is too short to extrapolate |
| `invalid_baseline` | The earliest samples show zero or negative capacity; the history is unusable until it is reset |
| `no_trend` | The samples do not fit a line; keeps collecting |
| `no_degradation_detected` | A flat trend; the sensor stays unavailable rather than claiming infinite life |
| `low_confidence` | A trend, but a noisy one; *Resin replacement due* reads off on it, never on |
| `ok` | A confident measured trend |
| `at_end_of_life` | The measured capacity has reached the 60 % floor |

Counter resets from a firmware reflash are detected and skipped. History is stored per config entry, thinned to one sample per day and capped at 400, dropping from the middle so the oldest baseline and newest reading always survive.

## Behavior notes

- Cloud only. The hardware offers no local interface; the integration depends on Culligan's API.
- `total_capacity` is read as gallons per cycle, which fits the observed values; Culligan documents no unit. If it is grains, the expected-interval figure scales, and the actual-vs-expected comparison keeps its shape.
- On a GBX2, bypass state is read from `valve_position_1` (5) and `unit_status_tank_1` (6), which must agree when both are reported. `actual_state_dealer_bypass` counts when set. It stays 0 through a bypass set from the app, so its 0 proves nothing. Every other model, the GBX1 included, still reads `actual_state_dealer_bypass` first, in case its protocol is different, until someone measures a bypass on it. It falls through to the GBX2 readings when they show a bypass the flag missed, or when the flag is not reported. The unit reports a change about one poll after a command, and a timed countdown can lag the app by several minutes.
- Capacity remaining needs an Aqua-Sensor. Without one the controller's derived capacity is 0 and the datapoint reads negative (-515 gal on the test unit), so the entity is not created on such a unit.
- The clock is write-only. No datapoint reports the controller's current time; a clock change is invisible until the device next powers up.
- Timestamps are the controller's. Last and next regeneration are stamped by the controller clock, so they are only as right as that clock is.
- Commands are acknowledged by the cloud, then entities show what the device reports on the next poll.
- Salt level is an input. The unit counts down from whatever you tell it; it has no salt sensor.
- Built against a GBX1; see [supported devices](#supported-devices).
