"""Tests for the Smart Meter B-Route sensor."""

import asyncio
from datetime import datetime
from typing import Any
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
from momonga import (
    EchonetPropertyCode,
    MomongaError,
    MomongaNeedToReopen,
    MomongaRuntimeError,
    MomongaSkScanFailure,
)
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.route_b_smart_meter.const import DEFAULT_SCAN_INTERVAL
from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_registry import EntityRegistry

from .conftest import MeterNotifications

DEVICE_PREFIX = "route_b_smart_meter_01234567890123456789012345f789_"
ENTITY_PREFIX = f"sensor.{DEVICE_PREFIX}"

FIXED_TIME = EchonetPropertyCode.cumulative_energy_measured_at_fixed_time
FIXED_TIME_REVERSED = (
    EchonetPropertyCode.cumulative_energy_measured_at_fixed_time_reversed
)
FAULT_STATUS = EchonetPropertyCode.fault_status


def _fixed_time(local_time: str, energy: float | None) -> dict[str, Any]:
    """Return a half-hour reading the way momonga parses it."""
    return {
        "timestamp": datetime.fromisoformat(f"2026-12-28 {local_time}"),
        "cumulative energy": energy,
    }


def _state(hass: HomeAssistant, key: str, domain: str = "sensor") -> str:
    """Return the state of an entity."""
    state = hass.states.get(f"{domain}.{DEVICE_PREFIX}{key}")
    assert state is not None
    return state.state


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Set up the integration."""
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _poll(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Let the next poll come due."""
    freezer.tick(DEFAULT_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def _poll_at(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, local_time: str
) -> None:
    """Let a poll come due at a time of day at the meter."""
    freezer.move_to(f"2026-12-28 {local_time}+09:00")
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


@pytest.fixture
async def at_the_meter(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Put Home Assistant in the time zone of the meter, at 12:10."""
    await hass.config.async_set_time_zone("Asia/Tokyo")
    freezer.move_to("2026-12-28 12:10:00+09:00")


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "optional_readings")
async def test_route_b_smart_meter_sensor_update(
    hass: HomeAssistant,
    mock_async_momonga: MagicMock,
    freezer: FrozenDateTimeFactory,
    entity_registry: EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the sensors of a meter that supports every property."""
    await hass.config.async_set_time_zone("Asia/Tokyo")
    mock_async_momonga.return_value.lqi = 200
    mock_async_momonga.return_value.rssi = -49.27
    with patch(
        "homeassistant.components.route_b_smart_meter.PLATFORMS", [Platform.SENSOR]
    ):
        await _setup(hass, mock_config_entry)
    await _poll(hass, freezer)
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "mock_async_momonga")
async def test_sensors_without_optional_support(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test only the base sensors exist when the meter and module offer no more."""
    await _setup(hass, mock_config_entry)

    assert set(hass.states.async_entity_ids()) == {
        f"{ENTITY_PREFIX}{key}"
        for key in (
            "instantaneous_current_r_phase",
            "instantaneous_current_t_phase",
            "instantaneous_power",
            "total_consumption",
        )
    }


@pytest.mark.usefixtures("optional_readings")
async def test_diagnostic_sensors_disabled_by_default(
    hass: HomeAssistant,
    mock_async_momonga: MagicMock,
    entity_registry: EntityRegistry,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test which sensors a user has to enable first."""
    mock_async_momonga.return_value.lqi = 200
    mock_async_momonga.return_value.rssi = -49.27
    await _setup(hass, mock_config_entry)

    assert {entity.entity_id for entity in entity_registry.entities.values()} - set(
        hass.states.async_entity_ids()
    ) == {
        f"{ENTITY_PREFIX}{key}"
        for key in ("fixed_time_energy_timestamp", "link_quality", "signal_strength")
    }


@pytest.mark.usefixtures("at_the_meter", "optional_readings")
async def test_poll_is_a_single_request(
    hass: HomeAssistant,
    mock_async_momonga: MagicMock,
    freezer: FrozenDateTimeFactory,
    readings: dict[EchonetPropertyCode, Any],
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test every value is refreshed with one request to the meter."""
    await _setup(hass, mock_config_entry)

    client = mock_async_momonga.return_value
    client.reset_mock()
    # The clock stands still, so a poll that pauses would not finish
    client.internal_xmit_interval = 5
    readings[EchonetPropertyCode.instantaneous_power] = 13
    await _poll(hass, freezer)

    assert [name for name, _, _ in client.method_calls] == ["request_to_get"]
    assert _state(hass, "instantaneous_power") == "13"


async def test_route_b_smart_meter_sensor_no_update(
    hass: HomeAssistant,
    mock_async_momonga: MagicMock,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the BRouteUpdateCoordinator when failing."""
    await _setup(hass, mock_config_entry)
    assert _state(hass, "instantaneous_current_r_phase") == "1"

    mock_async_momonga.return_value.request_to_get.side_effect = MomongaError
    await _poll(hass, freezer)

    assert _state(hass, "instantaneous_current_r_phase") == STATE_UNAVAILABLE


@pytest.mark.usefixtures("mock_async_momonga")
async def test_route_b_smart_meter_sensor_no_data(
    hass: HomeAssistant,
    optional_readings: dict[EchonetPropertyCode, Any],
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test sensors are unknown when the meter reports no data."""
    await _setup(hass, mock_config_entry)

    optional_readings[EchonetPropertyCode.instantaneous_current] = {
        "r phase current": None,
        "t phase current": 2,
    }
    optional_readings[EchonetPropertyCode.instantaneous_power] = None
    optional_readings[EchonetPropertyCode.measured_cumulative_energy] = None
    optional_readings[EchonetPropertyCode.measured_cumulative_energy_reversed] = None
    await _poll(hass, freezer)

    for key in (
        "instantaneous_current_r_phase",
        "instantaneous_power",
        "total_consumption",
        "total_return",
    ):
        assert _state(hass, key) == STATE_UNKNOWN
    assert _state(hass, "instantaneous_current_t_phase") == "2"


async def test_route_b_smart_meter_sensor_reopen_closed_session(
    hass: HomeAssistant,
    mock_async_momonga: MagicMock,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a session left closed is reopened on the next update."""
    await _setup(hass, mock_config_entry)

    client = mock_async_momonga.return_value
    client.is_open = False
    client.reopen.side_effect = MomongaSkScanFailure
    client.request_to_get.reset_mock()
    await _poll(hass, freezer)

    assert _state(hass, "instantaneous_power") == STATE_UNAVAILABLE
    client.request_to_get.assert_not_called()

    def reopen() -> None:
        client.is_open = True

    client.reopen.side_effect = reopen
    await _poll(hass, freezer)

    assert _state(hass, "instantaneous_power") == "3"
    assert client.reopen.call_count == 2


@pytest.mark.parametrize(
    ("raw", "energy_unit", "expected"),
    [
        pytest.param(154818, 0.1, "15481.8", id="0.1 kWh"),
        pytest.param(1234567, 0.01, "12345.67", id="0.01 kWh"),
        pytest.param(1001, 0.001, "1.001", id="0.001 kWh"),
        pytest.param(12345679, 0.0001, "1234.5679", id="0.0001 kWh"),
        pytest.param(4, 1, "4", id="1 kWh"),
        pytest.param(4, 10, "40", id="10 kWh"),
    ],
)
async def test_energy_has_the_precision_of_the_meter(
    hass: HomeAssistant,
    mock_async_momonga: MagicMock,
    optional_readings: dict[EchonetPropertyCode, Any],
    mock_config_entry: MockConfigEntry,
    raw: int,
    energy_unit: float,
    expected: str,
) -> None:
    """Test energy carries no noise from scaling the count of the meter."""
    mock_async_momonga.return_value.energy_unit = energy_unit
    value = raw * energy_unit
    fixed_time = {
        "timestamp": datetime(2026, 12, 28, 12, 0),
        "cumulative energy": value,
    }
    optional_readings[EchonetPropertyCode.measured_cumulative_energy] = value
    optional_readings[EchonetPropertyCode.measured_cumulative_energy_reversed] = value
    optional_readings[FIXED_TIME] = fixed_time
    optional_readings[FIXED_TIME_REVERSED] = fixed_time
    await _setup(hass, mock_config_entry)

    for key in (
        "total_consumption",
        "total_return",
        "fixed_time_consumption",
        "fixed_time_return",
    ):
        assert _state(hass, key) == expected
    # The state machine formats floats, which hides the noise in the data
    data = mock_config_entry.runtime_data.data
    assert data.total_consumption == float(expected)
    assert data.total_return == float(expected)
    assert data.fixed_time_consumption == float(expected)
    assert data.fixed_time_return == float(expected)


@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default", "mock_async_momonga", "at_the_meter"
)
async def test_notification_updates_the_half_hour_reading(
    hass: HomeAssistant,
    notifications: MeterNotifications,
    optional_readings: dict[EchonetPropertyCode, Any],
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a half-hour reading the meter announces shows up without a poll."""
    await _setup(hass, mock_config_entry)
    # The meter sends local time without an offset
    assert _state(hass, "fixed_time_energy_timestamp") == "2026-12-28T03:00:00+00:00"

    timestamp = datetime(2026, 12, 28, 12, 30)
    notifications.send(
        {
            FIXED_TIME: {"timestamp": timestamp, "cumulative energy": 16},
            FIXED_TIME_REVERSED: {"timestamp": timestamp, "cumulative energy": 17},
        }
    )
    await hass.async_block_till_done()

    assert _state(hass, "fixed_time_consumption") == "16"
    assert _state(hass, "fixed_time_return") == "17"
    assert _state(hass, "fixed_time_energy_timestamp") == "2026-12-28T03:30:00+00:00"
    assert _state(hass, "instantaneous_power") == "3"


@pytest.mark.usefixtures("mock_async_momonga", "at_the_meter")
async def test_unusable_notification_is_ignored(
    hass: HomeAssistant,
    notifications: MeterNotifications,
    optional_readings: dict[EchonetPropertyCode, Any],
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a value momonga could not read does not stop later notifications."""
    await _setup(hass, mock_config_entry)

    notifications.send({FIXED_TIME: b"\x07\xea\x0d"})
    notifications.send({FIXED_TIME: None})
    notifications.send({EchonetPropertyCode.operation_status: True})
    await hass.async_block_till_done()
    assert _state(hass, "fixed_time_consumption") == "6"

    notifications.send(
        {
            FIXED_TIME: {
                "timestamp": datetime(2026, 12, 28, 12, 30),
                "cumulative energy": 16,
            }
        }
    )
    await hass.async_block_till_done()
    assert _state(hass, "fixed_time_consumption") == "16"


@pytest.mark.usefixtures("mock_async_momonga", "at_the_meter")
async def test_missed_half_hour_reading_is_polled(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    notifications: MeterNotifications,
    optional_readings: dict[EchonetPropertyCode, Any],
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test readings that were not announced are polled five minutes later."""
    await _setup(hass, mock_config_entry)
    timestamp = datetime(2026, 12, 28, 12, 30)
    optional_readings[FIXED_TIME] = {"timestamp": timestamp, "cumulative energy": 16}
    optional_readings[FIXED_TIME_REVERSED] = {
        "timestamp": timestamp,
        "cumulative energy": 17,
    }

    # The current half hour has been read already
    await _poll_at(hass, freezer, "12:20:00")
    assert _state(hass, "fixed_time_consumption") == "6"

    # The meter may still announce the new one, and announces half of it
    await _poll_at(hass, freezer, "12:34:59")
    assert _state(hass, "fixed_time_consumption") == "6"
    assert _state(hass, "fixed_time_return") == "7"
    notifications.send({FIXED_TIME: {"timestamp": timestamp, "cumulative energy": 16}})
    await hass.async_block_till_done()
    assert _state(hass, "fixed_time_consumption") == "16"
    assert _state(hass, "fixed_time_return") == "7"

    await _poll_at(hass, freezer, "12:36:00")
    assert _state(hass, "fixed_time_consumption") == "16"
    assert _state(hass, "fixed_time_return") == "17"


@pytest.mark.usefixtures("at_the_meter")
@pytest.mark.parametrize(
    "answered",
    [
        pytest.param(_fixed_time("12:00", 6), id="previous half hour"),
        pytest.param(_fixed_time("12:30", 15), id="same half hour"),
    ],
)
async def test_notification_during_a_poll_is_kept(
    hass: HomeAssistant,
    mock_async_momonga: MagicMock,
    freezer: FrozenDateTimeFactory,
    notifications: MeterNotifications,
    optional_readings: dict[EchonetPropertyCode, Any],
    mock_config_entry: MockConfigEntry,
    answered: dict[str, Any],
) -> None:
    """Test a poll does not undo the notifications that overtook its answer."""
    await _setup(hass, mock_config_entry)
    client = mock_async_momonga.return_value
    request_to_get = client.request_to_get.side_effect
    answer = asyncio.Event()
    requested: set[EchonetPropertyCode] = set()

    async def answer_late(
        properties: set[EchonetPropertyCode],
    ) -> dict[EchonetPropertyCode, Any]:
        requested.update(properties)
        response = await request_to_get(properties)
        await answer.wait()
        return response

    client.request_to_get.side_effect = answer_late
    optional_readings[EchonetPropertyCode.instantaneous_power] = 13
    optional_readings[FIXED_TIME] = answered
    optional_readings[FIXED_TIME_REVERSED] = _fixed_time("12:30", 17)
    freezer.move_to("2026-12-28 12:36:00+09:00")
    poll = hass.async_create_background_task(
        mock_config_entry.runtime_data.async_refresh(), "poll"
    )
    notifications.send({FIXED_TIME: _fixed_time("12:30", 16), FAULT_STATUS: True})
    await hass.async_block_till_done()
    assert _state(hass, "fixed_time_consumption") == "16"
    assert _state(hass, "fault_status", "binary_sensor") == STATE_ON

    answer.set()
    await poll
    assert {FIXED_TIME, FIXED_TIME_REVERSED, FAULT_STATUS} <= requested
    assert _state(hass, "fixed_time_consumption") == "16"
    assert _state(hass, "fault_status", "binary_sensor") == STATE_ON
    # What was not announced comes from the poll
    assert _state(hass, "instantaneous_power") == "13"
    assert _state(hass, "fixed_time_return") == "17"

    # The next poll is the latest word again
    client.request_to_get.side_effect = request_to_get
    await _poll(hass, freezer)
    assert _state(hass, "fault_status", "binary_sensor") == STATE_OFF


@pytest.mark.usefixtures("at_the_meter")
async def test_notification_between_the_requests_of_a_poll_is_kept(
    hass: HomeAssistant,
    mock_async_momonga: MagicMock,
    freezer: FrozenDateTimeFactory,
    notifications: MeterNotifications,
    optional_readings: dict[EchonetPropertyCode, Any],
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the first answer of a poll does not undo what came after it."""
    await _setup(hass, mock_config_entry)
    client = mock_async_momonga.return_value
    client.internal_xmit_interval = 5
    client.request_to_get.reset_mock()
    optional_readings[EchonetPropertyCode.instantaneous_power] = 13
    optional_readings[FIXED_TIME] = _fixed_time("12:30", 15)
    optional_readings[FIXED_TIME_REVERSED] = _fixed_time("12:30", 17)
    freezer.move_to("2026-12-28 12:36:00+09:00")
    poll = hass.async_create_background_task(
        mock_config_entry.runtime_data.async_refresh(), "poll"
    )
    await hass.async_block_till_done()
    assert client.request_to_get.await_count == 1

    notifications.send({FIXED_TIME: _fixed_time("12:30", 16), FAULT_STATUS: True})
    await hass.async_block_till_done()
    assert client.request_to_get.await_count == 1

    freezer.tick(6)
    await poll
    assert client.request_to_get.await_count == 2
    assert _state(hass, "fixed_time_consumption") == "16"
    assert _state(hass, "fault_status", "binary_sensor") == STATE_ON
    # What was not announced comes from either request
    assert _state(hass, "instantaneous_power") == "13"
    assert _state(hass, "fixed_time_return") == "17"


@pytest.mark.usefixtures("at_the_meter")
async def test_repeated_notification_does_not_hold_back_a_newer_half_hour(
    hass: HomeAssistant,
    mock_async_momonga: MagicMock,
    freezer: FrozenDateTimeFactory,
    notifications: MeterNotifications,
    optional_readings: dict[EchonetPropertyCode, Any],
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a poll brings a newer half hour than the one announced meanwhile."""
    await _setup(hass, mock_config_entry)
    assert _state(hass, "fixed_time_consumption") == "6"
    client = mock_async_momonga.return_value
    request_to_get = client.request_to_get.side_effect

    async def answer_after_notification(
        properties: set[EchonetPropertyCode],
    ) -> dict[EchonetPropertyCode, Any]:
        notifications.send({FIXED_TIME: _fixed_time("12:00", 6), FAULT_STATUS: True})
        await hass.async_block_till_done()
        assert _state(hass, "fault_status", "binary_sensor") == STATE_ON
        return await request_to_get(properties)

    client.request_to_get.side_effect = answer_after_notification
    optional_readings[FIXED_TIME] = _fixed_time("12:30", 16)
    freezer.move_to("2026-12-28 12:36:00+09:00")
    await mock_config_entry.runtime_data.async_refresh()
    assert _state(hass, "fixed_time_consumption") == "16"
    # Nothing tells whether the answer is newer than the announced status
    assert _state(hass, "fault_status", "binary_sensor") == STATE_ON


@pytest.mark.usefixtures("mock_async_momonga", "at_the_meter")
async def test_older_half_hour_reading_is_ignored(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    notifications: MeterNotifications,
    optional_readings: dict[EchonetPropertyCode, Any],
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a half-hour reading never goes back in time."""
    await _setup(hass, mock_config_entry)

    notifications.send({FIXED_TIME: _fixed_time("11:30", 5)})
    await hass.async_block_till_done()
    assert _state(hass, "fixed_time_consumption") == "6"

    optional_readings[FIXED_TIME] = _fixed_time("11:30", 5)
    await _poll_at(hass, freezer, "12:36:00")
    assert _state(hass, "fixed_time_consumption") == "6"


@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default", "mock_async_momonga", "at_the_meter"
)
async def test_half_hour_without_energy_is_polled_again(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    notifications: MeterNotifications,
    optional_readings: dict[EchonetPropertyCode, Any],
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a half hour the meter has no energy for yet is not taken as read."""
    optional_readings[FIXED_TIME] = _fixed_time("12:00", None)
    await _setup(hass, mock_config_entry)
    assert _state(hass, "fixed_time_consumption") == STATE_UNKNOWN

    optional_readings[FIXED_TIME] = _fixed_time("12:00", 6)
    await _poll_at(hass, freezer, "12:12:00")
    assert _state(hass, "fixed_time_consumption") == "6"

    # The meter announces the next half hour, but not its energy
    notifications.send({FIXED_TIME: _fixed_time("12:30", None)})
    await hass.async_block_till_done()
    optional_readings[FIXED_TIME] = _fixed_time("12:30", None)
    await _poll_at(hass, freezer, "12:36:00")
    assert _state(hass, "fixed_time_consumption") == "6"
    assert _state(hass, "fixed_time_energy_timestamp") == "2026-12-28T03:00:00+00:00"

    optional_readings[FIXED_TIME] = _fixed_time("12:30", 16)
    await _poll_at(hass, freezer, "12:38:00")
    assert _state(hass, "fixed_time_consumption") == "16"
    assert _state(hass, "fixed_time_energy_timestamp") == "2026-12-28T03:30:00+00:00"


@pytest.mark.usefixtures(
    "entity_registry_enabled_by_default", "mock_async_momonga", "at_the_meter"
)
async def test_half_hour_timestamp_is_the_latest_of_both_directions(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    notifications: MeterNotifications,
    optional_readings: dict[EchonetPropertyCode, Any],
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a late answer for one direction does not take the timestamp back."""
    await _setup(hass, mock_config_entry)
    notifications.send({FIXED_TIME: _fixed_time("12:30", 16)})
    await hass.async_block_till_done()
    assert _state(hass, "fixed_time_energy_timestamp") == "2026-12-28T03:30:00+00:00"

    optional_readings[FIXED_TIME_REVERSED] = _fixed_time("12:00", 8)
    await _poll_at(hass, freezer, "12:36:00")
    assert _state(hass, "fixed_time_return") == "8"
    assert _state(hass, "fixed_time_energy_timestamp") == "2026-12-28T03:30:00+00:00"


@pytest.mark.usefixtures("entity_registry_enabled_by_default", "at_the_meter")
async def test_notification_after_a_failed_poll(
    hass: HomeAssistant,
    mock_async_momonga: MagicMock,
    freezer: FrozenDateTimeFactory,
    notifications: MeterNotifications,
    optional_readings: dict[EchonetPropertyCode, Any],
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a notification only brings back the entities it has a value for."""
    client = mock_async_momonga.return_value
    client.lqi = 200
    client.rssi = -49.27
    await _setup(hass, mock_config_entry)
    everything = set(hass.states.async_entity_ids())

    def available() -> set[str]:
        return {
            entity_id.partition("f789_")[2]
            for entity_id in everything
            if (state := hass.states.get(entity_id))
            and state.state != STATE_UNAVAILABLE
        }

    request_to_get = client.request_to_get.side_effect
    client.request_to_get.side_effect = MomongaError
    await _poll(hass, freezer)
    assert available() == set()

    # Neither carries a reading that could replace the one on record
    notifications.send({FIXED_TIME: _fixed_time("12:30", None)})
    notifications.send({FIXED_TIME: _fixed_time("11:30", 5)})
    await hass.async_block_till_done()
    assert available() == set()

    notifications.send({FAULT_STATUS: True})
    await hass.async_block_till_done()
    assert available() == {"fault_status"}
    assert _state(hass, "fault_status", "binary_sensor") == STATE_ON

    notifications.send({FIXED_TIME: _fixed_time("12:30", 16)})
    await hass.async_block_till_done()
    announced = {
        "fault_status",
        "fixed_time_consumption",
        "fixed_time_energy_timestamp",
    }
    assert available() == announced
    assert _state(hass, "fixed_time_consumption") == "16"

    # The meter can still announce a change, so another failure changes nothing
    await _poll(hass, freezer)
    assert available() == announced

    # The announcements from before the last successful poll are out of date
    client.request_to_get.side_effect = request_to_get
    await _poll(hass, freezer)
    assert len(available()) == len(everything)
    client.request_to_get.side_effect = MomongaError
    await _poll(hass, freezer)
    assert available() == set()

    # Without a session the meter can not announce a change either
    notifications.send({FAULT_STATUS: True})
    await hass.async_block_till_done()
    assert available() == {"fault_status"}
    notifications.send(MomongaNeedToReopen())
    await hass.async_block_till_done()
    assert available() == set()


@pytest.mark.usefixtures("at_the_meter", "optional_readings")
async def test_notifications_do_not_postpone_the_polls(
    hass: HomeAssistant,
    mock_async_momonga: MagicMock,
    freezer: FrozenDateTimeFactory,
    notifications: MeterNotifications,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the meter is polled every minute while it announces more often."""
    await _setup(hass, mock_config_entry)
    client = mock_async_momonga.return_value
    client.request_to_get.reset_mock()

    polls: list[int] = []
    for elapsed in range(20, 201, 20):
        freezer.tick(20)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        if client.request_to_get.call_count > len(polls):
            polls.append(elapsed)
        if elapsed % 40 == 0:
            notifications.send({FAULT_STATUS: elapsed % 80 == 0})
            await hass.async_block_till_done()
            assert _state(hass, "fault_status", "binary_sensor") == (
                STATE_ON if elapsed % 80 == 0 else STATE_OFF
            )

    assert polls == [60, 120, 180]


@pytest.mark.usefixtures("mock_async_momonga", "at_the_meter")
@pytest.mark.parametrize("error", [MomongaNeedToReopen, MomongaRuntimeError])
async def test_notifications_resume_after_a_lost_session(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    notifications: MeterNotifications,
    optional_readings: dict[EchonetPropertyCode, Any],
    mock_config_entry: MockConfigEntry,
    error: type[MomongaError],
) -> None:
    """Test the meter is listened to again once a poll gets through."""
    await _setup(hass, mock_config_entry)
    notifications.send(error())
    await hass.async_block_till_done()
    assert notifications.listeners == 0

    await _poll(hass, freezer)
    notifications.send(
        {
            FIXED_TIME: {
                "timestamp": datetime(2026, 12, 28, 12, 30),
                "cumulative energy": 16,
            }
        }
    )
    await hass.async_block_till_done()
    assert _state(hass, "fixed_time_consumption") == "16"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_radio_quality_follows_the_latest_frame(
    hass: HomeAssistant,
    mock_async_momonga: MagicMock,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the radio sensors track the module, which forgets them on reopen."""
    client = mock_async_momonga.return_value
    client.lqi = 200
    client.rssi = -49.27
    await _setup(hass, mock_config_entry)
    assert _state(hass, "link_quality") == "200"
    assert _state(hass, "signal_strength") == "-49.27"

    client.lqi = None
    client.rssi = None
    await _poll(hass, freezer)
    assert _state(hass, "link_quality") == STATE_UNKNOWN
    assert _state(hass, "signal_strength") == STATE_UNKNOWN
