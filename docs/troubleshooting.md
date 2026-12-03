# Troubleshooting

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| "Invalid email or password." | The Culligan cloud rejected the sign-in. Try the same credentials in the Culligan Connect app; if they work there, the API returned an unexpected status. Enable debug logging and open an issue. |
| "Could not reach the Culligan API." | Network or a Culligan outage. The integration keeps retrying on its own; nothing to do unless it persists. |
| "Sign-in worked but no devices are registered to this account." | The account has no softener paired. Pair it in the Culligan Connect app first. |
| The entry shows "Polling the Culligan cloud failed" | A poll failed and the entry is retrying. If it lasts, check the app still works. |
| Re-authentication keeps being requested | The password changed, or Culligan invalidated the session. Enter the current app password once. |
| Capacity remaining, Working capacity or the Aqua-Sensor entities are missing | The unit reported no Aqua-Sensor readings, so those entities were not created. If the hardware is fitted, add Aqua-Sensor under Always show in the options. |
| Controller clock wrong is on | A repair appears under Settings, System, Repairs; Fix sets the clock. Pressing Sync controller clock or calling `culligan_azure.set_clock` does the same thing. The controller has no datapoint for its current time, so the sensor and the repair clear only after the unit next powers up; the `last_power_up_time` attribute shows the stamp being judged. |
| Regenerating shows unknown | The unit has not reported the position timer yet. It becomes on or off with the next poll that includes it. |
| Resin sensors are unavailable | Expected for the first weeks; the `status` attribute on Resin life remaining says which stage the history is at (see [resin life](reference.md#resin-life)). |
| Wi-Fi signal is not there | It is registered disabled; enable it from the entity's settings. |

Debug logging: add this to `configuration.yaml` and restart, or use Enable debug logging on the integration page:

```yaml
logger:
  logs:
    custom_components.culligan_azure: debug
```

Download diagnostics from the integration page when opening an issue; they contain no credentials or serial numbers.
