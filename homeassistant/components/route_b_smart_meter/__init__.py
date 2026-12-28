"""The Smart Meter B Route integration."""

import logging

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .coordinator import BRouteConfigEntry, BRouteUpdateCoordinator

_LOGGER = logging.getLogger(__name__)
PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.BINARY_SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: BRouteConfigEntry) -> None:
    """Set up Smart Meter B Route from a config entry."""

    coordinator = BRouteUpdateCoordinator(hass, entry)
    try:
        await coordinator.async_config_entry_first_refresh()
        entry.runtime_data = coordinator
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except BaseException:
        # The module serves one session at a time, and a retry needs it
        await coordinator.async_close()
        raise
    coordinator.start_notification_listener(entry)


async def async_unload_entry(hass: HomeAssistant, entry: BRouteConfigEntry) -> None:
    """Unload a config entry."""
    await entry.runtime_data.async_close()
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
