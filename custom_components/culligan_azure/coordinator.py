"""Polling coordinator for Culligan devices."""

from __future__ import annotations

import datetime
import logging
from collections.abc import Awaitable
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from . import capabilities, health, resin
from .api import CulliganApiClient, CulliganAuthError, CulliganError
from .const import CONF_FORCE_OFF, CONF_FORCE_ON, DOMAIN, ISSUE_CLOCK_WRONG

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
STORAGE_KEY = f"{DOMAIN}_resin_history"

# Resin fade is a multi-month signal. Sampling more than daily just fills the
# store with noise -- prune() thins to one per day anyway.
SAMPLE_INTERVAL_SECONDS = 6 * 3600


class CulliganCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Fetches every device's state in a single poll.

    /device/registry returns the device list AND the full telemetry object, so
    one request per cycle covers everything -- verified against the live API.
    /device/state is fetched additionally only for the `connected` flag, which
    registry reports less reliably.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: CulliganApiClient,
        scan_interval: int,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=datetime.timedelta(seconds=scan_interval),
            config_entry=entry,
        )
        self.client = client
        # {serial: [ {ts, gallons, regens}, ... ] } persisted across restarts.
        self._store: Store[dict[str, list[dict[str, float]]]] = Store(
            hass, STORAGE_VERSION, f"{STORAGE_KEY}_{entry.entry_id}"
        )
        self._resin_history: dict[str, list[dict[str, float]]] = {}
        self._history_loaded = False
        # Serials whose /device/data fallback is currently failing, so the
        # failure is logged once on loss and once on recovery, not every poll.
        self._fallback_failing: set[str] = set()
        # Repair issue ids currently raised, so each poll can clear the ones
        # that no longer apply without walking the whole issue registry.
        self._clock_issues: set[str] = set()

    async def async_load_history(self) -> None:
        """Load persisted resin samples. Must run before the first refresh."""
        stored = await self._store.async_load()
        if isinstance(stored, dict):
            for serial, samples in stored.items():
                if isinstance(samples, list):
                    self._resin_history[serial] = [
                        s for s in samples if isinstance(s, dict) and "ts" in s
                    ]
        self._history_loaded = True
        _LOGGER.debug("loaded resin history for %d device(s)", len(self._resin_history))

    def _record_resin_sample(self, serial: str, datapoints: dict[str, Any]) -> None:
        """Append a sample if enough time has passed since the last one."""
        sample = resin.make_sample(dt_util.utcnow().timestamp(), datapoints)
        if sample is None:
            return
        history = self._resin_history.setdefault(serial, [])
        if history and (sample["ts"] - history[-1]["ts"]) < SAMPLE_INTERVAL_SECONDS:
            return
        history.append(sample)
        self._resin_history[serial] = resin.prune(history)
        # Store writes are debounced by HA; this is cheap at one per 6h.
        self._store.async_delay_save(lambda: dict(self._resin_history), 30)

    async def _async_update_data(self) -> dict[str, Any]:
        """Return {serial: {"device": ..., "datapoints": ..., "health": ...}}."""
        try:
            devices = await self.client.async_get_devices()
        except CulliganAuthError as err:
            # Credentials genuinely rejected -- prompt the user to reauth rather
            # than retrying forever with a password that will never work.
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="auth_rejected",
                translation_placeholders={"error": str(err)},
            ) from err
        except CulliganError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="poll_failed",
                translation_placeholders={"error": str(err)},
            ) from err

        now_year = dt_util.now().year
        result: dict[str, Any] = {}

        for dev in devices:
            serial = dev.get("serialNumber")
            if not serial:
                continue
            datapoints = dev.get("properties") or {}
            if not datapoints:
                # Older firmware may not embed properties in registry.
                try:
                    datapoints = await self.client.async_get_datapoints(serial)
                except CulliganError as err:
                    if serial not in self._fallback_failing:
                        self._fallback_failing.add(serial)
                        _LOGGER.info("telemetry fetch failed for %s: %s", serial, err)
                    datapoints = {}
                else:
                    if serial in self._fallback_failing:
                        self._fallback_failing.discard(serial)
                        _LOGGER.info("telemetry fetch for %s recovered", serial)

            connected = dev.get("status", {}).get("connection", {}).get("online")
            if connected is None:
                try:
                    connected = (await self.client.async_get_state(serial)).get(
                        "connected"
                    )
                except CulliganError:
                    connected = None

            if datapoints:
                self._record_resin_sample(serial, datapoints)

            # Resin analysis lives inside the health dict so entity value
            # functions only ever need (datapoints, health).
            summary = health.summary(datapoints, now_year=now_year)
            # Which bypass readings to trust depends on the model.
            summary["bypass_measured"] = health.bypass_measured(dev)
            summary["resin"] = resin.analyse(self._resin_history.get(serial, []))
            summary["resin_lifetime_capacity"] = resin.capacity_per_cycle_lifetime(
                datapoints
            )
            expected = summary.get("expected_days_between_regens")
            summary["resin_cycle_age_years"] = resin.cycle_age_years(
                datapoints, expected
            )
            summary["resin_excess_cycles"] = resin.excess_cycles_lifetime(
                datapoints, expected
            )
            summary["resin_cycle_acceleration"] = resin.cycle_age_acceleration(
                datapoints, expected
            )

            # Which hardware this unit actually has. Recomputed every poll so
            # a capability that appears later (a dealer fitting an
            # Aqua-Sensor) brings its entities in without a reload.
            options = self.config_entry.options if self.config_entry else {}
            present = capabilities.resolve(
                datapoints,
                forced_on=options.get(CONF_FORCE_ON, []),
                forced_off=options.get(CONF_FORCE_OFF, []),
            )

            result[serial] = {
                "device": dev,
                "datapoints": datapoints,
                "connected": connected,
                "health": summary,
                "capabilities": {c.value for c in present},
            }

        if not result:
            raise UpdateFailed(translation_domain=DOMAIN, translation_key="no_devices")
        self._sync_clock_issues(result)
        return result

    @callback
    def _sync_clock_issues(self, result: dict[str, Any]) -> None:
        """Raise or clear the controller-clock repair, one per softener.

        The clock is user-fixable in a single click and nothing else corrects
        it, so it earns a repair with a fix flow rather than a problem sensor
        alone. Issues for softeners that no longer report a wrong clock, or
        that left the account, are cleared in the same pass.
        """
        entry_id = self.config_entry.entry_id if self.config_entry else ""
        raised: set[str] = set()
        for serial, payload in result.items():
            if payload["health"].get("clock_is_wrong") is not True:
                continue
            issue_id = f"{ISSUE_CLOCK_WRONG}_{serial}"
            raised.add(issue_id)
            device: dict[str, Any] = payload.get("device") or {}
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                issue_id,
                is_fixable=True,
                severity=ir.IssueSeverity.WARNING,
                translation_key=ISSUE_CLOCK_WRONG,
                translation_placeholders={"device": device.get("name") or serial},
                data={"entry_id": entry_id, "serial": serial},
            )
        for issue_id in self._clock_issues - raised:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
        self._clock_issues = raised

    async def async_flush_history(self) -> None:
        """Write the resin history now, superseding any pending delayed save.

        Called at unload so a delayed save cannot fire after the entry is
        gone - on removal that would recreate the store file just deleted.
        """
        await self._store.async_save(dict(self._resin_history))

    async def async_send_and_refresh(self, coro: Awaitable[Any]) -> None:
        """Await a command, then refresh.

        The API acknowledges commands without confirming the device acted, so a
        refresh is the only way to learn what actually happened. The device
        needs a moment to round-trip via Azure IoT Hub before the change shows.

        Raises HomeAssistantError, not UpdateFailed: these run inside entity
        actions and services, where UpdateFailed is the wrong contract and its
        message reaches the user untranslated.
        """
        try:
            await coro
        except CulliganAuthError as err:
            # Dead credentials fail every future command too - start reauth
            # rather than letting each press fail with the same message.
            if self.config_entry is not None:
                self.config_entry.async_start_reauth(self.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="auth_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        except CulliganError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        await self.async_request_refresh()


type CulliganConfigEntry = ConfigEntry[CulliganCoordinator]
