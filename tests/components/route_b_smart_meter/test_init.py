"""Tests for the Smart Meter B Route integration init."""

import asyncio
from typing import Any
from unittest.mock import MagicMock

from freezegun.api import FrozenDateTimeFactory
from momonga import EchonetPropertyCode, MomongaIOError, MomongaNeedToReopen
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.route_b_smart_meter.const import (
    CONNECT_RETRIES,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    REOPEN_DELAYS,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_ID
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .conftest import MeterNotifications

BASE_KEYS = {
    "instantaneous_current_r_phase",
    "instantaneous_current_t_phase",
    "instantaneous_power",
    "total_consumption",
}


async def test_async_setup_entry_success(
    hass: HomeAssistant,
    mock_async_momonga: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test successful setup of entry."""
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.LOADED
    kwargs = mock_async_momonga.call_args.kwargs
    assert kwargs["reopen_delays"] == REOPEN_DELAYS
    assert kwargs["scan_retries"] == CONNECT_RETRIES
    assert kwargs["join_retries"] == CONNECT_RETRIES

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


async def test_unload_ends_the_session(
    hass: HomeAssistant,
    mock_async_momonga: MagicMock,
    notifications: MeterNotifications,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the session is closed after its listener and not opened again."""
    client = mock_async_momonga.return_value
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert notifications.listeners == 1

    async def close(*exc_info: object) -> None:
        assert notifications.listeners == 0
        client.is_open = False
        # A poll comes due while the session is being torn down
        freezer.tick(DEFAULT_SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await asyncio.sleep(0)

    client.__aexit__.side_effect = close
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    client.__aexit__.assert_awaited_once()
    client.reopen.assert_not_called()


async def test_unload_during_a_reopen_sends_no_request(
    hass: HomeAssistant,
    mock_async_momonga: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the poll that reopens the session does not go on during an unload."""
    client = mock_async_momonga.return_value
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    reopened = asyncio.Event()
    client.is_open = False
    client.reopen.side_effect = reopened.wait
    client.request_to_get.reset_mock()
    poll = hass.async_create_background_task(
        mock_config_entry.runtime_data.async_refresh(), "poll"
    )
    unload = hass.async_create_background_task(
        hass.config_entries.async_unload(mock_config_entry.entry_id), "unload"
    )
    await hass.async_block_till_done()
    client.reopen.assert_called_once()
    client.__aexit__.assert_not_called()

    reopened.set()
    assert await unload
    await poll
    client.__aexit__.assert_awaited_once()
    client.request_to_get.assert_not_called()


@pytest.mark.usefixtures("optional_readings")
async def test_unload_between_the_requests_of_a_poll(
    hass: HomeAssistant,
    mock_async_momonga: MagicMock,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an unload neither waits for the rest of a poll nor lets it go on."""
    client = mock_async_momonga.return_value
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    client.internal_xmit_interval = 5
    client.request_to_get.reset_mock()
    # The half-hour readings are overdue, which makes the poll take two requests
    freezer.move_to("2026-12-30 12:10:00+00:00")
    poll = hass.async_create_background_task(
        mock_config_entry.runtime_data.async_refresh(), "poll"
    )
    await hass.async_block_till_done()
    client.request_to_get.assert_awaited_once()
    assert not poll.done()

    # The clock stands still, so an unload that waits for the pause would not finish
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    client.__aexit__.assert_awaited_once()
    assert not poll.done()

    freezer.tick(6)
    await poll
    client.request_to_get.assert_awaited_once()


async def test_unload_survives_a_device_that_does_not_close(
    hass: HomeAssistant,
    mock_async_momonga: MagicMock,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test the entry can be set up again after its device was pulled out."""
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_async_momonga.return_value.__aexit__.side_effect = MomongaIOError
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    assert "Failed to close the session" in caplog.text


async def test_setup_retries_when_the_meter_does_not_answer(
    hass: HomeAssistant,
    mock_async_momonga: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setup is retried when the first poll fails."""
    client = mock_async_momonga.return_value
    client.get_properties_to_get_values.side_effect = MomongaNeedToReopen
    client.request_to_get.side_effect = MomongaNeedToReopen
    # A device that was pulled out does not close either
    client.__aexit__.side_effect = MomongaIOError
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.usefixtures("mock_async_momonga")
@pytest.mark.parametrize(
    ("serial_number", "expected"),
    [
        pytest.param("S123\x00\x00 \x00", "S123", id="padded"),
        pytest.param("\x00" * 12, None, id="blank"),
    ],
)
async def test_device_info(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    readings: dict[EchonetPropertyCode, Any],
    mock_config_entry: MockConfigEntry,
    serial_number: str,
    expected: str | None,
) -> None:
    """Test the device carries what the meter says about itself."""
    readings[EchonetPropertyCode.serial_number] = serial_number
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, mock_config_entry.data[CONF_ID]), mock_config_entry.entry_id
    )
    assert device is not None
    assert device.serial_number == expected
    assert device.manufacturer == "000016"
    assert device.sw_version == "F.0"


@pytest.mark.usefixtures("mock_async_momonga")
async def test_device_info_partly_supported(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    readings: dict[EchonetPropertyCode, Any],
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a property the meter lacks does not cost the others."""
    del readings[EchonetPropertyCode.manufacturer_code]
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, mock_config_entry.data[CONF_ID]), mock_config_entry.entry_id
    )
    assert device is not None
    assert device.serial_number == "TEST_SERIAL"
    assert device.manufacturer is None


@pytest.mark.usefixtures("mock_async_momonga")
async def test_device_info_not_supported(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    readings: dict[EchonetPropertyCode, Any],
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a meter that says nothing about itself is still set up."""
    del readings[EchonetPropertyCode.serial_number]
    del readings[EchonetPropertyCode.manufacturer_code]
    del readings[EchonetPropertyCode.standard_version_information]
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, mock_config_entry.data[CONF_ID]), mock_config_entry.entry_id
    )
    assert device is not None
    assert device.serial_number is None
    assert device.manufacturer is None
    assert device.sw_version is None


@pytest.mark.usefixtures("optional_readings")
async def test_device_info_failure_keeps_the_entities(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_async_momonga: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test failing to read the device information does not cost any entity."""
    client = mock_async_momonga.return_value
    request_to_get = client.request_to_get.side_effect

    async def fail_once(properties: set[EchonetPropertyCode]) -> None:
        client.request_to_get.side_effect = request_to_get
        raise MomongaNeedToReopen

    client.request_to_get.side_effect = fail_once
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert _entity_keys(entity_registry, mock_config_entry) == BASE_KEYS | {
        "total_return",
        "fixed_time_consumption",
        "fixed_time_return",
        "fixed_time_energy_timestamp",
        "fault_status",
    }


@pytest.mark.usefixtures("optional_readings")
async def test_discovery_failure_falls_back_to_the_base_sensors(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    mock_async_momonga: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the base sensors work when the supported properties are unknown."""
    client = mock_async_momonga.return_value
    client.get_properties_to_get_values.side_effect = MomongaNeedToReopen
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert _entity_keys(entity_registry, mock_config_entry) == BASE_KEYS


def _entity_keys(
    entity_registry: er.EntityRegistry, entry: MockConfigEntry
) -> set[str]:
    """Return the keys the entities of the entry have in their unique IDs."""
    return {
        entity.unique_id.removeprefix(f"{entry.data[CONF_ID]}_")
        for entity in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
    }
