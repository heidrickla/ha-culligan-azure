"""Polling coordinator for Culligan devices."""

from __future__ import annotations

import asyncio
import datetime
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_track_point_in_utc_time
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

# How long a bypass command shows before the unit has reported it. On a GBX2
# each command showed by the next poll, about two minutes later. The unit
# reports nothing sooner.
BYPASS_PENDING_FOR = datetime.timedelta(minutes=5)

# Between ending one kind of bypass and starting the other, the gap tested live
# on a GBX2 on 2026-12-08.
BYPASS_SWITCH_GAP = 5


@dataclass(eq=False)
class BypassCommand:
    """One bypass command sent to the cloud.

    Compared by identity, so a refused command can be taken out of the queue
    without taking out another that asked for the same state. `kind` is the
    bypass an on starts, "permanent" or "timed", so the next start knows what
    the unit will be running before it reports it. `sent` is set once the
    command goes to the cloud: before that, a report cannot be the unit
    carrying it out.
    """

    wanted: bool
    until: datetime.datetime
    kind: str | None = None
    sent: bool = False
    # The kind of bypass the unit reported when the command was recorded.
    seen: str | None = None
    seen_changed: bool = False


@dataclass
class PendingBypass:
    """Bypass commands sent to one softener that its reports have not shown.

    The cloud accepting a command means it was queued, not carried out, so the
    unit works through them in order. `awaiting` holds the commands, oldest
    first. A report clears the oldest ones while they ask for the state it
    shows. A report from before an on-then-off cannot then clear the off: it
    shows off while the on is still the oldest awaited.

    A refused command is taken out on its own. Commands sent around it stay,
    and so do the reports already counted against them, so a refusal never
    brings back a command the unit has reported or the cloud refused.

    When the unit carries out an on and an off between two polls, no report
    shows the on, so it stays awaited until the window ends. The switch shows
    off meanwhile, which is right, but a bypass started at the unit in that
    time does not show until the window ends: at most BYPASS_PENDING_FOR.
    """

    awaiting: list[BypassCommand]
    until: datetime.datetime
    cancel_expiry: CALLBACK_TYPE | None = None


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
        # Bypass commands not yet reported, per serial. Kept here rather than
        # on the switch so the switch and the bypass_timed action share them.
        self._bypass_pending: dict[str, PendingBypass] = {}
        # Set at shutdown, so a command that fails after it arms no timer.
        self._bypass_stopped = False
        # One bypass command at a time per serial, in the order recorded, so
        # the cloud queues them in the order the pending queue expects.
        self._bypass_locks: dict[str, asyncio.Lock] = {}
        # Each softener's telemetry from the latest poll, and whether its
        # model's bypass readings were measured, kept as soon as the poll
        # reads them. A poll clears the commands its report shows before it
        # publishes self.data, so the switch and a start in between must read
        # this one.
        self._bypass_report: dict[str, tuple[dict[str, Any], bool]] = {}

    def bypass_report(self, serial: str) -> tuple[dict[str, Any], bool]:
        """The latest telemetry read for `serial`, and whether its model's
        bypass readings were measured."""
        report = self._bypass_report.get(serial)
        if report is not None:
            return report
        entry: dict[str, Any] = (self.data or {}).get(serial, {})
        datapoints: dict[str, Any] = entry.get("datapoints", {})
        return datapoints, bool(entry.get("health", {}).get("bypass_measured"))

    def bypass_shown(self, serial: str, reported: bool | None) -> bool | None:
        """The bypass state to show: the latest command until the unit has
        reported it or the pending window has passed, else the report."""
        pending = self._bypass_pending.get(serial)
        if pending is None or dt_util.utcnow() >= pending.until:
            return reported
        return pending.awaiting[-1].wanted

    def _bypass_expected(
        self, serial: str, before: BypassCommand
    ) -> tuple[bool | None, str | None]:
        """Whether the unit will be bypassed once it has carried out the
        commands pending ahead of `before`, and the kind of bypass if known.

        A start whose kind the unit newly reports differently, as when the
        other kind was started from the app, leaves the kind unknown. A report
        unchanged since the start was recorded is the unit not having acted
        on it yet.
        """
        datapoints, _measured = self.bypass_report(serial)
        reported = health.bypass_mode(datapoints)
        pending = self._bypass_pending.get(serial)
        if pending is not None and dt_util.utcnow() < pending.until:
            awaiting = pending.awaiting
            earlier = awaiting[: awaiting.index(before)] if before in awaiting else []
            if earlier:
                last = earlier[-1]
                if (
                    last.kind
                    and reported
                    and reported != last.kind
                    and (reported != last.seen or last.seen_changed)
                ):
                    return True, None
                return last.wanted, last.kind
        return health.is_bypassed(datapoints), reported

    def _bypass_replaced(self, serial: str, command: BypassCommand) -> bool:
        """True when a command recorded after `command` is still pending."""
        pending = self._bypass_pending.get(serial)
        return bool(pending and pending.awaiting[-1] is not command)

    @callback
    def bypass_commanded(
        self,
        serial: str,
        wanted: bool,
        kind: str | None = None,
        before: BypassCommand | None = None,
    ) -> BypassCommand:
        """Record a bypass command about to be sent, at the end of the queue
        or just ahead of `before`.

        Returns the command, for bypass_command_failed. Each command starts
        the window again.
        """
        until = dt_util.utcnow() + BYPASS_PENDING_FOR
        command = BypassCommand(
            wanted, until, kind, seen=health.bypass_mode(self.bypass_report(serial)[0])
        )
        if self._bypass_stopped:
            return command
        pending = self._bypass_pending.get(serial)
        if pending is None:
            pending = self._bypass_pending[serial] = PendingBypass([], until)
        if before is not None and before in pending.awaiting:
            pending.awaiting.insert(pending.awaiting.index(before), command)
        else:
            pending.awaiting.append(command)
        pending.until = until
        self._schedule_bypass_expiry(serial, pending)
        return command

    @callback
    def bypass_command_failed(self, serial: str, command: BypassCommand) -> None:
        """Take a command the cloud refused, or that was never sent, out of
        the queue, and only it.

        The window it started goes too, unless a later command started one:
        otherwise each refusal would show the commands around it 5 minutes
        longer. The window left is the newest remaining command's, never one
        a refused command started.
        """
        pending = self._bypass_pending.get(serial)
        if pending is not None and command in pending.awaiting:
            pending.awaiting.remove(command)
            if not pending.awaiting:
                self._clear_bypass_pending(serial)
            elif pending.until == command.until:
                # A window already over expires at once, re-reading the unit.
                pending.until = max(left.until for left in pending.awaiting)
                self._schedule_bypass_expiry(serial, pending)
        self.async_update_listeners()

    @callback
    def _schedule_bypass_expiry(self, serial: str, pending: PendingBypass) -> None:
        if pending.cancel_expiry is not None:
            pending.cancel_expiry()

        async def _async_expire() -> None:
            # Read the unit again before showing its report. Its last one may
            # be from before the command, and the next poll can be an hour
            # away, so the command would either show that long or give way
            # to a report it has already changed.
            await self.async_refresh()
            if (
                self._bypass_pending.get(serial) is pending
                and dt_util.utcnow() >= pending.until
            ):
                del self._bypass_pending[serial]
                self.async_update_listeners()

        @callback
        def _expired(_now: datetime.datetime) -> None:
            pending.cancel_expiry = None
            if self._bypass_pending.get(serial) is pending and self.config_entry:
                self.config_entry.async_create_task(
                    self.hass, _async_expire(), f"{DOMAIN} bypass window {serial}"
                )

        pending.cancel_expiry = async_track_point_in_utc_time(
            self.hass, _expired, pending.until
        )

    @callback
    def _clear_bypass_pending(self, serial: str) -> None:
        pending = self._bypass_pending.pop(serial, None)
        if pending is not None and pending.cancel_expiry is not None:
            pending.cancel_expiry()
            pending.cancel_expiry = None

    @callback
    def _observe_bypass(
        self, serial: str, reported: bool | None, mode: str | None
    ) -> None:
        """Clear the oldest awaited commands while the report shows their
        state, stopping at one not yet sent.

        A bypass of the other kind does not clear a start: the next start
        decides from it whether the running bypass has to be ended first. A
        report that does not say which kind clears it.
        """
        pending = self._bypass_pending.get(serial)
        if pending is None or reported is None:
            return
        for command in pending.awaiting:
            if command.kind and mode != command.seen:
                command.seen_changed = True
        while pending.awaiting:
            command = pending.awaiting[0]
            if not command.sent or command.wanted is not reported:
                break
            if command.kind and mode and mode != command.kind:
                break
            pending.awaiting.pop(0)
        if not pending.awaiting:
            self._clear_bypass_pending(serial)

    async def async_shutdown(self) -> None:
        """Cancel the pending-bypass timers too, at unload."""
        self._bypass_stopped = True
        for serial in list(self._bypass_pending):
            self._clear_bypass_pending(serial)
        await super().async_shutdown()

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
            self._bypass_report[serial] = (datapoints, summary["bypass_measured"])
            self._observe_bypass(
                serial,
                health.bypassed_on(datapoints, summary["bypass_measured"]),
                # The kind is read only where the readings were measured.
                health.bypass_mode(datapoints) if summary["bypass_measured"] else None,
            )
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
        """
        await self._async_send(coro)
        await self.async_request_refresh()

    async def _async_send(self, coro: Awaitable[Any]) -> None:
        """Await a command, turning its errors into HomeAssistantError.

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

    def _bypass_lock(self, serial: str) -> asyncio.Lock:
        return self._bypass_locks.setdefault(serial, asyncio.Lock())

    async def async_send_bypass(
        self,
        serial: str,
        wanted: bool,
        send: Callable[[], Awaitable[Any]],
        kind: str | None = None,
    ) -> None:
        """Send a bypass command, showing its state until the unit reports it.

        The switch and the bypass_timed action both send through here, so a
        later command of either kind shows over what the other left pending.
        A command that fails or is cancelled, sent or not, comes out of the
        queue, and the unit's reports show what it did.
        """
        command = self.bypass_commanded(serial, wanted, kind)
        # Shown now: the send may wait on an earlier command to this serial.
        self.async_update_listeners()
        accepted = False
        try:
            async with self._bypass_lock(serial):
                command.sent = True
                await self._async_send(send())
                accepted = True
                await self.async_request_refresh()
        except BaseException:
            # Once accepted, the command stays even if the refresh is
            # cancelled: the unit is carrying it out.
            if not accepted:
                self.bypass_command_failed(serial, command)
            else:
                # The cancelled refresh may have changed availability.
                self.async_update_listeners()
            raise

    async def async_start_bypass(
        self, serial: str, kind: str, send: Callable[[], Awaitable[Any]]
    ) -> None:
        """Start a bypass of `kind`, "permanent" or "timed".

        A GBX2 ignores a bypass command while a bypass of the other kind runs.
        Tested live on 2026-12-08: a permanent bypass during a timed one left
        the timer counting down, and a timed bypass during a permanent one
        changed nothing. Ending the running one first, then starting the new
        one 5 s later, worked. The switch shows on throughout. The running
        kind is the one last commanded, until the unit reports it; a bypass of
        unknown kind is ended too. Other models, whose bypass readings nobody
        has measured, get the one command.

        Which commands to send is decided once the commands ahead of this one
        have gone out or been refused, so a refused off ahead of it does not
        leave the other kind running and this start ignored.

        If the off is accepted and the start fails, refused or timed out, the
        error says so: the unit is then leaving the bypass it was in, not
        staying in it.
        """
        on = self.bypass_commanded(serial, True, kind)
        self.async_update_listeners()
        off: BypassCommand | None = None
        off_accepted = on_accepted = False
        try:
            async with self._bypass_lock(serial):
                _datapoints, measured = self.bypass_report(serial)
                bypassed, running = self._bypass_expected(serial, on)
                if measured and bypassed and running != kind:
                    off = self.bypass_commanded(serial, False, before=on)
                    off.sent = True
                    await self._async_send(self.client.async_bypass_off(serial))
                    off_accepted = True
                    await self.async_request_refresh()
                    await asyncio.sleep(BYPASS_SWITCH_GAP)
                    if self._bypass_replaced(serial, on):
                        # A later command replaced this start and waits to be
                        # sent: starting the bypass now would only undo it.
                        self.bypass_command_failed(serial, on)
                        return
                on.sent = True
                try:
                    await self._async_send(send())
                except HomeAssistantError as err:
                    if not off_accepted:
                        raise
                    raise HomeAssistantError(
                        translation_domain=DOMAIN,
                        translation_key="bypass_start_refused",
                        translation_placeholders={
                            "error": (err.translation_placeholders or {}).get(
                                "error", str(err)
                            )
                        },
                    ) from err
                on_accepted = True
                await self.async_request_refresh()
        except BaseException:
            # A command the cloud accepted stays, even if the refresh after
            # it is cancelled: the unit is carrying it out.
            if not on_accepted:
                self.bypass_command_failed(serial, on)
            if off is not None and not off_accepted:
                self.bypass_command_failed(serial, off)
            if on_accepted:
                # The cancelled refresh may have changed availability.
                self.async_update_listeners()
            raise


type CulliganConfigEntry = ConfigEntry[CulliganCoordinator]
