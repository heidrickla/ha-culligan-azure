"""Switches: away mode and bypass."""

from __future__ import annotations

from collections.abc import Awaitable
from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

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

# How long the bypass switch shows the state just commanded before the unit has
# reported it. On a GBX2 each command showed by the next poll, about two
# minutes later. The unit reports nothing sooner.
PENDING_FOR = timedelta(minutes=5)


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
        # The state last commanded and until when to show it. Without it the
        # switch reads the old state for a poll or two after a command, and
        # pressing it again repeats the command instead of reversing it.
        self._pending: tuple[bool, datetime] | None = None

    @property
    def _measured(self) -> bool:
        return bool(self.health.get("bypass_measured"))

    def _reported(self) -> bool | None:
        # On for a timed bypass too, though turning the switch on starts a
        # permanent one. Any model but a GBX2 takes the GBX1 path (see
        # health.py). Unknown, not off, when the unit reports none of the
        # readings.
        return bypassed_on(self.datapoints, self._measured)

    @property
    def is_on(self) -> bool | None:
        if self._pending is not None and dt_util.utcnow() < self._pending[1]:
            return self._pending[0]
        return self._reported()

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

    @callback
    def _handle_coordinator_update(self) -> None:
        # The unit has caught up, or it never will.
        if self._pending is not None and (
            self._reported() is self._pending[0] or dt_util.utcnow() >= self._pending[1]
        ):
            self._pending = None
        super()._handle_coordinator_update()

    async def _async_command(self, wanted: bool, command: Awaitable[Any]) -> None:
        self._pending = (wanted, dt_util.utcnow() + PENDING_FOR)
        try:
            await self.coordinator.async_send_and_refresh(command)
        except Exception:
            self._pending = None
            self.async_write_ha_state()
            raise
        # The refresh is debounced, so show the commanded state now.
        self.async_write_ha_state()

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_command(
            True, self.coordinator.client.async_bypass_permanent(self._serial)
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_command(
            False, self.coordinator.client.async_bypass_off(self._serial)
        )
