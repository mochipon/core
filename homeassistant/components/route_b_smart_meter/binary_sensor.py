"""Binary sensor platform for the Smart Meter B Route integration."""

from typing import override

from momonga import EchonetPropertyCode

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import ATTR_API_FAULT_STATUS
from .coordinator import BRouteConfigEntry, BRouteUpdateCoordinator, build_device_info


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BRouteConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Smart Meter B-route binary sensors."""
    coordinator = entry.runtime_data

    if EchonetPropertyCode.fault_status in coordinator.device_info_data.supported_epcs:
        async_add_entities([SmartMeterBRouteFaultSensor(coordinator)])


class SmartMeterBRouteFaultSensor(
    CoordinatorEntity[BRouteUpdateCoordinator], BinarySensorEntity
):
    """Binary sensor that is on while the smart meter reports a fault."""

    _attr_has_entity_name = True
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = ATTR_API_FAULT_STATUS

    def __init__(self, coordinator: BRouteUpdateCoordinator) -> None:
        """Initialize Smart Meter B-route fault sensor entity."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.bid}_{ATTR_API_FAULT_STATUS}"
        self._attr_device_info = build_device_info(coordinator)

    @property
    @override
    def available(self) -> bool:
        """Return true if the last poll succeeded or the meter announced it since."""
        return (
            super().available
            or EchonetPropertyCode.fault_status in self.coordinator.announced_epcs
        )

    @property
    @override
    def is_on(self) -> bool | None:
        """Return true if the smart meter reports a fault."""
        return self.coordinator.data.fault_status
