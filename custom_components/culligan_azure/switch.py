"""Switches: away mode and bypass."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import CulliganConfigEntry, CulliganCoordinator
from .discovery import async_add_new_devices
from .entity import CulliganEntity
from .health import (
    as_number,
    bypass_minutes_remaining,
    bypass_mode,
    bypassed_on,
    whole,
)

# Reads come from the coordinator; commands go to the cloud one at a time.
PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: CulliganConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_new_devices(
        entry,
        coordinator,
        async_add_entities,
        lambda serial: (
            CulliganAwayModeSwitch(coordinator, serial),
            CulliganBypassSwitch(coordinator, serial),
        ),
    )


class CulliganAwayModeSwitch(CulliganEntity, SwitchEntity):
    """Vacation / away mode. Verified: awayMode.set {"active": 0|1}."""

    _attr_translation_key = "away_mode"

    def __init__(self, coordinator: CulliganCoordinator, serial: str) -> None:
        super().__init__(coordinator, serial)
        self._attr_unique_id = f"{serial}_away_mode_switch"

    @property
    def is_on(self) -> bool | None:
        v = as_number(self.datapoints, "away_mode")
        return None if v is None else bool(v)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_send_and_refresh(
            self.coordinator.client.async_set_away_mode(self._serial, True)
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_send_and_refresh(
            self.coordinator.client.async_set_away_mode(self._serial, False)
        )


class CulliganBypassSwitch(CulliganEntity, SwitchEntity):
    """Permanent bypass.

    Bypass is three separate commands rather than one boolean:
      bypass.permanent.on {}          -- no timer
      bypass.timed.on {"duration": N} -- 30/60/90/120/180, the bypass_timed action
      bypass.off {}                   -- cancels either
    This switch models permanent-on/off. Timed bypass is a service because a
    duration cannot be expressed through a switch. The switch reads on during
    either kind. Its attributes say which, and the minutes left of a timed one.

    WARNING: while bypassed the house receives UNSOFTENED water.
    """

    _attr_translation_key = "bypass"

    def __init__(self, coordinator: CulliganCoordinator, serial: str) -> None:
        super().__init__(coordinator, serial)
        self._attr_unique_id = f"{serial}_bypass_switch"

    @property
    def datapoints(self) -> dict[str, Any]:
        # The latest poll's readings, even before the poll publishes them: it
        # clears the pending command they confirm as it reads them.
        return self.coordinator.bypass_report(self._serial)[0]

    @property
    def _measured(self) -> bool:
        return self.coordinator.bypass_report(self._serial)[1]

    def _reported(self) -> bool | None:
        # On for a timed bypass too, though turning the switch on starts a
        # permanent one. Any model but a GBX2 takes the GBX1 path (see
        # health.py). Unknown, not off, when the unit reports none of the
        # readings.
        return bypassed_on(self.datapoints, self._measured)

    @property
    def is_on(self) -> bool | None:
        # The state last commanded, shared with the bypass_timed action, until
        # the unit reports it. Without it the switch reads the old state for a
        # poll or two after a command, and pressing it again repeats the
        # command instead of reversing it.
        return self.coordinator.bypass_shown(self._serial, self._reported())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        if self.is_on is False:
            # Showing a turn-off the unit has not reported yet: its last
            # report still describes the bypass being ended.
            return {"mode": None, "minutes_remaining": None}
        return {
            "mode": bypass_mode(self.datapoints),
            "minutes_remaining": whole(bypass_minutes_remaining(self.datapoints)),
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        # During a timed bypass this ends it first: the unit ignores a
        # permanent bypass while a timed one runs.
        await self.coordinator.async_start_bypass(
            self._serial,
            "permanent",
            lambda: self.coordinator.client.async_bypass_permanent(self._serial),
        )
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_send_bypass(
            self._serial,
            False,
            lambda: self.coordinator.client.async_bypass_off(self._serial),
        )
        # The refresh is debounced, so show the commanded state now.
        self.async_write_ha_state()
