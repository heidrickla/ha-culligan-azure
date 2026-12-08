"""Culligan (Azure-backed) integration.

Talks to uniapi.culliganiot.com, the same API the Culligan Connect app uses.
This is NOT the Ayla backend the existing community integration targets --
newer Culligan hardware was migrated to Azure IoT and cannot use it.
"""

from __future__ import annotations

import logging
from decimal import Decimal
from typing import Any

import probatio as vol
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    CONF_EMAIL,
    CONF_PASSWORD,
    CONF_SCAN_INTERVAL,
    Platform,
)
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util

from .api import CulliganApiClient
from .const import (
    BYPASS_DURATIONS,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    SERVICE_BYPASS_TIMED,
    SERVICE_SET_CLOCK,
)
from .coordinator import (
    STORAGE_KEY,
    STORAGE_VERSION,
    CulliganConfigEntry,
    CulliganCoordinator,
)
from .discovery import async_track_stale_devices

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.NUMBER,
    Platform.SENSOR,
    Platform.SWITCH,
]


def _whole_minutes(value: Any) -> int:
    """A whole number of minutes, from the select's string or a number.

    vol.Coerce(int) would turn 30.5 into 30 and start a bypass nobody asked for.
    A string is read as an exact decimal, not a float: float() rounds
    "30.000000000000001" to 30.0, which would pass. A value of a million or
    more is refused before int(), which would spend seconds building the
    integer for "1e1000000" while the event loop waits.
    """
    if isinstance(value, bool):
        raise vol.Invalid("duration must be a whole number of minutes")
    try:
        number = Decimal(value) if isinstance(value, str) else Decimal(float(value))
    except (TypeError, ValueError, ArithmeticError) as err:
        raise vol.Invalid("duration must be a whole number of minutes") from err
    if not number.is_finite() or number != number.to_integral_value():
        raise vol.Invalid("duration must be a whole number of minutes")
    if number.adjusted() >= 6:
        raise vol.Invalid("duration is not one of the bypass lengths")
    return int(number)


BYPASS_TIMED_SCHEMA = vol.Schema(
    {
        vol.Required("serial_number"): cv.string,
        # The unit ignores any other length: 45 was accepted by the cloud and
        # never started, twice, on a GBX2. A schema error tells the caller,
        # where silence would not.
        vol.Required("duration"): vol.All(_whole_minutes, vol.In(BYPASS_DURATIONS)),
    }
)

SET_CLOCK_SCHEMA = vol.Schema({vol.Required("serial_number"): cv.string})

# Config-entry only. A stray YAML block then raises the standard repair
# issue instead of being silently ignored.
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register services at component setup.

    Registered per entry they disappear while the entry is unloaded, and an
    automation calling one then fails validation as though it were a typo.
    """
    _register_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: CulliganConfigEntry) -> bool:
    """Set up from a config entry."""
    session = async_get_clientsession(hass)
    client = CulliganApiClient(
        session, entry.data[CONF_EMAIL], entry.data[CONF_PASSWORD]
    )

    scan_interval = entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
    coordinator = CulliganCoordinator(hass, entry, client, scan_interval)
    # Resin history must be loaded before the first poll, or that poll's sample
    # would be appended to an empty list and the baseline lost on every restart.
    await coordinator.async_load_history()
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator
    async_track_stale_devices(hass, entry, coordinator)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload_entry))
    return True


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: CulliganConfigEntry, device: dr.DeviceEntry
) -> bool:
    """Allow deleting a device by hand once the account no longer lists it.

    Automatic removal runs on every poll, but a poll that keeps failing never
    gets to say a softener is gone. This is the manual way out; a serial the
    account still returns is refused so a device cannot be deleted from under
    its own live entities.
    """
    # An unloaded entry has no runtime_data at all, and knows no serials, so
    # nothing it owns can be claimed to be still present.
    loaded = entry.state is ConfigEntryState.LOADED
    serials = (entry.runtime_data.data or {}) if loaded else {}
    return not any(
        identifier[1] in serials
        for identifier in device.identifiers
        if identifier[0] == DOMAIN
    )


async def async_remove_entry(hass: HomeAssistant, entry: CulliganConfigEntry) -> None:
    """Delete what the entry leaves behind: its store file and its repairs.

    The store is keyed per entry_id, so without this every removed account
    leaves an orphaned file in .storage forever. Repair issues outlive the
    entry the same way, and one for a softener that is no longer configured
    can never be fixed.
    """
    registry = ir.async_get(hass)
    for issue_domain, issue_id in list(registry.issues):
        issue = registry.async_get_issue(issue_domain, issue_id)
        if (
            issue_domain == DOMAIN
            and issue is not None
            and (issue.data or {}).get("entry_id") == entry.entry_id
        ):
            ir.async_delete_issue(hass, DOMAIN, issue_id)

    store: Store[dict[str, Any]] = Store(
        hass, STORAGE_VERSION, f"{STORAGE_KEY}_{entry.entry_id}"
    )
    await store.async_remove()


def _register_services(hass: HomeAssistant) -> None:
    """Register services once, not per config entry."""

    def _find_coordinator(serial: str) -> CulliganCoordinator:
        entries: list[CulliganConfigEntry] = hass.config_entries.async_loaded_entries(
            DOMAIN
        )
        if not entries:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="not_loaded"
            )
        for entry in entries:
            coord: CulliganCoordinator = entry.runtime_data
            if serial in (coord.data or {}):
                return coord
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="unknown_serial",
            translation_placeholders={"serial": serial},
        )

    async def _bypass_timed(call: ServiceCall) -> None:
        """Bypass for a fixed number of minutes.

        Exposed as a service rather than an entity because a duration cannot be
        expressed through a switch. Only the lengths in BYPASS_DURATIONS, the
        ones the app offers, are accepted.
        """
        serial = call.data["serial_number"]
        coord = _find_coordinator(serial)
        duration = call.data["duration"]
        # A timed bypass reads on, and replaces a switch command still pending.
        # During a permanent bypass it ends that first: the unit ignores a
        # timed bypass while a permanent one runs.
        await coord.async_start_bypass(
            serial, "timed", lambda: coord.client.async_bypass_timed(serial, duration)
        )
        coord.async_update_listeners()

    async def _set_clock(call: ServiceCall) -> None:
        serial = call.data["serial_number"]
        coord = _find_coordinator(serial)
        await coord.async_send_and_refresh(
            coord.client.async_set_datetime(serial, dt_util.now())
        )

    hass.services.async_register(
        DOMAIN, SERVICE_BYPASS_TIMED, _bypass_timed, schema=BYPASS_TIMED_SCHEMA
    )
    # Setting the controller clock reprograms the softener, so only an
    # administrator may call it. A call with no user (an automation or a
    # script) passes.
    async_register_admin_service(
        hass, DOMAIN, SERVICE_SET_CLOCK, _set_clock, schema=SET_CLOCK_SCHEMA
    )


async def _async_reload_entry(hass: HomeAssistant, entry: CulliganConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: CulliganConfigEntry) -> bool:
    """Unload a config entry.

    Services stay registered: they belong to the component, not the entry, and
    refuse with a translated error while nothing is loaded.
    """
    unloaded: bool = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.async_flush_history()
    return unloaded
