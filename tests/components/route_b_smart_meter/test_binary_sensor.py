"""Tests for the Smart Meter B-Route binary sensor."""

from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from momonga import EchonetPropertyCode
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    snapshot_platform,
)
from syrupy.assertion import SnapshotAssertion

from homeassistant.components.route_b_smart_meter.const import DEFAULT_SCAN_INTERVAL
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNKNOWN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_registry import EntityRegistry

from .conftest import MeterNotifications

ENTITY_ID = (
    "binary_sensor.route_b_smart_meter_01234567890123456789012345f789_fault_status"
)


def _state(hass: HomeAssistant) -> str:
    """Return the state of the fault sensor."""
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    return state.state


@pytest.mark.usefixtures("mock_async_momonga", "optional_readings")
async def test_binary_sensor(
    hass: HomeAssistant,
    entity_registry: EntityRegistry,
    snapshot: SnapshotAssertion,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the binary sensor of a meter that reports faults."""
    with patch(
        "homeassistant.components.route_b_smart_meter.PLATFORMS",
        [Platform.BINARY_SENSOR],
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
    await snapshot_platform(hass, entity_registry, snapshot, mock_config_entry.entry_id)


@pytest.mark.usefixtures("mock_async_momonga")
@pytest.mark.parametrize(
    ("fault_status", "expected"),
    [
        pytest.param(True, STATE_ON, id="fault"),
        pytest.param(False, STATE_OFF, id="no fault"),
        pytest.param(None, STATE_UNKNOWN, id="no data"),
    ],
)
async def test_fault_status_is_polled(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    optional_readings: dict[EchonetPropertyCode, Any],
    mock_config_entry: MockConfigEntry,
    fault_status: bool | None,
    expected: str,
) -> None:
    """Test the state follows what the meter answers."""
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    optional_readings[EchonetPropertyCode.fault_status] = fault_status
    freezer.tick(DEFAULT_SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert _state(hass) == expected


@pytest.mark.usefixtures("mock_async_momonga", "optional_readings")
async def test_fault_status_is_announced(
    hass: HomeAssistant,
    notifications: MeterNotifications,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a fault the meter announces shows up without a poll."""
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert _state(hass) == STATE_OFF

    notifications.send({EchonetPropertyCode.fault_status: True})
    await hass.async_block_till_done()
    assert _state(hass) == STATE_ON
