"""DataUpdateCoordinator for the Smart Meter B-route integration."""

import asyncio
from collections import Counter
from collections.abc import Callable, Coroutine, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from itertools import batched
import logging
import math
from typing import Any, override

from momonga import AsyncMomonga, EchonetPropertyCode, MomongaError, MomongaRuntimeError

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_DEVICE, CONF_ID, CONF_PASSWORD
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import CONNECT_RETRIES, DEFAULT_SCAN_INTERVAL, DOMAIN, REOPEN_DELAYS

_LOGGER = logging.getLogger(__name__)

_DEVICE_INFO_EPCS = frozenset(
    {
        EchonetPropertyCode.serial_number,
        EchonetPropertyCode.manufacturer_code,
        EchonetPropertyCode.standard_version_information,
    }
)
_BASE_EPCS = frozenset(
    {
        EchonetPropertyCode.instantaneous_current,
        EchonetPropertyCode.instantaneous_power,
        EchonetPropertyCode.measured_cumulative_energy,
    }
)
_POLL_EPCS = _BASE_EPCS | {
    EchonetPropertyCode.measured_cumulative_energy_reversed,
    EchonetPropertyCode.fault_status,
}
_FIXED_TIME_EPCS = frozenset(
    {
        EchonetPropertyCode.cumulative_energy_measured_at_fixed_time,
        EchonetPropertyCode.cumulative_energy_measured_at_fixed_time_reversed,
    }
)
_NOTIFIED_EPCS = _FIXED_TIME_EPCS | {EchonetPropertyCode.fault_status}

# ECHONET Lite AIF 1.01 and earlier limit a Get request to this many properties
_MAX_GET_PROPERTIES = 6

# How long the meter has to announce a half-hour reading before it is polled
_FIXED_TIME_GRACE_PERIOD = timedelta(minutes=5)


@dataclass(frozen=True)
class FixedTimeReading:
    """The energy count the meter recorded at a half hour."""

    timestamp: datetime
    energy: float


@dataclass
class BRouteData:
    """Class for data of the B Route."""

    instantaneous_current_r_phase: float | None = None
    instantaneous_current_t_phase: float | None = None
    instantaneous_power: float | None = None
    total_consumption: float | None = None
    total_return: float | None = None
    # The latest reading of each direction, which the meter may send separately
    fixed_time_readings: Mapping[EchonetPropertyCode | int, FixedTimeReading] = field(
        default_factory=dict
    )
    fault_status: bool | None = None
    link_quality: int | None = None
    signal_strength: float | None = None

    @property
    def fixed_time_consumption(self) -> float | None:
        """Return the energy consumed up to the latest half hour."""
        reading = self.fixed_time_readings.get(
            EchonetPropertyCode.cumulative_energy_measured_at_fixed_time
        )
        return reading.energy if reading else None

    @property
    def fixed_time_return(self) -> float | None:
        """Return the energy returned up to the latest half hour."""
        reading = self.fixed_time_readings.get(
            EchonetPropertyCode.cumulative_energy_measured_at_fixed_time_reversed
        )
        return reading.energy if reading else None

    @property
    def fixed_time_timestamp(self) -> datetime | None:
        """Return the time of the latest half-hour reading in either direction."""
        return max(
            (reading.timestamp for reading in self.fixed_time_readings.values()),
            default=None,
        )


type BRouteConfigEntry = ConfigEntry[BRouteUpdateCoordinator]


@dataclass
class BRouteDeviceInfo:
    """Static device information fetched once at setup."""

    serial_number: str | None = None
    manufacturer_code: str | None = None
    echonet_version: str | None = None
    supported_epcs: frozenset[EchonetPropertyCode | int] = frozenset()


def _round_energy[T: float | None](value: T, energy_unit: float) -> T | float:
    """Round off the binary noise left by scaling with a fractional unit."""
    if value is None or isinstance(value, int):
        return value
    return round(value, max(0, -round(math.log10(energy_unit))))


def _normalize_timestamp(ts: datetime) -> datetime:
    """Attach the local time zone, which the meter leaves out."""
    if ts.tzinfo is not None:
        return ts
    return ts.replace(tzinfo=dt_util.get_default_time_zone())


def _clean_serial_number(serial: str | None) -> str | None:
    """Strip the padding that fills the fixed-length serial number."""
    return (serial or "").rstrip("\x00 ") or None


def _needs_fixed_time_poll(now: datetime, latest: FixedTimeReading | None) -> bool:
    """Return whether the reading of the current half hour is overdue."""
    if latest is None:
        return True
    slot = now.replace(minute=now.minute // 30 * 30, second=0, microsecond=0)
    return latest.timestamp < slot and now - slot >= _FIXED_TIME_GRACE_PERIOD


def _supersedes(
    data: BRouteData,
    epc: EchonetPropertyCode | int,
    value: Any,
    *,
    overtaken: bool = False,
) -> bool:
    """Return whether a property from the meter may replace what is on record.

    The answer to a poll is overtaken when the meter announced the property in
    the meantime. Only a later half hour proves such an answer to be newer.
    """
    if epc not in _FIXED_TIME_EPCS:
        return not overtaken
    if value["cumulative energy"] is None:
        # The half hour stays open, so that a later poll can still fill it
        return False
    latest = data.fixed_time_readings.get(epc)
    timestamp = _normalize_timestamp(value["timestamp"])
    if latest is None or timestamp > latest.timestamp:
        return True
    return timestamp == latest.timestamp and not overtaken


def _retrieve_exception(task: asyncio.Task[Any]) -> None:
    """Keep the error of a task nobody waits for any more from being reported."""
    if not task.cancelled():
        task.exception()


def _apply_properties(
    data: BRouteData,
    properties: Mapping[EchonetPropertyCode | int, Any],
    energy_unit: float,
) -> BRouteData:
    """Return a copy of the data with the properties from the meter applied."""
    updated = replace(data)
    for epc, value in properties.items():
        match epc:
            case EchonetPropertyCode.instantaneous_current:
                updated.instantaneous_current_r_phase = value["r phase current"]
                updated.instantaneous_current_t_phase = value["t phase current"]
            case EchonetPropertyCode.instantaneous_power:
                updated.instantaneous_power = value
            case EchonetPropertyCode.measured_cumulative_energy:
                updated.total_consumption = _round_energy(value, energy_unit)
            case EchonetPropertyCode.measured_cumulative_energy_reversed:
                updated.total_return = _round_energy(value, energy_unit)
            case (
                EchonetPropertyCode.cumulative_energy_measured_at_fixed_time
                | EchonetPropertyCode.cumulative_energy_measured_at_fixed_time_reversed
            ):
                updated.fixed_time_readings = {
                    **updated.fixed_time_readings,
                    epc: FixedTimeReading(
                        timestamp=_normalize_timestamp(value["timestamp"]),
                        energy=_round_energy(value["cumulative energy"], energy_unit),
                    ),
                }
            case EchonetPropertyCode.fault_status:
                updated.fault_status = value
    return updated


class BRouteUpdateCoordinator(DataUpdateCoordinator[BRouteData]):
    """The B Route update coordinator."""

    config_entry: BRouteConfigEntry
    device_info_data: BRouteDeviceInfo

    def __init__(
        self,
        hass: HomeAssistant,
        entry: BRouteConfigEntry,
    ) -> None:
        """Initialize."""

        self.device = entry.data[CONF_DEVICE]
        self.bid = entry.data[CONF_ID]
        self._password = entry.data[CONF_PASSWORD]

        self.api = AsyncMomonga(
            dev=self.device,
            rbid=self.bid,
            pwd=self._password,
            reopen_delays=REOPEN_DELAYS,
            scan_retries=CONNECT_RETRIES,
            join_retries=CONNECT_RETRIES,
        )

        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            config_entry=entry,
            update_interval=DEFAULT_SCAN_INTERVAL,
        )

        self.device_info_data = BRouteDeviceInfo()
        # Properties the meter announced after the last successful poll
        self.announced_epcs: set[EchonetPropertyCode | int] = set()
        # Counts the announcements, to tell which ones overtook a poll
        self._notification_seq: Counter[EchonetPropertyCode | int] = Counter()
        self._notification_task: asyncio.Task[None] | None = None
        self._close_task: asyncio.Task[None] | None = None
        self._api_lock = asyncio.Lock()

    async def _async_call[*Ts, R](
        self, method: Callable[[*Ts], Coroutine[Any, Any, R]], *args: *Ts
    ) -> R:
        """Call a method of the session, one at a time.

        momonga works on in its thread when the caller is cancelled, and may be
        rebuilding the session there. The lock is held until it is done.
        """

        async def call() -> R:
            async with self._api_lock:
                if self._shutdown_requested:
                    raise MomongaRuntimeError("The session is being closed")
                return await method(*args)

        task = self.hass.async_create_background_task(call(), f"{DOMAIN} request")
        task.add_done_callback(_retrieve_exception)
        return await asyncio.shield(task)

    async def _async_request_epcs(
        self, epcs: set[EchonetPropertyCode]
    ) -> dict[EchonetPropertyCode | int, Any]:
        """Read properties, in several requests if they exceed the limit of one.

        The lock is free during the pause between them, so that closing the
        session does not wait for it.
        """
        properties: dict[EchonetPropertyCode | int, Any] = {}
        batches = batched(sorted(epcs, key=int), _MAX_GET_PROPERTIES, strict=False)
        for index, batch in enumerate(batches):
            if index:
                await asyncio.sleep(self.api.internal_xmit_interval)
            properties.update(
                await self._async_call(self.api.request_to_get, set(batch))
            )
        return properties

    async def async_close(self) -> None:
        """End the session and the threads that serve it.

        This goes on when the caller is cancelled, since the device would stay
        occupied otherwise.
        """
        if self._close_task is None:
            self._close_task = self.hass.async_create_background_task(
                self._async_close_once(), f"{DOMAIN} close"
            )
            self._close_task.add_done_callback(_retrieve_exception)
        await asyncio.shield(self._close_task)

    async def _async_close_once(self) -> None:
        """Close the session after the calls that are under way."""
        await self.async_shutdown()
        if (task := self._notification_task) is not None:
            self._notification_task = None
            task.cancel()
            await asyncio.wait([task])
        async with self._api_lock:
            try:
                # Unlike close(), this ends the threads too
                await self.api.__aexit__(None, None, None)
            except MomongaError:
                _LOGGER.warning("Failed to close the session", exc_info=True)

    @override
    async def _async_setup(self) -> None:
        await self._async_call(self.api.open)
        try:
            supported = frozenset(
                await self._async_call(self.api.get_properties_to_get_values)
            )
        except MomongaError:
            _LOGGER.debug("Failed to fetch the supported properties", exc_info=True)
            return
        self.device_info_data.supported_epcs = supported

        if epcs := set(_DEVICE_INFO_EPCS.intersection(supported)):
            await asyncio.sleep(self.api.internal_xmit_interval)
            await self._async_fetch_device_info(epcs)

    async def _async_fetch_device_info(self, epcs: set[EchonetPropertyCode]) -> None:
        """Fetch static device information from the smart meter."""
        try:
            properties = await self._async_request_epcs(epcs)
        except MomongaError:
            _LOGGER.debug("Failed to fetch device information", exc_info=True)
            return
        info = self.device_info_data
        info.serial_number = _clean_serial_number(
            properties.get(EchonetPropertyCode.serial_number)
        )
        if raw := properties.get(EchonetPropertyCode.manufacturer_code):
            info.manufacturer_code = raw.hex().upper()
        info.echonet_version = properties.get(
            EchonetPropertyCode.standard_version_information
        )

    @override
    async def _async_update_data(self) -> BRouteData:
        """Update data."""
        supported = self.device_info_data.supported_epcs
        now = dt_util.now()
        readings = (self.data_or_none or BRouteData()).fixed_time_readings
        epcs = set(_POLL_EPCS.intersection(supported) or _BASE_EPCS)
        epcs.update(
            epc
            for epc in _FIXED_TIME_EPCS.intersection(supported)
            if _needs_fixed_time_poll(now, readings.get(epc))
        )

        try:
            if not self.api.is_open:
                # The session is left closed when momonga gives up recovering it
                await self._async_call(self.api.reopen)
            started_seq = self._notification_seq.copy()
            properties = await self._async_request_epcs(epcs)
        except MomongaError as error:
            raise UpdateFailed(error) from error

        if self._notification_task is not None and self._notification_task.done():
            # The listener ends with the session it was reading from
            self.start_notification_listener(self.config_entry)

        # Read again, since announcements may have updated it during the poll
        data = self.data_or_none or BRouteData()
        current = {
            epc: value
            for epc, value in properties.items()
            if _supersedes(
                data,
                epc,
                value,
                overtaken=self._notification_seq[epc] != started_seq[epc],
            )
        }
        self.announced_epcs.clear()
        return replace(
            _apply_properties(data, current, self.api.energy_unit),
            link_quality=self.api.lqi,
            signal_strength=self.api.rssi,
        )

    @callback
    def start_notification_listener(self, entry: BRouteConfigEntry) -> None:
        """Start listening for the readings the meter announces on its own."""
        self._notification_task = entry.async_create_background_task(
            self.hass,
            self.async_listen_notifications(),
            name=f"{DOMAIN} notifications",
        )

    async def async_listen_notifications(self) -> None:
        """Apply the readings the meter announces until the session is lost."""
        try:
            async for notification in self.api.notifications(timeout=60):
                # momonga hands over a value it could not read as raw bytes
                properties = {
                    epc: value
                    for epc, value in notification["properties"].items()
                    if epc in _NOTIFIED_EPCS
                    and value is not None
                    and not isinstance(value, bytes)
                    and _supersedes(self.data, epc, value)
                }
                if properties:
                    self._notification_seq.update(properties.keys())
                    self.announced_epcs.update(properties)
                    # async_set_updated_data would postpone the next poll and
                    # pass the readings of a failed one off as current
                    self.data = _apply_properties(
                        self.data, properties, self.api.energy_unit
                    )
                    self.async_update_listeners()
        except MomongaError:
            _LOGGER.debug("Stopped listening for notifications", exc_info=True)
            # Without a session, changes to the announced values go unnoticed
            self.announced_epcs.clear()
            self.async_update_listeners()


def build_device_info(coordinator: BRouteUpdateCoordinator) -> DeviceInfo:
    """Build device information from coordinator data."""
    device = DeviceInfo(
        identifiers={(DOMAIN, coordinator.bid)},
        name=f"Route B Smart Meter {coordinator.bid}",
    )
    data = coordinator.device_info_data
    if data.manufacturer_code is not None:
        device.manufacturer = data.manufacturer_code
    if data.serial_number is not None:
        device.serial_number = data.serial_number
    if data.echonet_version is not None:
        device.sw_version = data.echonet_version
    return device
