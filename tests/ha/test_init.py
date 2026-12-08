"""Setup, teardown, services, and what a failing poll does to the entry."""

import datetime
import logging
import time
from unittest.mock import patch

import probatio as vol
import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import UnitOfVolume
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import METRIC_SYSTEM, US_CUSTOMARY_SYSTEM

from custom_components.culligan_azure import BYPASS_TIMED_SCHEMA
from custom_components.culligan_azure.api import CulliganAuthError, CulliganError
from custom_components.culligan_azure.binary_sensor import (
    CulliganBinaryDescription,
    CulliganBinarySensor,
)
from custom_components.culligan_azure.const import DOMAIN
from custom_components.culligan_azure.sensor import (
    CulliganSensor,
    CulliganSensorDescription,
)

from .conftest import DEVICE, SERIAL

CLIENT = "custom_components.culligan_azure.api.CulliganApiClient"
LOGIN = f"{CLIENT}.async_login"
DEVICES = f"{CLIENT}.async_get_devices"
DATAPOINTS = f"{CLIENT}.async_get_datapoints"
BYPASS = f"{CLIENT}.async_bypass_timed"
ANALYSE = "custom_components.culligan_azure.coordinator.resin.analyse"
RESIN_DUE = "binary_sensor.softener_resin_replacement_due"


async def _setup(hass, entry, devices=None, side_effect=None):
    entry.add_to_hass(hass)
    kwargs = (
        {"side_effect": side_effect}
        if side_effect
        else {"return_value": [DEVICE] if devices is None else devices}
    )
    with patch(LOGIN, return_value=None), patch(DEVICES, **kwargs):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()


async def test_setup_creates_the_device_and_its_entities(hass, config_entry):
    await _setup(hass, config_entry)

    assert config_entry.state is ConfigEntryState.LOADED
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, SERIAL), config_entry.entry_id
    )
    assert device is not None
    assert device.name == "Softener"
    assert device.serial_number == SERIAL

    entities = [e for e in hass.states.async_entity_ids() if "softener" in e]
    assert entities, "the softener produced no entities"


async def test_a_failing_poll_leaves_the_entry_retrying(hass, config_entry):
    await _setup(hass, config_entry, side_effect=CulliganError("gateway timeout"))
    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_an_empty_device_list_is_a_failed_poll(hass, config_entry):
    """Zero devices from a working login is a read failure, not an emptied
    account; the entry retries rather than loading with nothing."""
    await _setup(hass, config_entry, devices=[])
    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_noisy_diagnostics_are_registered_but_disabled(hass, config_entry):
    """Wi-Fi signal and the other niche diagnostics exist in the registry so a
    user can switch them on, and have no state until they do."""
    await _setup(hass, config_entry)
    registry = er.async_get(hass)
    for key in ("rssi", "last_power_up", "regens_lifetime", "resin_capacity_lifetime"):
        entity_id = registry.async_get_entity_id("sensor", DOMAIN, f"{SERIAL}_{key}")
        assert entity_id is not None, key
        entry = registry.async_get(entity_id)
        assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION, key
        assert hass.states.get(entity_id) is None, key


async def test_string_zeros_read_as_numbers(hass, config_entry):
    """The API returns numbers as strings on some fields, and bool("0") is
    True. The switch must read the number, not the truthiness."""
    device = {
        **DEVICE,
        "properties": {
            **DEVICE["properties"],
            "actual_state_dealer_bypass": "0",
            "valve_position_1": "0",
        },
    }
    await _setup(hass, config_entry, devices=[device])
    assert hass.states.get("switch.softener_bypass").state == "off"


# The bypass readings were measured on a GBX2. Other models keep the readings
# used before, so the tests of the measured readings run on a GBX2.
GBX2 = {**DEVICE, "model": "gbx2"}


async def test_a_clear_dealer_flag_alone_leaves_bypass_unknown(hass, config_entry):
    """The flag stays 0 through a bypass set from the app, so on its own it
    cannot say the unit is in service. A running timer cannot say whether it
    is timing a bypass or a regeneration either."""
    device = {
        **GBX2,
        "properties": {
            **DEVICE["properties"],
            "actual_state_dealer_bypass": "0",
            "time_rem_in_position": 29,
        },
    }
    await _setup(hass, config_entry, devices=[device])
    assert hass.states.get("switch.softener_bypass").state == "unknown"
    assert hass.states.get("binary_sensor.softener_regenerating").state == "unknown"
    assert (
        hass.states.get("sensor.softener_regeneration_time_remaining").state
        == "unknown"
    )


def _with(**properties):
    return {**GBX2, "properties": {**DEVICE["properties"], **properties}}


def _gbx1(**properties):
    return {
        **DEVICE,
        "model": "gbx1",
        "properties": {**DEVICE["properties"], **properties},
    }


# Measured on a GBX2 on 2026-12-07. health.py has the table.
_PERMANENT = {
    "valve_position_1": 5,
    "unit_status_tank_1": 6,
    "time_rem_in_position": 4294967295,
    "actual_state_dealer_bypass": 0,
}
_PERMANENT_WITHOUT_FLAG = {
    key: value
    for key, value in _PERMANENT.items()
    if key != "actual_state_dealer_bypass"
}


async def test_a_permanent_bypass_reads_as_on(hass, config_entry):
    await _setup(hass, config_entry, devices=[_with(**_PERMANENT)])
    switch = hass.states.get("switch.softener_bypass")
    assert switch.state == "on"
    assert switch.attributes["mode"] == "permanent"
    assert switch.attributes["minutes_remaining"] is None
    assert hass.states.get("binary_sensor.softener_regenerating").state == "off"
    assert hass.states.get("sensor.softener_regeneration_time_remaining").state == "0"


async def test_a_timed_bypass_reads_as_on_with_its_minutes(hass, config_entry):
    await _setup(
        hass,
        config_entry,
        devices=[_with(**{**_PERMANENT, "time_rem_in_position": 29})],
    )
    switch = hass.states.get("switch.softener_bypass")
    assert switch.state == "on"
    assert switch.attributes["mode"] == "timed"
    assert switch.attributes["minutes_remaining"] == 29
    assert isinstance(switch.attributes["minutes_remaining"], int)
    assert hass.states.get("binary_sensor.softener_regenerating").state == "off"
    assert hass.states.get("sensor.softener_regeneration_time_remaining").state == "0"


async def test_in_service_the_bypass_is_off(hass, config_entry):
    device = _with(
        valve_position_1=0,
        unit_status_tank_1=1,
        time_rem_in_position=0,
        actual_state_dealer_bypass=0,
    )
    await _setup(hass, config_entry, devices=[device])
    switch = hass.states.get("switch.softener_bypass")
    assert switch.state == "off"
    assert switch.attributes["mode"] is None


# The GBX1 path (health.py) is left in only in case a GBX1's protocol is
# different. It reads the way the integration did before, and falls through to
# the GBX2 readings when those show a bypass.


async def test_a_gbx1_reads_bypass_from_the_dealer_flag(hass, config_entry):
    await _setup(hass, config_entry, devices=[_gbx1(actual_state_dealer_bypass=1)])
    assert hass.states.get("switch.softener_bypass").state == "on"


async def test_a_gbx1_with_a_clear_flag_and_no_valve_readings_reads_off(
    hass, config_entry
):
    """As before the GBX2 was measured. A GBX2 reads unknown here."""
    device = _gbx1(actual_state_dealer_bypass=0, time_rem_in_position=12)
    await _setup(hass, config_entry, devices=[device])
    assert hass.states.get("switch.softener_bypass").state == "off"
    assert hass.states.get("binary_sensor.softener_regenerating").state == "on"
    assert hass.states.get("sensor.softener_regeneration_time_remaining").state == "12"


async def test_a_gbx1_falls_through_to_the_gbx2_readings(hass, config_entry):
    """The flag says 0, but the valve readings show a timed bypass, so the old
    reading was wrong for this unit."""
    device = _gbx1(**{**_PERMANENT, "time_rem_in_position": 29})
    await _setup(hass, config_entry, devices=[device])
    switch = hass.states.get("switch.softener_bypass")
    assert switch.state == "on"
    assert switch.attributes["mode"] == "timed"
    assert switch.attributes["minutes_remaining"] == 29
    assert hass.states.get("binary_sensor.softener_regenerating").state == "off"
    assert hass.states.get("sensor.softener_regeneration_time_remaining").state == "0"


async def test_a_gbx1_with_no_dealer_flag_uses_the_gbx2_readings(hass, config_entry):
    await _setup(hass, config_entry, devices=[_gbx1(**_PERMANENT_WITHOUT_FLAG)])
    assert hass.states.get("switch.softener_bypass").state == "on"


async def test_a_gbx1_with_no_readings_is_unknown(hass, config_entry):
    await _setup(hass, config_entry, devices=[_gbx1()])
    assert hass.states.get("switch.softener_bypass").state == "unknown"


async def test_regenerating_is_unknown_until_the_timer_is_reported(hass, config_entry):
    await _setup(hass, config_entry)
    assert hass.states.get("binary_sensor.softener_regenerating").state == "unknown"


async def test_regenerating_is_on_while_the_position_timer_runs(hass, config_entry):
    # A regeneration's valve codes have not been measured. 2 and 3 stand for
    # any position other than bypass.
    device = _with(valve_position_1=2, unit_status_tank_1=3, time_rem_in_position=12)
    await _setup(hass, config_entry, devices=[device])
    assert hass.states.get("binary_sensor.softener_regenerating").state == "on"
    assert hass.states.get("sensor.softener_regeneration_time_remaining").state == "12"


async def _setup_with_resin(hass, entry, result):
    entry.add_to_hass(hass)
    with (
        patch(LOGIN, return_value=None),
        patch(DEVICES, return_value=[DEVICE]),
        patch(ANALYSE, return_value=result),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()


async def test_resin_replacement_due_reads_off_on_a_low_confidence_trend(
    hass, config_entry
):
    """docs/reference.md promises the problem sensor never fires on a noisy
    fit, even one that extrapolates to under a year."""
    await _setup_with_resin(
        hass,
        config_entry,
        {"status": "low_confidence", "years_remaining": 0.4, "confidence": 0.1},
    )
    state = hass.states.get(RESIN_DUE)
    assert state.state == "off"
    assert state.attributes["status"] == "low_confidence"


async def test_resin_replacement_due_fires_on_a_confident_trend_under_a_year(
    hass, config_entry
):
    """The positive control for the low-confidence case above."""
    await _setup_with_resin(
        hass,
        config_entry,
        {"status": "ok", "years_remaining": 0.4, "confidence": 0.9},
    )
    assert hass.states.get(RESIN_DUE).state == "on"


async def test_resin_replacement_due_is_unknown_while_collecting(hass, config_entry):
    await _setup_with_resin(hass, config_entry, {"status": "collecting"})
    assert hass.states.get(RESIN_DUE).state == "unknown"


async def test_resin_replacement_due_fires_at_the_capacity_floor(hass, config_entry):
    """At the floor the trend no longer matters: the resin is spent."""
    await _setup_with_resin(
        hass,
        config_entry,
        {"status": "at_end_of_life", "capacity_fade_percent": 61.0},
    )
    state = hass.states.get(RESIN_DUE)
    assert state.state == "on"
    assert state.attributes["status"] == "at_end_of_life"


async def test_a_failing_telemetry_fallback_is_logged_once(hass, config_entry, caplog):
    """Older firmware omits `properties`; the /device/data fallback failing
    is logged on loss and on recovery, not on every poll in between."""
    bare = {k: v for k, v in DEVICE.items() if k != "properties"}
    caplog.set_level(logging.INFO, logger="custom_components.culligan_azure")
    config_entry.add_to_hass(hass)
    with (
        patch(LOGIN, return_value=None),
        patch(DEVICES, return_value=[bare]),
        patch(DATAPOINTS, side_effect=CulliganError("HTTP 502")),
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()
        coordinator = config_entry.runtime_data
        await coordinator.async_refresh()
        await coordinator.async_refresh()
    assert config_entry.state is ConfigEntryState.LOADED
    assert caplog.text.count("telemetry fetch failed") == 1

    with (
        patch(LOGIN, return_value=None),
        patch(DEVICES, return_value=[bare]),
        patch(DATAPOINTS, return_value=DEVICE["properties"]),
    ):
        await coordinator.async_refresh()
        await coordinator.async_refresh()
    assert caplog.text.count("telemetry fetch for GBX0001234 recovered") == 1


async def test_rejected_credentials_start_a_reauth_flow(hass, config_entry):
    await _setup(hass, config_entry, side_effect=CulliganAuthError("rejected"))

    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f for f in flows if f["context"].get("source") == "reauth"]


async def test_unload_removes_the_entities(hass, config_entry):
    await _setup(hass, config_entry)
    loaded = [e for e in hass.states.async_entity_ids() if "softener" in e]

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.NOT_LOADED
    for entity_id in loaded:
        state = hass.states.get(entity_id)
        assert state is None or state.state == "unavailable"


async def test_the_services_survive_an_unloaded_entry(hass, config_entry):
    """Registered per entry they vanish while the entry is unloaded, and an
    automation calling one then fails as though the service name were a typo."""
    await _setup(hass, config_entry)
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()

    assert hass.services.has_service(DOMAIN, "bypass_timed")
    assert hass.services.has_service(DOMAIN, "set_clock")


async def test_bypass_reaches_the_api_for_a_known_serial(hass, config_entry):
    await _setup(hass, config_entry)

    with (
        patch(BYPASS, return_value="ok") as bypass,
        patch(DEVICES, return_value=[DEVICE]),
    ):
        await hass.services.async_call(
            DOMAIN,
            "bypass_timed",
            {"serial_number": SERIAL, "duration": 60},
            blocking=True,
        )
    bypass.assert_awaited_once_with(SERIAL, 60)


@pytest.mark.parametrize("duration", [45, 1, 1440])
async def test_a_length_the_app_does_not_offer_is_refused(hass, config_entry, duration):
    """A GBX2 never started a 45-minute bypass the cloud accepted, so the action
    refuses it rather than report success for something that will not happen."""
    await _setup(hass, config_entry)

    with patch(BYPASS, return_value="ok") as bypass, pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "bypass_timed",
            {"serial_number": SERIAL, "duration": duration},
            blocking=True,
        )
    bypass.assert_not_awaited()


@pytest.mark.parametrize(
    "duration",
    [30.5, "30.5", True, "thirty", "nan", "inf", "30.000000000000001", "1e1000000"],
)
async def test_a_part_minute_or_non_number_is_refused(hass, config_entry, duration):
    """vol.Coerce(int) turned 30.5 into a 30-minute bypass, and float() rounds
    "30.000000000000001" to 30."""
    await _setup(hass, config_entry)

    with patch(BYPASS, return_value="ok") as bypass, pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "bypass_timed",
            {"serial_number": SERIAL, "duration": duration},
            blocking=True,
        )
    bypass.assert_not_awaited()


def test_a_huge_exponent_is_refused_at_once():
    """int() of "1e1000000" took 13 s, and validation runs in the event loop."""
    started = time.monotonic()
    with pytest.raises(vol.Invalid):
        BYPASS_TIMED_SCHEMA({"serial_number": SERIAL, "duration": "1e1000000"})
    assert time.monotonic() - started < 1


async def test_the_select_sends_its_length_as_a_number(hass, config_entry):
    """The duration select hands the action a string."""
    await _setup(hass, config_entry)

    with (
        patch(BYPASS, return_value="ok") as bypass,
        patch(DEVICES, return_value=[DEVICE]),
    ):
        await hass.services.async_call(
            DOMAIN,
            "bypass_timed",
            {"serial_number": SERIAL, "duration": "90"},
            blocking=True,
        )
    bypass.assert_awaited_once_with(SERIAL, 90)


async def test_an_unknown_serial_is_a_validation_error(hass, config_entry):
    """Naming the wrong softener must say so, not raise something opaque."""
    await _setup(hass, config_entry)

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "bypass_timed",
            {"serial_number": "NOTMINE", "duration": 60},
            blocking=True,
        )


async def test_a_service_call_with_no_loaded_entry_is_a_validation_error(
    hass, config_entry
):
    await _setup(hass, config_entry)
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, "set_clock", {"serial_number": SERIAL}, blocking=True
        )


async def test_the_poll_interval_option_is_applied(hass, config_entry):
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, options={"scan_interval": 300})
    with patch(LOGIN, return_value=None), patch(DEVICES, return_value=[DEVICE]):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.runtime_data.update_interval.total_seconds() == 300


async def test_changing_the_interval_reloads_the_entry(hass, config_entry):
    await _setup(hass, config_entry)
    assert config_entry.runtime_data.update_interval.total_seconds() == 120

    with patch(LOGIN, return_value=None), patch(DEVICES, return_value=[DEVICE]):
        hass.config_entries.async_update_entry(
            config_entry, options={"scan_interval": 600}
        )
        await hass.async_block_till_done()

    assert config_entry.runtime_data.update_interval.total_seconds() == 600


async def test_aqua_sensor_entities_are_absent_on_a_unit_without_one(
    hass, config_entry
):
    """The whole point: no entity for hardware that is not fitted.

    DEVICE has every aquasensor_* datapoint at zero, exactly as the real unit
    reports, so capacity_remaining (which reads -515 gal there) must not exist.
    """
    await _setup(hass, config_entry)

    assert hass.states.get("sensor.softener_working_capacity") is None
    assert hass.states.get("sensor.softener_capacity_remaining") is None
    registry = er.async_get(hass)
    assert (
        registry.async_get_entity_id("sensor", DOMAIN, f"{SERIAL}_aquasensor_ratio")
        is None
    )
    # An ungated sensor is still there, so this is not just a failed setup.
    assert hass.states.get("sensor.softener_water_used_today") is not None


AQUA_DEVICE = {
    **DEVICE,
    "properties": {
        **DEVICE["properties"],
        "aquasensor_z_ratio_current_tank_1": 0.82,
        "total_capacity_volume_tank_1": 1109,
        "capacity_remaining_tank_1": 640,
    },
}


async def test_aqua_sensor_entities_appear_when_the_sensor_reports(hass, config_entry):
    """A unit that does have one gets the entities, without a reload."""
    # The controller reports gallons and this softener is sold to US
    # households, so the readings are asserted in the unit system that leaves
    # them unconverted. The conversion the device class performs for a metric
    # household is the test below.
    hass.config.units = US_CUSTOMARY_SYSTEM
    config_entry.add_to_hass(hass)
    with patch(LOGIN, return_value=None), patch(DEVICES, return_value=[AQUA_DEVICE]):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert hass.states.get("sensor.softener_working_capacity").state == "1109"
    assert hass.states.get("sensor.softener_capacity_remaining").state == "640"
    # The raw ratio is registered too, disabled until someone wants it.
    registry = er.async_get(hass)
    ratio = registry.async_get_entity_id("sensor", DOMAIN, f"{SERIAL}_aquasensor_ratio")
    assert ratio is not None
    assert registry.async_get(ratio).disabled_by is er.RegistryEntryDisabler.INTEGRATION


async def test_capacity_readings_convert_for_a_metric_household(hass, config_entry):
    """VOLUME_STORAGE is what makes the gallons follow the unit system."""
    hass.config.units = METRIC_SYSTEM
    config_entry.add_to_hass(hass)
    with patch(LOGIN, return_value=None), patch(DEVICES, return_value=[AQUA_DEVICE]):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    state = hass.states.get("sensor.softener_working_capacity")
    assert state.attributes["unit_of_measurement"] == UnitOfVolume.LITERS
    assert float(state.state) == pytest.approx(1109 * 3.785411784, rel=1e-6)


async def test_a_user_can_force_a_capability_on(hass, config_entry):
    """The escape hatch for a unit the detector reads wrong."""
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, options={"force_capabilities_on": ["aqua_sensor"]}
    )
    with patch(LOGIN, return_value=None), patch(DEVICES, return_value=[DEVICE]):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert hass.states.get("sensor.softener_working_capacity") is not None


async def test_a_user_can_force_a_detected_capability_off(hass, config_entry):
    device = {
        **DEVICE,
        "properties": {
            **DEVICE["properties"],
            "aquasensor_z_ratio_current_tank_1": 0.82,
            "total_capacity_volume_tank_1": 1109,
        },
    }
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        config_entry, options={"force_capabilities_off": ["aqua_sensor"]}
    )
    with patch(LOGIN, return_value=None), patch(DEVICES, return_value=[device]):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert hass.states.get("sensor.softener_working_capacity") is None
    registry = er.async_get(hass)
    assert (
        registry.async_get_entity_id("sensor", DOMAIN, f"{SERIAL}_aquasensor_ratio")
        is None
    )


@pytest.mark.parametrize(
    ("flags", "days", "expected"),
    [("0", "0", "off"), ("4", "0", "on"), ("0", "3", "on")],
)
async def test_fault_present_coerces_the_error_datapoints(
    hass, config_entry, flags, days, expected
):
    """Either field can carry the fault, and both arrive as strings, where raw
    truthiness would read "0" as a fault."""
    device = {
        **DEVICE,
        "properties": {
            **DEVICE["properties"],
            "system_error_bit_flags": flags,
            "days_in_error": days,
        },
    }
    await _setup(hass, config_entry, devices=[device])

    assert hass.states.get("binary_sensor.softener_fault_present").state == expected


async def test_a_controller_stamp_becomes_a_timestamp_state(hass, config_entry):
    """The controller emits local wall-clock time with no zone of its own."""
    device = {
        **DEVICE,
        "properties": {
            **DEVICE["properties"],
            "last_regen_date_time_tank_1": "2026-08-30 04:00:00",
        },
    }
    await _setup(hass, config_entry, devices=[device])

    state = hass.states.get("sensor.softener_last_regeneration")
    assert dt_util.parse_datetime(state.state) == datetime.datetime(
        2026, 8, 30, 4, 0, tzinfo=dt_util.get_default_time_zone()
    )


@pytest.mark.parametrize("stamp", ["0000-00-00 00:00:00", "31/08/2026 04:00", 0])
async def test_a_nonsense_stamp_reads_unknown(hass, config_entry, stamp):
    """The controller clock is often unset or years out. A sentinel, a stamp in
    another format and a bare number all read unknown rather than become a
    wrong date."""
    device = {
        **DEVICE,
        "properties": {**DEVICE["properties"], "last_regen_date_time_tank_1": stamp},
    }
    await _setup(hass, config_entry, devices=[device])

    assert hass.states.get("sensor.softener_last_regeneration").state == "unknown"


async def test_an_extractor_that_raises_reads_unknown(hass, config_entry):
    """Telemetry shape is the vendor's to change. An extractor meeting a shape
    it did not expect drops that one reading, not the whole entity."""
    await _setup(hass, config_entry)
    coordinator = config_entry.runtime_data

    def _boom(*_args):
        raise TypeError("unexpected telemetry shape")

    sensor = CulliganSensor(
        coordinator,
        SERIAL,
        CulliganSensorDescription(key="boom", value_fn=_boom, attrs_fn=_boom),
    )
    assert sensor.native_value is None
    assert sensor.extra_state_attributes is None

    binary = CulliganBinarySensor(
        coordinator,
        SERIAL,
        CulliganBinaryDescription(key="boom", value_fn=_boom, attrs_fn=_boom),
    )
    assert binary.is_on is None
    assert binary.extra_state_attributes is None
