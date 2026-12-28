"""Common fixtures for the Smart Meter B-route tests."""

import asyncio
from collections.abc import AsyncGenerator, Generator
from datetime import datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from momonga import EchonetPropertyCode, EchonetServiceCode, MomongaResponseNotPossible
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.route_b_smart_meter.const import DOMAIN
from homeassistant.const import CONF_DEVICE, CONF_ID, CONF_PASSWORD
from homeassistant.core import HomeAssistant

# A meter of ECHONET Lite AIF 1.01 or earlier refuses a request for more
MAX_GET_PROPERTIES = 6


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.route_b_smart_meter.async_setup_entry",
        return_value=None,
    ) as mock:
        yield mock


@pytest.fixture
def mock_momonga() -> Generator[Mock]:
    """Mock the synchronous client the config flow connects with."""
    with patch(
        "homeassistant.components.route_b_smart_meter.config_flow.Momonga",
    ) as mock_momonga:
        client = mock_momonga.return_value
        client.__enter__.return_value = client
        client.__exit__.return_value = None
        yield mock_momonga


@pytest.fixture
def readings() -> dict[EchonetPropertyCode, Any]:
    """Return what the meter answers, for the properties it supports."""
    return {
        EchonetPropertyCode.serial_number: "TEST_SERIAL",
        EchonetPropertyCode.manufacturer_code: b"\x00\x00\x16",
        EchonetPropertyCode.standard_version_information: "F.0",
        EchonetPropertyCode.instantaneous_current: {
            "r phase current": 1,
            "t phase current": 2,
        },
        EchonetPropertyCode.instantaneous_power: 3,
        EchonetPropertyCode.measured_cumulative_energy: 4,
    }


@pytest.fixture
def optional_readings(
    readings: dict[EchonetPropertyCode, Any],
) -> dict[EchonetPropertyCode, Any]:
    """Make the meter support the optional properties too."""
    timestamp = datetime(2026, 12, 28, 12, 0)
    readings.update(
        {
            EchonetPropertyCode.measured_cumulative_energy_reversed: 5,
            EchonetPropertyCode.fault_status: False,
            EchonetPropertyCode.cumulative_energy_measured_at_fixed_time: {
                "timestamp": timestamp,
                "cumulative energy": 6,
            },
            EchonetPropertyCode.cumulative_energy_measured_at_fixed_time_reversed: {
                "timestamp": timestamp,
                "cumulative energy": 7,
            },
        }
    )
    return readings


class MeterNotifications:
    """The notifications a meter sends of its own accord."""

    def __init__(self) -> None:
        """Initialize."""
        self._queue: asyncio.Queue[dict[EchonetPropertyCode, Any] | Exception] = (
            asyncio.Queue()
        )
        self.listeners = 0

    def send(self, item: dict[EchonetPropertyCode, Any] | Exception) -> None:
        """Announce properties, or fail the listener with an exception."""
        self._queue.put_nowait(item)

    async def stream(self, timeout: float = 60) -> AsyncGenerator[dict[str, Any]]:
        """Yield the notifications like AsyncMomonga.notifications."""
        self.listeners += 1
        try:
            while True:
                item = await self._queue.get()
                if isinstance(item, Exception):
                    raise item
                yield {"esv": EchonetServiceCode.inf, "properties": item}
        finally:
            self.listeners -= 1


@pytest.fixture
def notifications() -> MeterNotifications:
    """Return the notifications of the meter."""
    return MeterNotifications()


@pytest.fixture
def mock_async_momonga(
    readings: dict[EchonetPropertyCode, Any], notifications: MeterNotifications
) -> Generator[MagicMock]:
    """Mock the asynchronous client the coordinator polls with."""

    async def request_to_get(
        properties: set[EchonetPropertyCode],
    ) -> dict[EchonetPropertyCode, Any]:
        assert properties, "The meter does not answer an empty request"
        if len(properties) > MAX_GET_PROPERTIES or not properties <= readings.keys():
            raise MomongaResponseNotPossible
        return {epc: readings[epc] for epc in properties}

    with patch(
        "homeassistant.components.route_b_smart_meter.coordinator.AsyncMomonga",
        autospec=True,
    ) as mock_async_momonga:
        client = mock_async_momonga.return_value
        client.is_open = True
        client.internal_xmit_interval = 0
        client.energy_unit = 1
        client.lqi = None
        client.rssi = None
        client.get_properties_to_get_values.side_effect = lambda: set(readings)
        client.request_to_get.side_effect = request_to_get
        client.notifications.side_effect = notifications.stream
        yield mock_async_momonga


@pytest.fixture
def user_input() -> dict[str, str]:
    """Return test user input data."""
    return {
        CONF_DEVICE: "/dev/ttyUSB42",
        CONF_ID: "01234567890123456789012345F789",
        CONF_PASSWORD: "B_ROUTE_PASSWORD",
    }


@pytest.fixture
def mock_config_entry(
    hass: HomeAssistant, user_input: dict[str, str]
) -> MockConfigEntry:
    """Create a mock config entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=user_input,
        entry_id="01234567890123456789012345F789",
        unique_id="123456",
    )
    entry.add_to_hass(hass)
    return entry
