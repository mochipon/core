"""Tests for the session with the meter, on momonga with a simulated module."""

import asyncio
from collections.abc import Callable, Coroutine, Generator
from datetime import timedelta
import threading
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

from momonga import AsyncMomonga, MomongaIOError, MomongaSkScanFailure
from momonga.momonga_device import BP35A1Strategy
from momonga.momonga_sk_wrapper import PUBLISHER_STOPPED
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components.route_b_smart_meter.const import DOMAIN, REOPEN_DELAYS
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .conftest import MAX_GET_PROPERTIES

METER_ADDRESS = "FE80:0000:0000:0000:0000:0000:0000:0001"
POWER_ENTITY_ID = (
    "sensor.route_b_smart_meter_01234567890123456789012345f789_instantaneous_power"
)
# Seconds a thread may take before a test gives up on it
TIMEOUT = 5


class Barrier:
    """Hold the thread that arrives here until the test lets it go."""

    def __init__(self) -> None:
        """Initialize."""
        self._arrived = threading.Event()
        self._released = threading.Event()

    def wait(self) -> None:
        """Wait in the thread of momonga."""
        self._arrived.set()
        assert self._released.wait(TIMEOUT)

    async def async_arrival(self, hass: HomeAssistant) -> None:
        """Wait until the thread has arrived."""
        assert await hass.async_add_executor_job(self._arrived.wait, TIMEOUT)

    def release(self) -> None:
        """Let the thread go."""
        self._released.set()


def _session_threads(*names: str) -> list[threading.Thread]:
    """Return the running threads that have one of the names."""
    return [
        thread
        for thread in threading.enumerate()
        if any(name in thread.name for name in names)
    ]


class SimulatedMeter:
    """A meter behind a Wi-SUN module that serves one client at a time."""

    def __init__(self) -> None:
        """Initialize."""
        self.client: Mock | None = None
        self.in_range = True
        self.answers_polls = True
        self.scan_barrier: Barrier | None = None
        self.retry_barrier: Barrier | None = None
        self._properties = {
            0x9F: bytes([5, 0x9F, 0xE0, 0xE1, 0xE7, 0xE8]),
            0xE0: (4).to_bytes(4, "big"),
            0xE1: b"\x00",
            0xE7: (3).to_bytes(4, "big"),
            0xE8: b"\x00\x0a\x00\x14",
        }

    def support(self, properties: dict[int, bytes]) -> None:
        """Make the meter support more properties."""
        self._properties.update(properties)
        self._properties[0x9F] = bytes([len(self._properties), *self._properties])

    def connect(self, dev: str, baudrate: int) -> Mock:
        """Stand in for the class momonga drives the module with."""
        client = Mock(subscribers={}, device_strategy=BP35A1Strategy())
        client.open.side_effect = lambda: self._open(client)
        client.close.side_effect = lambda: self._close(client)
        client.skscan.side_effect = self._scan
        client.skll64.return_value = SimpleNamespace(ip6_addr=METER_ADDRESS)
        client.sksendto.side_effect = self._answer
        return client

    def lose_session(self) -> None:
        """Stop the module, which momonga notices on the next request."""
        assert self.client is not None
        self.client.subscribers["pkt_sbsc_q"].put(PUBLISHER_STOPPED)
        # A request sent before the receiver ends would wait for its answer
        for thread in _session_threads("_receiver"):
            thread.join(TIMEOUT)

    def sleep(self, seconds: float) -> None:
        """Stand in for the pauses momonga makes, none of which take time."""
        if seconds == REOPEN_DELAYS[0] and self.retry_barrier:
            self.retry_barrier.wait()

    def _open(self, client: Mock) -> None:
        if self.client is not None:
            raise MomongaIOError("The device is in use")
        self.client = client

    def _close(self, client: Mock) -> None:
        if self.client is client:
            self.client = None

    def _scan(self, retry: int) -> SimpleNamespace:
        if self.scan_barrier:
            self.scan_barrier.wait()
        if not self.in_range:
            raise MomongaSkScanFailure
        return SimpleNamespace(mac_addr=bytes(8), channel=33, pan_id=b"\x88\x88")

    def _answer(self, address: str, data: bytes, deadline: float) -> None:
        """Answer an ECHONET Lite request."""
        epcs = data[12::2]
        possible = (
            len(epcs) <= MAX_GET_PROPERTIES
            and self._properties.keys() >= set(epcs)
            and (self.answers_polls or 0xE7 not in epcs)
        )
        # The refusal of a request that is too long is cut to the limit
        epcs = epcs[:MAX_GET_PROPERTIES]
        body = b"".join(
            bytes([epc, len(edt)]) + edt
            for epc in epcs
            for edt in (self._properties[epc] if possible else b"",)
        )
        frame = (
            data[:4]
            + b"\x02\x88\x01\x05\xff\x01"
            + bytes([0x72 if possible else 0x52, len(epcs)])
            + body
        )
        assert self.client is not None
        self.client.subscribers["pkt_sbsc_q"].put(
            f"ERXUDP {METER_ADDRESS} {METER_ADDRESS} 0E1A 0E1A 0011223344556677 0"
            f" {len(frame):04X} {frame.hex()}"
        )


@pytest.fixture
def meter() -> Generator[SimulatedMeter]:
    """Run momonga on a simulated module."""
    meter = SimulatedMeter()

    def client(**kwargs: Any) -> AsyncMomonga:
        api = AsyncMomonga(**kwargs)
        api.internal_xmit_interval = 0
        return api

    with (
        patch(
            "momonga.momonga_session_manager.MomongaSkWrapper",
            side_effect=meter.connect,
        ),
        patch("momonga.momonga.time", wraps=time) as momonga_time,
        patch(
            "homeassistant.components.route_b_smart_meter.coordinator.AsyncMomonga",
            side_effect=client,
        ),
    ):
        momonga_time.sleep.side_effect = meter.sleep
        yield meter


async def _assert_released(hass: HomeAssistant, meter: SimulatedMeter) -> None:
    """Check nothing is left of the session, once its threads have ended."""
    for thread in _session_threads("momonga", "_receiver"):
        await hass.async_add_executor_job(thread.join, TIMEOUT)
        assert not thread.is_alive(), thread.name
    assert meter.client is None


async def _finish_behind_barrier[T](
    hass: HomeAssistant, barrier: Barrier, work: Coroutine[Any, Any, T]
) -> T:
    """Start work while a thread is held at the barrier, then let both finish."""
    task = hass.async_create_background_task(work, "work")
    # Work that does not wait for the thread is done by then
    await asyncio.wait([task], timeout=0.1)
    barrier.release()
    return await task


async def _cancel_behind_barrier(task: asyncio.Task[Any]) -> None:
    """Cancel work that waits for a thread held at a barrier."""
    done, _ = await asyncio.wait([task], timeout=0.1)
    assert not done
    task.cancel()
    done, _ = await asyncio.wait([task], timeout=TIMEOUT)
    assert done


async def test_failed_setup_releases_the_device(
    hass: HomeAssistant, meter: SimulatedMeter, mock_config_entry: MockConfigEntry
) -> None:
    """Test the retry can open a device that serves one client at a time."""
    meter.answers_polls = False
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    await _assert_released(hass, meter)

    meter.answers_polls = True
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=1))
    async with asyncio.timeout(TIMEOUT):
        # The retry runs in the background
        while not hass.config_entries.async_loaded_entries(DOMAIN):
            await asyncio.sleep(0.01)
    state = hass.states.get(POWER_ENTITY_ID)
    assert state is not None
    assert state.state == "3"

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await _assert_released(hass, meter)


async def test_setup_of_a_meter_with_more_properties_than_a_request_may_have(
    hass: HomeAssistant, meter: SimulatedMeter, mock_config_entry: MockConfigEntry
) -> None:
    """Test the first poll reads seven properties from a meter that allows six."""
    half_hour = b"\x07\xea\x0c\x1c\x0c\x00\x00"
    meter.support(
        {
            0x88: b"\x42",
            0xE3: (5).to_bytes(4, "big"),
            0xEA: half_hour + (6).to_bytes(4, "big"),
            0xEB: half_hour + (7).to_bytes(4, "big"),
        }
    )
    await hass.config_entries.async_setup(mock_config_entry.entry_id)

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert {
        state.entity_id.partition("f789_")[2]: state.state
        for state in hass.states.async_all()
    } == {
        "fault_status": "off",
        "fixed_time_consumption": "6",
        "fixed_time_return": "7",
        "instantaneous_current_r_phase": "1.0",
        "instantaneous_current_t_phase": "2.0",
        "instantaneous_power": "3",
        "total_consumption": "4",
        "total_return": "5",
    }

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await _assert_released(hass, meter)


@pytest.mark.parametrize("in_range", [True, False])
async def test_cancelled_setup_releases_the_device(
    hass: HomeAssistant,
    meter: SimulatedMeter,
    mock_config_entry: MockConfigEntry,
    in_range: bool,
) -> None:
    """Test a session still being opened when setup is cancelled is closed."""
    meter.in_range = in_range
    meter.scan_barrier = barrier = Barrier()
    setup = hass.async_create_background_task(
        hass.config_entries.async_setup(mock_config_entry.entry_id), "setup"
    )
    await barrier.async_arrival(hass)
    setup.cancel()

    await _finish_behind_barrier(hass, barrier, asyncio.wait([setup]))

    assert mock_config_entry.state is not ConfigEntryState.LOADED
    await _assert_released(hass, meter)


async def test_setup_cancelled_twice_releases_the_device(
    hass: HomeAssistant, meter: SimulatedMeter, mock_config_entry: MockConfigEntry
) -> None:
    """Test the session is closed even if the cleanup is cancelled as well."""
    meter.scan_barrier = barrier = Barrier()
    setup = hass.async_create_background_task(
        hass.config_entries.async_setup(mock_config_entry.entry_id), "setup"
    )
    await barrier.async_arrival(hass)
    setup.cancel()
    await _cancel_behind_barrier(setup)

    barrier.release()
    await hass.async_block_till_done(wait_background_tasks=True)

    await _assert_released(hass, meter)


def _hold_automatic_retry(meter: SimulatedMeter) -> Barrier:
    """Hold the pause momonga makes before it rebuilds a session by itself."""
    meter.lose_session()
    meter.retry_barrier = Barrier()
    return meter.retry_barrier


def _hold_explicit_reopen(meter: SimulatedMeter) -> Barrier:
    """Hold the scan of a session the poll found closed and opens again."""
    meter.scan_barrier = Barrier()
    return meter.scan_barrier


@pytest.mark.parametrize(
    ("closed", "hold"),
    [
        pytest.param(False, _hold_automatic_retry, id="automatic retry"),
        pytest.param(True, _hold_explicit_reopen, id="explicit reopen"),
    ],
)
async def test_unload_during_recovery_releases_the_device(
    hass: HomeAssistant,
    meter: SimulatedMeter,
    mock_config_entry: MockConfigEntry,
    closed: bool,
    hold: Callable[[SimulatedMeter], Barrier],
) -> None:
    """Test a session that is rebuilt during the unload does not outlive it."""
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    coordinator = mock_config_entry.runtime_data
    api = coordinator.api
    if closed:
        meter.in_range = False
        meter.lose_session()
        await coordinator.async_refresh()
        meter.in_range = True
    assert api.is_open is not closed

    barrier = hold(meter)
    poll = hass.async_create_background_task(coordinator.async_refresh(), "poll")
    await barrier.async_arrival(hass)
    assert await _finish_behind_barrier(
        hass, barrier, hass.config_entries.async_unload(mock_config_entry.entry_id)
    )
    await poll

    await _assert_released(hass, meter)
    assert api.is_open is False


async def test_cancelled_unload_during_recovery_releases_the_device(
    hass: HomeAssistant, meter: SimulatedMeter, mock_config_entry: MockConfigEntry
) -> None:
    """Test the session is closed even if the unload is cancelled."""
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    coordinator = mock_config_entry.runtime_data

    barrier = _hold_automatic_retry(meter)
    poll = hass.async_create_background_task(coordinator.async_refresh(), "poll")
    await barrier.async_arrival(hass)
    unload = hass.async_create_background_task(
        hass.config_entries.async_unload(mock_config_entry.entry_id), "unload"
    )
    await _cancel_behind_barrier(unload)

    barrier.release()
    await poll
    await hass.async_block_till_done(wait_background_tasks=True)

    await _assert_released(hass, meter)
    assert coordinator.api.is_open is False
