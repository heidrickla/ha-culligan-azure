"""What the buttons, the number and the switches actually send, and what a
refused command does to the user.

Every write goes through the coordinator's async_send_and_refresh, so this is
also where the auth-failure path that starts reauthentication is proven.
"""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any, NoReturn
from unittest.mock import AsyncMock, patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import CONF_SCAN_INTERVAL, EVENT_STATE_CHANGED
from homeassistant.core import Context, Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.culligan_azure.api import CulliganAuthError, CulliganError
from custom_components.culligan_azure.const import DOMAIN

from .conftest import DEVICE, SERIAL

CLIENT = "custom_components.culligan_azure.api.CulliganApiClient"
LOGIN = f"{CLIENT}.async_login"
DEVICES = f"{CLIENT}.async_get_devices"
REGENERATE = f"{CLIENT}.async_regenerate"
REFRESH = f"{CLIENT}.async_refresh_telemetry"
SET_DATETIME = f"{CLIENT}.async_set_datetime"
SET_SALT = f"{CLIENT}.async_set_salt_level"
AWAY = f"{CLIENT}.async_set_away_mode"
BYPASS_ON = f"{CLIENT}.async_bypass_permanent"
BYPASS_OFF = f"{CLIENT}.async_bypass_off"
BYPASS_TIMED = f"{CLIENT}.async_bypass_timed"
SWITCH = "switch.softener_bypass"


async def _setup(hass, entry, devices=None):
    entry.add_to_hass(hass)
    with (
        patch(LOGIN, return_value=None),
        patch(DEVICES, return_value=[DEVICE] if devices is None else devices),
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()


async def _press(hass, entity_id):
    await hass.services.async_call(
        "button", "press", {"entity_id": entity_id}, blocking=True
    )


@pytest.mark.parametrize(
    ("entity_id", "target", "expected"),
    [
        ("button.softener_regenerate_now", REGENERATE, {"immediate": True}),
        ("button.softener_schedule_regeneration", REGENERATE, {"immediate": False}),
        ("button.softener_refresh_telemetry", REFRESH, None),
        ("button.softener_sync_controller_clock", SET_DATETIME, None),
    ],
)
async def test_each_button_sends_its_own_command(
    hass, config_entry, entity_id, target, expected
):
    await _setup(hass, config_entry)
    with (
        patch(target, return_value="CC") as command,
        patch(DEVICES, return_value=[DEVICE]),
    ):
        await _press(hass, entity_id)
    command.assert_awaited_once()
    assert command.await_args.args[0] == SERIAL
    if expected is not None:
        assert command.await_args.kwargs == expected


async def test_the_salt_level_number_sends_the_value(hass, config_entry):
    """The unit has no salt sensor on this model: this is an input that the
    controller counts down from."""
    await _setup(hass, config_entry)
    with (
        patch(SET_SALT, return_value="CC") as command,
        patch(DEVICES, return_value=[DEVICE]),
    ):
        await hass.services.async_call(
            "number",
            "set_value",
            {"entity_id": "number.softener_salt_level", "value": 75},
            blocking=True,
        )
    command.assert_awaited_once_with(SERIAL, 75)


async def test_away_mode_switches_both_ways(hass, config_entry):
    await _setup(hass, config_entry)
    with (
        patch(AWAY, return_value="CC") as command,
        patch(DEVICES, return_value=[DEVICE]),
    ):
        await hass.services.async_call(
            "switch",
            "turn_on",
            {"entity_id": "switch.softener_away_mode"},
            blocking=True,
        )
        await hass.services.async_call(
            "switch",
            "turn_off",
            {"entity_id": "switch.softener_away_mode"},
            blocking=True,
        )
    assert [call.args for call in command.await_args_list] == [
        (SERIAL, True),
        (SERIAL, False),
    ]


async def test_bypass_uses_two_different_commands(hass, config_entry):
    """Bypass is not one boolean on this API: on and off are separate
    commands, and the timed form is an action because a switch has no
    duration."""
    await _setup(hass, config_entry)
    with (
        patch(BYPASS_ON, return_value="CC") as on,
        patch(BYPASS_OFF, return_value="CC") as off,
        patch(DEVICES, return_value=[DEVICE]),
    ):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": "switch.softener_bypass"}, blocking=True
        )
        await hass.services.async_call(
            "switch", "turn_off", {"entity_id": "switch.softener_bypass"}, blocking=True
        )
    on.assert_awaited_once_with(SERIAL)
    off.assert_awaited_once_with(SERIAL)


async def test_away_mode_reads_a_string_zero_as_off(hass, config_entry):
    """The API returns numbers as strings on some fields, and bool("0") is
    True."""
    device = {**DEVICE, "properties": {**DEVICE["properties"], "away_mode": "0"}}
    await _setup(hass, config_entry, devices=[device])
    assert hass.states.get("switch.softener_away_mode").state == "off"
    assert hass.states.get("binary_sensor.softener_away_mode").state == "off"


async def test_an_absent_bypass_reading_is_unknown_not_off(hass, config_entry):
    """No bypass state was ever captured while active, so a missing value must
    not be reported as confidently off."""
    await _setup(hass, config_entry)
    assert hass.states.get("switch.softener_bypass").state == "unknown"


async def test_the_salt_number_is_unknown_without_a_reading(hass, config_entry):
    await _setup(hass, config_entry)
    assert hass.states.get("number.softener_salt_level").state == "unknown"


async def test_the_salt_number_reports_the_stored_level(hass, config_entry):
    device = {
        **DEVICE,
        "properties": {**DEVICE["properties"], "manual_salt_level_rem_calc": 50},
    }
    await _setup(hass, config_entry, devices=[device])
    assert hass.states.get("number.softener_salt_level").state == "50.0"


async def test_a_refused_command_reaches_the_user_translated(hass, config_entry):
    """UpdateFailed would be the wrong contract here and its message reaches
    the user untranslated."""
    await _setup(hass, config_entry)
    with (
        patch(REGENERATE, side_effect=CulliganError("HTTP 503")),
        patch(DEVICES, return_value=[DEVICE]),
        pytest.raises(HomeAssistantError) as err,
    ):
        await _press(hass, "button.softener_regenerate_now")
    assert err.value.translation_key == "command_failed"


async def test_a_command_rejected_for_auth_starts_reauthentication(hass, config_entry):
    """Dead credentials fail every future command too, so the first one starts
    the flow rather than letting each press fail the same way."""
    await _setup(hass, config_entry)
    with (
        patch(REGENERATE, side_effect=CulliganAuthError("token dead")),
        patch(DEVICES, return_value=[DEVICE]),
        pytest.raises(HomeAssistantError) as err,
    ):
        await _press(hass, "button.softener_regenerate_now")
    assert err.value.translation_key == "auth_failed"

    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f for f in flows if f["context"].get("source") == "reauth"]


async def test_the_set_clock_action_sends_the_command(hass, config_entry):
    await _setup(hass, config_entry)
    with (
        patch(SET_DATETIME, return_value="CC") as command,
        patch(DEVICES, return_value=[DEVICE]),
    ):
        await hass.services.async_call(
            DOMAIN, "set_clock", {"serial_number": SERIAL}, blocking=True
        )
    command.assert_awaited_once()
    assert command.await_args.args[0] == SERIAL


async def _household_member(hass):
    """A signed-in user in the ordinary users group, as a household account is.

    The first person account is the owner, and the owner is an administrator.
    """
    if not any(u.is_owner for u in await hass.auth.async_get_users()):
        await hass.auth.async_create_user("Owner")
    user = await hass.auth.async_create_user("Household", group_ids=["system-users"])
    assert not user.is_admin
    return user


async def _administrator(hass):
    user = await hass.auth.async_create_user("Admin", group_ids=["system-admin"])
    assert user.is_admin
    return user


_SET_CLOCK_ACTION = (DOMAIN, "set_clock", {"serial_number": SERIAL}, SET_DATETIME)
_SYNC_CLOCK_BUTTON = (
    "button",
    "press",
    {"entity_id": "button.softener_sync_controller_clock"},
    SET_DATETIME,
)
_SALT_LEVEL = (
    "number",
    "set_value",
    {"entity_id": "number.softener_salt_level", "value": 75},
    SET_SALT,
)
_ADMIN_ONLY = [_SET_CLOCK_ACTION, _SYNC_CLOCK_BUTTON, _SALT_LEVEL]


@pytest.mark.parametrize(("domain", "service", "data", "target"), _ADMIN_ONLY)
async def test_a_reprogramming_control_is_refused_to_a_user_who_is_not_an_administrator(
    hass, config_entry, domain, service, data, target
):
    await _setup(hass, config_entry)
    member = await _household_member(hass)
    with (
        patch(target, return_value="CC") as command,
        patch(DEVICES, return_value=[DEVICE]),
        pytest.raises(Unauthorized),
    ):
        await hass.services.async_call(
            domain, service, data, blocking=True, context=Context(user_id=member.id)
        )
    command.assert_not_awaited()


@pytest.mark.parametrize(("domain", "service", "data", "target"), _ADMIN_ONLY)
async def test_a_reprogramming_control_runs_for_an_administrator(
    hass, config_entry, domain, service, data, target
):
    await _setup(hass, config_entry)
    admin = await _administrator(hass)
    with (
        patch(target, return_value="CC") as command,
        patch(DEVICES, return_value=[DEVICE]),
    ):
        await hass.services.async_call(
            domain, service, data, blocking=True, context=Context(user_id=admin.id)
        )
    command.assert_awaited_once()


async def test_regeneration_stays_open_to_a_household_member(hass, config_entry):
    await _setup(hass, config_entry)
    member = await _household_member(hass)
    with (
        patch(REGENERATE, return_value="CC") as command,
        patch(DEVICES, return_value=[DEVICE]),
    ):
        await hass.services.async_call(
            "button",
            "press",
            {"entity_id": "button.softener_regenerate_now"},
            blocking=True,
            context=Context(user_id=member.id),
        )
    command.assert_awaited_once()


# The bypass readings were measured on a GBX2, so these run on one.
IN_SERVICE = {
    **DEVICE,
    "model": "gbx2",
    "properties": {
        **DEVICE["properties"],
        "valve_position_1": 0,
        "unit_status_tank_1": 1,
        "time_rem_in_position": 0,
        "actual_state_dealer_bypass": 0,
    },
}
# Neither valve reading reported, so the unit's own state is unknown and the
# switch shows only what the pending commands say.
UNREPORTED = {
    **IN_SERVICE,
    "properties": {
        k: v
        for k, v in IN_SERVICE["properties"].items()
        if k not in ("valve_position_1", "unit_status_tank_1")
    },
}
BYPASSED = {
    **IN_SERVICE,
    "properties": {
        **IN_SERVICE["properties"],
        "valve_position_1": 5,
        "unit_status_tank_1": 6,
        "time_rem_in_position": 4294967295,
    },
}


# A 30-minute timed bypass with 25 minutes left.
TIMED = {
    **BYPASSED,
    "properties": {**BYPASSED["properties"], "time_rem_in_position": 25},
}
# Bypassed, with no timer reading to say which kind.
NO_TIMER = {
    **BYPASSED,
    "properties": {
        k: v for k, v in BYPASSED["properties"].items() if k != "time_rem_in_position"
    },
}
GAP = "custom_components.culligan_azure.coordinator.BYPASS_SWITCH_GAP"


async def _refresh(
    hass: HomeAssistant, entry: MockConfigEntry, devices: list[dict[str, Any]]
) -> None:
    with patch(DEVICES, return_value=devices):
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()


async def test_the_bypass_switch_shows_a_command_before_the_unit_reports_it(
    hass, config_entry, freezer
):
    """The unit reports a bypass a poll or two after the command. Reading the
    old state until then made a second press start the bypass again instead of
    ending it."""
    await _setup(hass, config_entry, devices=[IN_SERVICE])
    with patch(BYPASS_ON, return_value="CC"), patch(DEVICES, return_value=[IN_SERVICE]):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": "switch.softener_bypass"}, blocking=True
        )
    assert hass.states.get("switch.softener_bypass").state == "on"

    # A poll that still shows the old state does not undo it.
    freezer.tick(timedelta(minutes=2))
    await _refresh(hass, config_entry, [IN_SERVICE])
    assert hass.states.get("switch.softener_bypass").state == "on"

    # Once the unit reports it, the reading takes over at once, well inside
    # the five minutes a command shows for.
    await _refresh(hass, config_entry, [BYPASSED])
    assert hass.states.get("switch.softener_bypass").state == "on"
    freezer.tick(timedelta(seconds=30))
    await _refresh(hass, config_entry, [IN_SERVICE])
    assert hass.states.get("switch.softener_bypass").state == "off"


async def test_a_command_the_unit_never_acts_on_stops_showing(
    hass, config_entry, freezer
):
    await _setup(hass, config_entry, devices=[BYPASSED])
    with patch(BYPASS_OFF, return_value="CC"), patch(DEVICES, return_value=[BYPASSED]):
        await hass.services.async_call(
            "switch", "turn_off", {"entity_id": "switch.softener_bypass"}, blocking=True
        )
    switch = hass.states.get("switch.softener_bypass")
    assert switch.state == "off"
    # The unit's last report still describes the bypass, but off shows none.
    assert switch.attributes["mode"] is None

    freezer.tick(timedelta(minutes=6))
    await _refresh(hass, config_entry, [BYPASSED])
    switch = hass.states.get("switch.softener_bypass")
    assert switch.state == "on"
    assert switch.attributes["mode"] == "permanent"


def _slow_poll_entry(config_entry: MockConfigEntry, seconds: int) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title=config_entry.title,
        unique_id=config_entry.unique_id,
        data=config_entry.data,
        options={CONF_SCAN_INTERVAL: seconds},
    )


async def _tick(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, minutes: float
) -> None:
    freezer.tick(timedelta(minutes=minutes))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def test_a_command_the_unit_never_acts_on_stops_showing_without_a_poll(
    hass, config_entry, freezer
):
    """At the hourly poll interval the next poll could be an hour away, so the
    end of the five minutes reads the unit again and shows what it reports."""
    entry = _slow_poll_entry(config_entry, 3600)
    await _setup(hass, entry, devices=[BYPASSED])
    with patch(BYPASS_OFF, return_value="CC"), patch(DEVICES, return_value=[BYPASSED]):
        await hass.services.async_call(
            "switch", "turn_off", {"entity_id": SWITCH}, blocking=True
        )
    assert hass.states.get(SWITCH).state == "off"

    with patch(DEVICES, return_value=[BYPASSED]) as poll:
        await _tick(hass, freezer, 4)
        assert hass.states.get(SWITCH).state == "off"
        poll.assert_not_called()

        await _tick(hass, freezer, 2)
        assert hass.states.get(SWITCH).state == "on"
    poll.assert_called_once()


async def test_a_command_that_worked_does_not_flip_back_at_a_slow_poll(
    hass, config_entry, freezer
):
    """At a ten-minute poll the last report at the end of the five minutes was
    from before the command. Showing it flipped the switch back to off for five
    minutes while the unit was bypassed."""
    entry = _slow_poll_entry(config_entry, 600)
    await _setup(hass, entry, devices=[IN_SERVICE])
    with patch(BYPASS_ON, return_value="CC"), patch(DEVICES, return_value=[IN_SERVICE]):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": SWITCH}, blocking=True
        )
    assert hass.states.get(SWITCH).state == "on"

    with patch(DEVICES, return_value=[BYPASSED]):
        await _tick(hass, freezer, 6)
    assert hass.states.get(SWITCH).state == "on"


def _held_refusal() -> tuple[
    asyncio.Event, asyncio.Event, Callable[..., Awaitable[NoReturn]]
]:
    """A command that waits until released, then is refused."""
    started, release = asyncio.Event(), asyncio.Event()

    async def _refuse(*_args: object) -> NoReturn:
        started.set()
        await release.wait()
        raise CulliganError("nope")

    return started, release, _refuse


async def _reached(checkpoint: asyncio.Event) -> None:
    """Wait for a test's checkpoint, failing rather than hanging if the code
    under test never gets there."""
    async with asyncio.timeout(5):
        await checkpoint.wait()


def _switch_becomes(hass: HomeAssistant, state: str) -> asyncio.Event:
    """An event set when the switch next shows `state`. A command records
    what it will show before it waits its turn to be sent, so this says it
    has been recorded. Not async_block_till_done, which would wait on a held
    command too."""
    shown = asyncio.Event()

    @callback
    def _changed(event: Event) -> None:
        new = event.data["new_state"]
        if event.data["entity_id"] == SWITCH and new and new.state == state:
            shown.set()

    hass.bus.async_listen(EVENT_STATE_CHANGED, _changed)
    return shown


def _switch_off(hass: HomeAssistant) -> asyncio.Task[None]:
    return hass.async_create_task(
        hass.services.async_call(
            "switch", "turn_off", {"entity_id": SWITCH}, blocking=True
        )
    )


def _switch_on(hass: HomeAssistant) -> asyncio.Task[None]:
    return hass.async_create_task(
        hass.services.async_call(
            "switch", "turn_on", {"entity_id": SWITCH}, blocking=True
        )
    )


def _timed_bypass(hass: HomeAssistant) -> asyncio.Task[None]:
    return hass.async_create_task(
        hass.services.async_call(
            DOMAIN,
            "bypass_timed",
            {"serial_number": SERIAL, "duration": 30},
            blocking=True,
        )
    )


async def test_a_refused_command_leaves_a_later_one_showing(hass, config_entry):
    """The switch's off was still waiting on the cloud when the timed bypass
    went through. The off then failed, and putting back what was pending
    before it wiped the timed bypass's on. The unit reports neither, so only
    the queue decides what shows."""
    await _setup(hass, config_entry, devices=[UNREPORTED])
    started, release, refuse = _held_refusal()
    with (
        patch(BYPASS_OFF, side_effect=refuse),
        patch(BYPASS_TIMED, return_value="CC") as timed_sent,
        patch(DEVICES, return_value=[UNREPORTED]),
    ):
        turn_off = _switch_off(hass)
        await _reached(started)
        shown_on = _switch_becomes(hass, "on")
        timed = _timed_bypass(hass)
        await _reached(shown_on)
        # Sent after the off, so the cloud queues them in that order too.
        timed_sent.assert_not_awaited()
        release.set()
        with pytest.raises(HomeAssistantError):
            await turn_off
        await timed
    timed_sent.assert_awaited_once()
    await hass.async_block_till_done()
    assert hass.states.get(SWITCH).state == "on"


async def test_two_refused_commands_bring_neither_back(hass, config_entry):
    """Off, then a timed bypass while the off waited, both refused in that
    order. The timed bypass's failure restored the refused off, so the switch
    showed off while the unit stayed bypassed."""
    await _setup(hass, config_entry, devices=[TIMED])
    off_started, off_release, refuse_off = _held_refusal()
    timed_started, timed_release, refuse_timed = _held_refusal()
    with (
        patch(BYPASS_OFF, side_effect=refuse_off),
        patch(BYPASS_TIMED, side_effect=refuse_timed),
        patch(DEVICES, return_value=[TIMED]),
    ):
        turn_off = _switch_off(hass)
        await _reached(off_started)
        shown_on = _switch_becomes(hass, "on")
        timed = _timed_bypass(hass)
        await _reached(shown_on)
        off_release.set()
        with pytest.raises(HomeAssistantError):
            await turn_off
        await _reached(timed_started)
        timed_release.set()
        with pytest.raises(HomeAssistantError):
            await timed
    await hass.async_block_till_done()
    assert hass.states.get(SWITCH).state == "on"


async def test_a_refused_command_keeps_a_report_that_came_meanwhile(hass, config_entry):
    """Off, then a timed bypass. The unit reported the off while the timed
    bypass waited on the cloud, and then the timed bypass was refused. Putting
    back what was pending before it brought the reported off back too, so a
    bypass started in the app did not show."""
    await _setup(hass, config_entry, devices=[TIMED])
    started, release, refuse = _held_refusal()
    with patch(BYPASS_OFF, return_value="CC"), patch(DEVICES, return_value=[TIMED]):
        await hass.services.async_call(
            "switch", "turn_off", {"entity_id": SWITCH}, blocking=True
        )
    with (
        patch(BYPASS_TIMED, side_effect=refuse),
        patch(DEVICES, return_value=[IN_SERVICE]),
    ):
        timed = _timed_bypass(hass)
        await _reached(started)
        # Not _refresh: waiting for every task would wait on the held command.
        await config_entry.runtime_data.async_refresh()
        release.set()
        with pytest.raises(HomeAssistantError):
            await timed
    await hass.async_block_till_done()

    await _refresh(hass, config_entry, [TIMED])
    assert hass.states.get(SWITCH).state == "on"


async def test_a_refused_command_does_not_hold_the_window_open(
    hass, config_entry, freezer
):
    """Each refused command started the window again, so a retrying automation
    during a cloud outage kept an ignored command showing indefinitely."""
    entry = _slow_poll_entry(config_entry, 3600)
    await _setup(hass, entry, devices=[BYPASSED])
    with patch(BYPASS_OFF, return_value="CC"), patch(DEVICES, return_value=[BYPASSED]):
        await hass.services.async_call(
            "switch", "turn_off", {"entity_id": SWITCH}, blocking=True
        )
    with patch(DEVICES, return_value=[BYPASSED]):
        await _tick(hass, freezer, 4.5)
        with (
            patch(BYPASS_ON, side_effect=CulliganError("nope")),
            pytest.raises(HomeAssistantError),
        ):
            await hass.services.async_call(
                "switch", "turn_on", {"entity_id": SWITCH}, blocking=True
            )
        assert hass.states.get(SWITCH).state == "off"

        # Five minutes after the only accepted command, not after the refusal.
        await _tick(hass, freezer, 1)
    assert hass.states.get(SWITCH).state == "on"


async def test_a_refusal_takes_out_its_own_command_not_an_equal_one(hass, config_entry):
    """On, off, on, with the last on refused: the queue holds two ons, and the
    refusal must take out the second, leaving off as the newest command."""
    await _setup(hass, config_entry, devices=[IN_SERVICE])
    coordinator = config_entry.runtime_data
    first = coordinator.bypass_commanded(SERIAL, True)
    coordinator.bypass_commanded(SERIAL, False)
    refused = coordinator.bypass_commanded(SERIAL, True)

    coordinator.bypass_command_failed(SERIAL, refused)
    assert coordinator.bypass_shown(SERIAL, True) is False
    # The first on is still awaited, so a report reading off clears nothing.
    await _refresh(hass, config_entry, [IN_SERVICE])
    assert coordinator.bypass_shown(SERIAL, True) is False
    assert first.wanted is True


async def test_one_report_clears_a_repeated_command(hass, config_entry):
    """On twice: one report of the bypass answers both."""
    await _setup(hass, config_entry, devices=[IN_SERVICE])
    coordinator = config_entry.runtime_data
    for command in (
        coordinator.bypass_commanded(SERIAL, True),
        coordinator.bypass_commanded(SERIAL, True),
    ):
        command.sent = True
    assert coordinator.bypass_shown(SERIAL, False) is True
    await _refresh(hass, config_entry, [BYPASSED])

    # Nothing is pending, so the unit's next report shows at once.
    await _refresh(hass, config_entry, [IN_SERVICE])
    assert hass.states.get(SWITCH).state == "off"


async def test_a_command_sent_during_the_window_end_read_keeps_showing(
    hass, config_entry, freezer
):
    """The window ended and the unit was being read again when a timed bypass
    was recorded. The end of the old window must not clear the new command."""
    entry = _slow_poll_entry(config_entry, 3600)
    await _setup(hass, entry, devices=[IN_SERVICE])
    with patch(BYPASS_ON, return_value="CC"), patch(DEVICES, return_value=[IN_SERVICE]):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": SWITCH}, blocking=True
        )
    started, release = asyncio.Event(), asyncio.Event()

    async def _held_read(*_args):
        started.set()
        await release.wait()
        return [IN_SERVICE]

    with patch(DEVICES, side_effect=_held_read):
        freezer.tick(timedelta(minutes=5, seconds=1))
        async_fire_time_changed(hass)
        await _reached(started)
        # What the bypass_timed action records before it sends.
        entry.runtime_data.bypass_commanded(SERIAL, True)
        release.set()
        await hass.async_block_till_done()
    assert hass.states.get(SWITCH).state == "on"


async def test_no_bypass_window_starts_after_shutdown(hass, config_entry):
    """A command that fails after the entry unloaded put its old window back,
    with a timer nothing would cancel."""
    await _setup(hass, config_entry, devices=[BYPASSED])
    coordinator = config_entry.runtime_data
    command = coordinator.bypass_commanded(SERIAL, False)
    assert coordinator.bypass_shown(SERIAL, True) is False
    await coordinator.async_shutdown()
    assert coordinator.bypass_shown(SERIAL, True) is True

    coordinator.bypass_command_failed(SERIAL, command)
    coordinator.bypass_commanded(SERIAL, False)
    assert coordinator.bypass_shown(SERIAL, True) is True


async def test_a_timed_bypass_replaces_a_pending_turn_off(hass, config_entry):
    """Off, then a timed bypass before the unit reported the off: the switch
    showed off until the off's five minutes ran out."""
    await _setup(hass, config_entry, devices=[TIMED])
    with patch(BYPASS_OFF, return_value="CC"), patch(DEVICES, return_value=[TIMED]):
        await hass.services.async_call(
            "switch", "turn_off", {"entity_id": SWITCH}, blocking=True
        )
    assert hass.states.get(SWITCH).state == "off"

    with (
        patch(BYPASS_TIMED, return_value="CC"),
        patch(DEVICES, return_value=[TIMED]),
    ):
        await hass.services.async_call(
            DOMAIN,
            "bypass_timed",
            {"serial_number": SERIAL, "duration": 30},
            blocking=True,
        )
    assert hass.states.get(SWITCH).state == "on"

    await _refresh(hass, config_entry, [TIMED])
    assert hass.states.get(SWITCH).state == "on"


async def test_a_quick_reversal_is_not_cleared_by_the_report_before_it(
    hass, config_entry
):
    """On, then off, before the unit reported the on. The report from before
    either command reads off, and cleared the pending off, so the on that
    followed it showed though off was the last command."""
    await _setup(hass, config_entry, devices=[IN_SERVICE])
    with (
        patch(BYPASS_ON, return_value="CC"),
        patch(BYPASS_OFF, return_value="CC"),
        patch(DEVICES, return_value=[IN_SERVICE]),
    ):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": SWITCH}, blocking=True
        )
        await hass.services.async_call(
            "switch", "turn_off", {"entity_id": SWITCH}, blocking=True
        )
    assert hass.states.get(SWITCH).state == "off"

    # The unit works through the queue: the on, then the off.
    await _refresh(hass, config_entry, [IN_SERVICE])
    assert hass.states.get(SWITCH).state == "off"
    await _refresh(hass, config_entry, [BYPASSED])
    assert hass.states.get(SWITCH).state == "off"
    await _refresh(hass, config_entry, [IN_SERVICE])
    assert hass.states.get(SWITCH).state == "off"

    # Both are reported, so a bypass started at the unit now shows.
    await _refresh(hass, config_entry, [BYPASSED])
    assert hass.states.get(SWITCH).state == "on"


async def test_a_new_app_bypass_after_queued_off_is_ended_before_timed_start(
    hass, config_entry
):
    """An old Off cannot prove the app's newer permanent bypass will end."""
    await _setup(hass, config_entry, devices=[IN_SERVICE])
    sent, off, permanent, timed = _sent_in_order()
    with (
        patch(GAP, 0),
        patch(BYPASS_OFF, off),
        patch(BYPASS_ON, permanent),
        patch(BYPASS_TIMED, timed),
        patch(DEVICES, return_value=[IN_SERVICE]),
    ):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": SWITCH}, blocking=True
        )
        await hass.services.async_call(
            "switch", "turn_off", {"entity_id": SWITCH}, blocking=True
        )
        await _refresh(hass, config_entry, [IN_SERVICE])
        await _refresh(hass, config_entry, [BYPASSED])
        await _timed_bypass(hass)
    assert sent == ["permanent", "off", "off", "timed"]


async def test_a_refused_timed_bypass_puts_back_the_pending_command(hass, config_entry):
    await _setup(hass, config_entry, devices=[TIMED])
    with patch(BYPASS_OFF, return_value="CC"), patch(DEVICES, return_value=[TIMED]):
        await hass.services.async_call(
            "switch", "turn_off", {"entity_id": SWITCH}, blocking=True
        )
    with (
        patch(BYPASS_TIMED, side_effect=CulliganError("nope")),
        pytest.raises(HomeAssistantError),
    ):
        await hass.services.async_call(
            DOMAIN,
            "bypass_timed",
            {"serial_number": SERIAL, "duration": 30},
            blocking=True,
        )
    assert hass.states.get(SWITCH).state == "off"


def _sent_in_order() -> tuple[list[str], AsyncMock, AsyncMock, AsyncMock]:
    """Mocks for the three bypass commands, recording the order they ran in."""
    sent: list[str] = []

    def _mock(name: str) -> AsyncMock:
        return AsyncMock(side_effect=lambda *_a: sent.append(name) or "CC")

    return sent, _mock("off"), _mock("permanent"), _mock("timed")


async def test_turning_bypass_on_during_a_timed_one_ends_it_first(hass, config_entry):
    """The unit ignores a permanent bypass while a timed one runs: live, the
    timer kept counting down. Off and then permanent, 5 s apart, worked."""
    await _setup(hass, config_entry, devices=[TIMED])
    sent, off, permanent, _timed = _sent_in_order()
    with (
        patch(GAP, 0),
        patch(BYPASS_OFF, off),
        patch(BYPASS_ON, permanent),
        patch(DEVICES, return_value=[TIMED]),
    ):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": SWITCH}, blocking=True
        )
    assert sent == ["off", "permanent"]
    assert hass.states.get(SWITCH).state == "on"

    # The unit leaves the timed bypass, then starts the permanent one.
    await _refresh(hass, config_entry, [IN_SERVICE])
    assert hass.states.get(SWITCH).state == "on"
    await _refresh(hass, config_entry, [BYPASSED])
    switch = hass.states.get(SWITCH)
    assert switch.state == "on"
    assert switch.attributes["mode"] == "permanent"


async def test_a_timed_bypass_during_a_permanent_one_ends_it_first(hass, config_entry):
    """Live, a timed bypass sent during a permanent one changed nothing."""
    await _setup(hass, config_entry, devices=[BYPASSED])
    sent, off, _permanent, timed = _sent_in_order()
    with (
        patch(GAP, 0),
        patch(BYPASS_OFF, off),
        patch(BYPASS_TIMED, timed),
        patch(DEVICES, return_value=[BYPASSED]),
    ):
        await hass.services.async_call(
            DOMAIN,
            "bypass_timed",
            {"serial_number": SERIAL, "duration": 30},
            blocking=True,
        )
    assert sent == ["off", "timed"]
    timed.assert_awaited_once_with(SERIAL, 30)
    assert hass.states.get(SWITCH).state == "on"


@pytest.mark.parametrize(
    ("devices", "domain", "service", "data", "target", "after"),
    [
        # The same kind already running, or no bypass at all: one command.
        ([BYPASSED], "switch", "turn_on", {"entity_id": SWITCH}, BYPASS_ON, BYPASSED),
        (
            [IN_SERVICE],
            "switch",
            "turn_on",
            {"entity_id": SWITCH},
            BYPASS_ON,
            BYPASSED,
        ),
        (
            [TIMED],
            DOMAIN,
            "bypass_timed",
            {"serial_number": SERIAL, "duration": 30},
            BYPASS_TIMED,
            TIMED,
        ),
        # A model whose bypass nobody has measured keeps the one command.
        (
            [{**TIMED, "model": "GBX"}],
            "switch",
            "turn_on",
            {"entity_id": SWITCH},
            BYPASS_ON,
            {**BYPASSED, "model": "GBX"},
        ),
    ],
)
async def test_otherwise_a_bypass_is_one_command(
    hass, config_entry, devices, domain, service, data, target, after
):
    await _setup(hass, config_entry, devices=devices)
    with (
        patch(BYPASS_OFF, return_value="CC") as off,
        patch(target, return_value="CC") as command,
        patch(DEVICES, return_value=devices),
    ):
        await hass.services.async_call(domain, service, data, blocking=True)
    off.assert_not_awaited()
    command.assert_awaited_once()
    assert hass.states.get(SWITCH).state == "on"

    # Once the unit reports the bypass nothing is pending, so its next report
    # shows as it is.
    await _refresh(hass, config_entry, [after])
    await _refresh(hass, config_entry, [IN_SERVICE])
    assert hass.states.get(SWITCH).state == "off"


async def test_a_refused_end_of_the_timed_bypass_sends_nothing_more(hass, config_entry):
    await _setup(hass, config_entry, devices=[TIMED])
    with (
        patch(GAP, 0),
        patch(BYPASS_OFF, side_effect=CulliganError("nope")),
        patch(BYPASS_ON, return_value="CC") as permanent,
        pytest.raises(HomeAssistantError) as raised,
    ):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": SWITCH}, blocking=True
        )
    permanent.assert_not_awaited()
    assert raised.value.translation_key == "command_failed"
    switch = hass.states.get(SWITCH)
    assert switch.state == "on"
    assert switch.attributes["mode"] == "timed"


async def test_a_refused_start_after_the_end_shows_off(hass, config_entry):
    """The off went through, so the unit is leaving the bypass."""
    await _setup(hass, config_entry, devices=[TIMED])
    with (
        patch(GAP, 0),
        patch(BYPASS_OFF, return_value="CC"),
        patch(BYPASS_ON, side_effect=CulliganError("nope")),
        patch(DEVICES, return_value=[TIMED]),
        pytest.raises(HomeAssistantError) as raised,
    ):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": SWITCH}, blocking=True
        )
    assert hass.states.get(SWITCH).state == "off"
    # Not the plain refusal: the bypass the unit was in has ended.
    assert raised.value.translation_key == "bypass_start_refused"
    assert raised.value.translation_placeholders == {"error": "nope"}


async def test_a_timed_bypass_after_a_pending_turn_on_ends_it_first(hass, config_entry):
    """Switch on, then a timed bypass before the unit reported the on: the
    report still read in service, so the timed bypass went alone and the unit,
    by then in permanent bypass, ignored it."""
    await _setup(hass, config_entry, devices=[IN_SERVICE])
    sent, off, permanent, timed = _sent_in_order()
    with (
        patch(GAP, 0),
        patch(BYPASS_OFF, off),
        patch(BYPASS_ON, permanent),
        patch(BYPASS_TIMED, timed),
        patch(DEVICES, return_value=[IN_SERVICE]),
    ):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": SWITCH}, blocking=True
        )
        await _timed_bypass(hass)
    assert sent == ["permanent", "off", "timed"]
    assert hass.states.get(SWITCH).state == "on"


async def test_a_bypass_of_unknown_kind_is_ended_first(hass, config_entry):
    """Bypassed, with no timer reading to tell which kind: it may be the
    other kind, which would make the unit ignore the new one."""
    await _setup(hass, config_entry, devices=[NO_TIMER])
    sent, off, _permanent, timed = _sent_in_order()
    with (
        patch(GAP, 0),
        patch(BYPASS_OFF, off),
        patch(BYPASS_TIMED, timed),
        patch(DEVICES, return_value=[NO_TIMER]),
    ):
        await _timed_bypass(hass)
    assert sent == ["off", "timed"]


async def test_a_turn_off_during_the_gap_replaces_the_start(hass, config_entry):
    """Switch off while a timed bypass waited out the gap after ending the
    permanent one. The timed bypass still went out after the off and put the
    softener back in bypass."""
    await _setup(hass, config_entry, devices=[BYPASSED])
    sent, _off, _permanent, timed = _sent_in_order()
    first_off, release = asyncio.Event(), asyncio.Event()

    async def _off(*_args: object) -> str:
        sent.append("off")
        if not first_off.is_set():
            first_off.set()
            await release.wait()
        return "CC"

    with (
        patch(GAP, 0),
        patch(BYPASS_OFF, side_effect=_off),
        patch(BYPASS_TIMED, timed),
        patch(DEVICES, return_value=[BYPASSED]),
    ):
        start = _timed_bypass(hass)
        await _reached(first_off)
        shown_off = _switch_becomes(hass, "off")
        turn_off = _switch_off(hass)
        await _reached(shown_off)
        release.set()
        await start
        await turn_off
    assert sent == ["off", "off"]
    assert hass.states.get(SWITCH).state == "off"


async def test_a_start_cancelled_in_the_gap_does_not_show_on(hass, config_entry):
    """Cancelled after the off went out and before the start did: the start
    stayed pending, so the switch showed on while the unit left bypass."""
    await _setup(hass, config_entry, devices=[TIMED])
    coordinator = config_entry.runtime_data
    sent, off, permanent, _timed = _sent_in_order()
    request_refresh = coordinator.async_request_refresh
    off_done = asyncio.Event()

    async def _refreshed() -> None:
        await request_refresh()
        off_done.set()

    with (
        patch(GAP, 3600),
        patch(BYPASS_OFF, off),
        patch(BYPASS_ON, permanent),
        patch(DEVICES, return_value=[TIMED]),
        patch.object(coordinator, "async_request_refresh", _refreshed),
    ):
        turn_on = _switch_on(hass)
        # The start is now waiting out the gap.
        await _reached(off_done)
        turn_on.cancel()
        with pytest.raises(asyncio.CancelledError):
            await turn_on
    await hass.async_block_till_done()
    assert sent == ["off"]
    assert hass.states.get(SWITCH).state == "off"


async def test_a_refusal_leaves_the_window_of_the_newest_command_left(
    hass, config_entry, freezer
):
    """Off accepted, then two commands near the end of its window, both
    refused in the order sent. The second refusal put back the first refused
    command's window, so the off showed 4 minutes 20 longer."""
    entry = _slow_poll_entry(config_entry, 3600)
    await _setup(hass, entry, devices=[BYPASSED])
    coordinator = entry.runtime_data
    coordinator.bypass_commanded(SERIAL, False)
    with patch(DEVICES, return_value=[BYPASSED]):
        await _tick(hass, freezer, 4 + 20 / 60)
        first = coordinator.bypass_commanded(SERIAL, True)
        await _tick(hass, freezer, 1 / 60)
        second = coordinator.bypass_commanded(SERIAL, True)
        coordinator.bypass_command_failed(SERIAL, first)
        coordinator.bypass_command_failed(SERIAL, second)
        assert hass.states.get(SWITCH).state == "off"

        # The off's own window ends at 5:00.
        await _tick(hass, freezer, 1)
    assert hass.states.get(SWITCH).state == "on"


async def test_a_refused_off_ahead_of_a_start_still_ends_the_other_kind(
    hass, config_entry
):
    """Switch off during a permanent bypass, then a timed bypass while the off
    waited on the cloud. The start went alone, read against the pending off,
    so when the off was refused the unit stayed in permanent bypass and
    ignored it."""
    await _setup(hass, config_entry, devices=[BYPASSED])
    sent, _off, _permanent, timed = _sent_in_order()
    started, release = asyncio.Event(), asyncio.Event()

    async def _off(*_args: object) -> str:
        sent.append("off")
        if not started.is_set():
            started.set()
            await release.wait()
            raise CulliganError("nope")
        return "CC"

    with (
        patch(GAP, 0),
        patch(BYPASS_OFF, side_effect=_off),
        patch(BYPASS_TIMED, timed),
        patch(DEVICES, return_value=[BYPASSED]),
    ):
        turn_off = _switch_off(hass)
        await _reached(started)
        shown_on = _switch_becomes(hass, "on")
        start = _timed_bypass(hass)
        await _reached(shown_on)
        release.set()
        with pytest.raises(HomeAssistantError):
            await turn_off
        await start
    assert sent == ["off", "off", "timed"]
    assert hass.states.get(SWITCH).state == "on"


async def test_a_cancelled_command_in_the_gap_does_not_drop_the_start(
    hass, config_entry
):
    """A switch off given during the gap and cancelled before it was sent
    still counted as replacing the start, so no timed bypass went out."""
    await _setup(hass, config_entry, devices=[BYPASSED])
    sent, _off, _permanent, timed = _sent_in_order()
    first_off, release = asyncio.Event(), asyncio.Event()

    async def _off(*_args: object) -> str:
        sent.append("off")
        first_off.set()
        await release.wait()
        return "CC"

    with (
        patch(GAP, 0),
        patch(BYPASS_OFF, side_effect=_off),
        patch(BYPASS_TIMED, timed),
        patch(DEVICES, return_value=[BYPASSED]),
    ):
        start = _timed_bypass(hass)
        await _reached(first_off)
        shown_off = _switch_becomes(hass, "off")
        turn_off = _switch_off(hass)
        await _reached(shown_off)
        turn_off.cancel()
        with pytest.raises(asyncio.CancelledError):
            await turn_off
        release.set()
        await start
    assert sent == ["off", "timed"]
    assert hass.states.get(SWITCH).state == "on"


async def test_a_report_does_not_count_for_a_command_not_yet_sent(hass, config_entry):
    """A start waiting its turn is not something the unit has done. A report
    of a bypass started some other way cleared it, so the unit's next report
    showed off before the start was even sent."""
    await _setup(hass, config_entry, devices=[IN_SERVICE])
    coordinator = config_entry.runtime_data
    coordinator.bypass_commanded(SERIAL, True)
    await _refresh(hass, config_entry, [BYPASSED])
    await _refresh(hass, config_entry, [IN_SERVICE])
    assert hass.states.get(SWITCH).state == "on"


async def test_a_bypass_of_the_other_kind_does_not_clear_a_start(hass, config_entry):
    """After the timed bypass ended for a permanent one, a timed bypass
    started some other way cleared the pending permanent start. A timed
    bypass asked for next then went alone, and the unit, once the permanent
    start took effect, ignored it."""
    await _setup(hass, config_entry, devices=[TIMED])
    sent, off, permanent, timed = _sent_in_order()
    with (
        patch(GAP, 0),
        patch(BYPASS_OFF, off),
        patch(BYPASS_ON, permanent),
        patch(BYPASS_TIMED, timed),
        patch(DEVICES, return_value=[TIMED]),
    ):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": SWITCH}, blocking=True
        )
        await _refresh(hass, config_entry, [IN_SERVICE])
        await _refresh(hass, config_entry, [TIMED])
        await _timed_bypass(hass)
    assert sent == ["off", "permanent", "off", "timed"]


async def test_a_start_reported_as_the_other_kind_is_ended_first(hass, config_entry):
    """A permanent start still pending, and the unit reports a timed bypass
    started from the app: a second permanent start went alone, and the unit
    ignored it while the timed one ran."""
    await _setup(hass, config_entry, devices=[IN_SERVICE])
    sent, off, permanent, _timed = _sent_in_order()
    with (
        patch(GAP, 0),
        patch(BYPASS_OFF, off),
        patch(BYPASS_ON, permanent),
        patch(DEVICES, return_value=[IN_SERVICE]),
    ):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": SWITCH}, blocking=True
        )
        await _refresh(hass, config_entry, [TIMED])
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": SWITCH}, blocking=True
        )
    assert sent == ["permanent", "off", "permanent"]


@pytest.mark.parametrize("between", [TIMED, IN_SERVICE])
async def test_a_report_from_before_a_start_does_not_end_it(
    hass, config_entry, between
):
    """The unit still reports the timed bypass a permanent start replaced, as
    it does for about 2 min, or reports the off ahead of the start. A second
    permanent start ended the bypass for 5 s and sent the permanent one
    again."""
    await _setup(hass, config_entry, devices=[TIMED])
    sent, off, permanent, _timed = _sent_in_order()
    with (
        patch(GAP, 0),
        patch(BYPASS_OFF, off),
        patch(BYPASS_ON, permanent),
        patch(DEVICES, return_value=[TIMED]),
    ):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": SWITCH}, blocking=True
        )
    await _refresh(hass, config_entry, [between])
    with (
        patch(GAP, 0),
        patch(BYPASS_OFF, off),
        patch(BYPASS_ON, permanent),
        patch(DEVICES, return_value=[between]),
    ):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": SWITCH}, blocking=True
        )
    assert sent == ["off", "permanent", "permanent"]


async def test_a_new_timed_report_after_off_conflicts_with_pending_permanent(
    hass, config_entry
):
    """A fresh timed bypass from the app after the conversion's off is not
    the old timed report that was present when permanent was requested.
    """
    await _setup(hass, config_entry, devices=[TIMED])
    sent, off, permanent, _timed = _sent_in_order()
    with (
        patch(GAP, 0),
        patch(BYPASS_OFF, off),
        patch(BYPASS_ON, permanent),
        patch(DEVICES, return_value=[TIMED]),
    ):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": SWITCH}, blocking=True
        )
    await _refresh(hass, config_entry, [IN_SERVICE])
    await _refresh(hass, config_entry, [TIMED])
    with (
        patch(GAP, 0),
        patch(BYPASS_OFF, off),
        patch(BYPASS_ON, permanent),
        patch(DEVICES, return_value=[TIMED]),
    ):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": SWITCH}, blocking=True
        )
    assert sent == ["off", "permanent", "off", "permanent"]


async def test_a_start_not_yet_reported_is_not_ended_first(hass, config_entry):
    """Until the unit reports a bypass, the pending start's kind stands."""
    await _setup(hass, config_entry, devices=[IN_SERVICE])
    sent, off, permanent, _timed = _sent_in_order()
    with (
        patch(GAP, 0),
        patch(BYPASS_OFF, off),
        patch(BYPASS_ON, permanent),
        patch(DEVICES, return_value=[IN_SERVICE]),
    ):
        for _ in range(2):
            await hass.services.async_call(
                "switch", "turn_on", {"entity_id": SWITCH}, blocking=True
            )
    assert sent == ["permanent", "permanent"]


@pytest.mark.parametrize("report", [NO_TIMER, {**TIMED, "model": "GBX"}])
async def test_a_bypass_of_unknown_kind_clears_a_start(hass, config_entry, report):
    """With no timer reading, or on a model whose readings nobody measured,
    the report cannot say which kind is running, so any bypass clears it."""
    await _setup(hass, config_entry, devices=[{**IN_SERVICE, "model": report["model"]}])
    with (
        patch(BYPASS_ON, return_value="CC"),
        patch(DEVICES, return_value=[report]),
    ):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": SWITCH}, blocking=True
        )
    await _refresh(hass, config_entry, [report])
    await _refresh(hass, config_entry, [{**IN_SERVICE, "model": report["model"]}])
    assert hass.states.get(SWITCH).state == "off"


async def test_an_accepted_off_stays_when_the_refresh_is_cancelled(hass, config_entry):
    """Cancelled while reading the unit after the cloud accepted the off:
    the off and the start both came out of the queue, so the switch showed
    the timed bypass the unit was leaving."""
    await _setup(hass, config_entry, devices=[TIMED])
    sent, off, permanent, _timed = _sent_in_order()
    reading, release = asyncio.Event(), asyncio.Event()

    async def _held_read(*_args: object) -> list[dict[str, Any]]:
        reading.set()
        await release.wait()
        return [TIMED]

    with (
        patch(GAP, 0),
        patch(BYPASS_OFF, off),
        patch(BYPASS_ON, permanent),
        patch(DEVICES, side_effect=_held_read),
    ):
        turn_on = _switch_on(hass)
        await _reached(reading)
        turn_on.cancel()
        with pytest.raises(asyncio.CancelledError):
            await turn_on
        release.set()
    assert sent == ["off"]
    # The cancelled read left the entities unavailable until the next one.
    await _refresh(hass, config_entry, [TIMED])
    assert hass.states.get(SWITCH).state == "off"


@pytest.mark.parametrize(
    ("device", "service", "shown"),
    [(BYPASSED, "turn_off", "off"), (IN_SERVICE, "turn_on", "on")],
)
async def test_an_accepted_command_stays_when_the_refresh_is_cancelled(
    hass, config_entry, device, service, shown
):
    """The cloud accepted the command, so the unit is carrying it out even
    if the read after it is cancelled."""
    await _setup(hass, config_entry, devices=[device])
    reading, release = asyncio.Event(), asyncio.Event()

    async def _held_read(*_args: object) -> list[dict[str, Any]]:
        reading.set()
        await release.wait()
        return [device]

    with (
        patch(BYPASS_OFF, return_value="CC"),
        patch(BYPASS_ON, return_value="CC"),
        patch(DEVICES, side_effect=_held_read),
    ):
        command = hass.async_create_task(
            hass.services.async_call(
                "switch", service, {"entity_id": SWITCH}, blocking=True
            )
        )
        await _reached(reading)
        command.cancel()
        with pytest.raises(asyncio.CancelledError):
            await command
        release.set()
    # The cancelled read failed, and the switch says so at once.
    assert hass.states.get(SWITCH).state == "unavailable"
    await _refresh(hass, config_entry, [device])
    assert hass.states.get(SWITCH).state == shown


OTHER = {**IN_SERVICE, "serialNumber": "GBX2-OTHER", "properties": {}}
DATAPOINTS = f"{CLIENT}.async_get_datapoints"


async def test_a_start_during_a_poll_reads_the_report_that_poll_cleared(
    hass, config_entry
):
    """A poll read the timed bypass, cleared the pending command for it, and
    was still reading a second softener when the switch turned on. The
    switch read the published data, still in service, and sent permanent
    alone, which the unit ignores during a timed bypass."""
    with patch(DATAPOINTS, return_value={}):
        await _setup(hass, config_entry, devices=[IN_SERVICE, OTHER])
    coordinator = config_entry.runtime_data
    coordinator.bypass_commanded(SERIAL, True, "timed").sent = True
    sent, off, permanent, _timed = _sent_in_order()
    reading, release = asyncio.Event(), asyncio.Event()
    held = True

    async def _other(*_args: object) -> dict[str, Any]:
        nonlocal held
        if held:
            held = False
            reading.set()
            await release.wait()
        return {}

    with (
        patch(GAP, 0),
        patch(BYPASS_OFF, off),
        patch(BYPASS_ON, permanent),
        patch(DEVICES, return_value=[TIMED, OTHER]),
        patch(DATAPOINTS, side_effect=_other),
    ):
        poll = hass.async_create_task(coordinator.async_refresh())
        await _reached(reading)
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": SWITCH}, blocking=True
        )
        release.set()
        await poll
    assert sent == ["off", "permanent"]


async def test_a_start_during_a_poll_reads_that_polls_model_too(hass, config_entry):
    """The published entry had no model and the serial no GBX2 prefix. The
    poll in progress had read the model and a timed bypass, but the start
    took the model from the published entry and sent permanent alone."""
    unnamed = {**IN_SERVICE, "model": None}
    with patch(DATAPOINTS, return_value={}):
        await _setup(hass, config_entry, devices=[unnamed, OTHER])
    coordinator = config_entry.runtime_data
    sent, off, permanent, _timed = _sent_in_order()
    reading, release = asyncio.Event(), asyncio.Event()
    held = True

    async def _other(*_args: object) -> dict[str, Any]:
        nonlocal held
        if held:
            held = False
            reading.set()
            await release.wait()
        return {}

    with (
        patch(GAP, 0),
        patch(BYPASS_OFF, off),
        patch(BYPASS_ON, permanent),
        patch(DEVICES, return_value=[TIMED, OTHER]),
        patch(DATAPOINTS, side_effect=_other),
    ):
        poll = hass.async_create_task(coordinator.async_refresh())
        await _reached(reading)
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": SWITCH}, blocking=True
        )
        release.set()
        await poll
    assert sent == ["off", "permanent"]


async def test_the_switch_reads_the_report_that_cleared_its_command(hass, config_entry):
    """A poll read the timed bypass and cleared the pending command for it,
    then waited on a second softener. Anything that updated the entities
    meanwhile showed the published data: in service, so off."""
    with patch(DATAPOINTS, return_value={}):
        await _setup(hass, config_entry, devices=[IN_SERVICE, OTHER])
    coordinator = config_entry.runtime_data
    coordinator.bypass_commanded(SERIAL, True, "timed").sent = True
    reading, release = asyncio.Event(), asyncio.Event()

    async def _other(*_args: object) -> dict[str, Any]:
        reading.set()
        await release.wait()
        return {}

    with (
        patch(DEVICES, return_value=[TIMED, OTHER]),
        patch(DATAPOINTS, side_effect=_other),
    ):
        poll = hass.async_create_task(coordinator.async_refresh())
        await _reached(reading)
        coordinator.async_update_listeners()
        switch = hass.states.get(SWITCH)
        assert switch.state == "on"
        assert switch.attributes["mode"] == "timed"
        release.set()
        await poll


async def test_a_refused_bypass_command_shows_the_real_state(hass, config_entry):
    await _setup(hass, config_entry, devices=[IN_SERVICE])
    with (
        patch(BYPASS_ON, side_effect=CulliganError("nope")),
        pytest.raises(HomeAssistantError),
    ):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": "switch.softener_bypass"}, blocking=True
        )
    assert hass.states.get("switch.softener_bypass").state == "off"
