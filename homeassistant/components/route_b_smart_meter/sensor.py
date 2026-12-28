"""Smart Meter B Route."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import override

from momonga import EchonetPropertyCode

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfEnergy,
    UnitOfPower,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    ATTR_API_FIXED_TIME_CONSUMPTION,
    ATTR_API_FIXED_TIME_ENERGY_TIMESTAMP,
    ATTR_API_FIXED_TIME_RETURN,
    ATTR_API_INSTANTANEOUS_CURRENT_R_PHASE,
    ATTR_API_INSTANTANEOUS_CURRENT_T_PHASE,
    ATTR_API_INSTANTANEOUS_POWER,
    ATTR_API_LINK_QUALITY,
    ATTR_API_SIGNAL_STRENGTH,
    ATTR_API_TOTAL_CONSUMPTION,
    ATTR_API_TOTAL_RETURN,
)
from .coordinator import (
    BRouteConfigEntry,
    BRouteData,
    BRouteUpdateCoordinator,
    build_device_info,
)


@dataclass(frozen=True, kw_only=True)
class SensorEntityDescriptionWithValueAccessor(SensorEntityDescription):
    """Sensor entity description with data accessor."""

    value_accessor: Callable[[BRouteData], StateType | datetime]
    exists_fn: Callable[[BRouteUpdateCoordinator], bool] = lambda _: True
    # Properties the meter announces on its own, any of which updates the sensor
    announced_epcs: frozenset[EchonetPropertyCode] = frozenset()


def _supports_any(
    *epcs: EchonetPropertyCode,
) -> Callable[[BRouteUpdateCoordinator], bool]:
    """Return a check that the meter provides at least one of the properties."""
    return lambda coordinator: (
        not coordinator.device_info_data.supported_epcs.isdisjoint(epcs)
    )


SENSOR_DESCRIPTIONS = (
    SensorEntityDescriptionWithValueAccessor(
        key=ATTR_API_INSTANTANEOUS_CURRENT_R_PHASE,
        translation_key=ATTR_API_INSTANTANEOUS_CURRENT_R_PHASE,
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        value_accessor=lambda data: data.instantaneous_current_r_phase,
    ),
    SensorEntityDescriptionWithValueAccessor(
        key=ATTR_API_INSTANTANEOUS_CURRENT_T_PHASE,
        translation_key=ATTR_API_INSTANTANEOUS_CURRENT_T_PHASE,
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        value_accessor=lambda data: data.instantaneous_current_t_phase,
    ),
    SensorEntityDescriptionWithValueAccessor(
        key=ATTR_API_INSTANTANEOUS_POWER,
        translation_key=ATTR_API_INSTANTANEOUS_POWER,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        value_accessor=lambda data: data.instantaneous_power,
    ),
    SensorEntityDescriptionWithValueAccessor(
        key=ATTR_API_TOTAL_CONSUMPTION,
        translation_key=ATTR_API_TOTAL_CONSUMPTION,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        value_accessor=lambda data: data.total_consumption,
    ),
    SensorEntityDescriptionWithValueAccessor(
        key=ATTR_API_TOTAL_RETURN,
        translation_key=ATTR_API_TOTAL_RETURN,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        value_accessor=lambda data: data.total_return,
        exists_fn=_supports_any(
            EchonetPropertyCode.measured_cumulative_energy_reversed
        ),
    ),
    SensorEntityDescriptionWithValueAccessor(
        key=ATTR_API_FIXED_TIME_CONSUMPTION,
        translation_key=ATTR_API_FIXED_TIME_CONSUMPTION,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        value_accessor=lambda data: data.fixed_time_consumption,
        exists_fn=_supports_any(
            EchonetPropertyCode.cumulative_energy_measured_at_fixed_time
        ),
        announced_epcs=frozenset(
            {EchonetPropertyCode.cumulative_energy_measured_at_fixed_time}
        ),
    ),
    SensorEntityDescriptionWithValueAccessor(
        key=ATTR_API_FIXED_TIME_RETURN,
        translation_key=ATTR_API_FIXED_TIME_RETURN,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        value_accessor=lambda data: data.fixed_time_return,
        exists_fn=_supports_any(
            EchonetPropertyCode.cumulative_energy_measured_at_fixed_time_reversed
        ),
        announced_epcs=frozenset(
            {EchonetPropertyCode.cumulative_energy_measured_at_fixed_time_reversed}
        ),
    ),
    SensorEntityDescriptionWithValueAccessor(
        key=ATTR_API_FIXED_TIME_ENERGY_TIMESTAMP,
        translation_key=ATTR_API_FIXED_TIME_ENERGY_TIMESTAMP,
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_accessor=lambda data: data.fixed_time_timestamp,
        exists_fn=_supports_any(
            EchonetPropertyCode.cumulative_energy_measured_at_fixed_time,
            EchonetPropertyCode.cumulative_energy_measured_at_fixed_time_reversed,
        ),
        announced_epcs=frozenset(
            {
                EchonetPropertyCode.cumulative_energy_measured_at_fixed_time,
                EchonetPropertyCode.cumulative_energy_measured_at_fixed_time_reversed,
            }
        ),
    ),
    SensorEntityDescriptionWithValueAccessor(
        key=ATTR_API_LINK_QUALITY,
        translation_key=ATTR_API_LINK_QUALITY,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_accessor=lambda data: data.link_quality,
        exists_fn=lambda coordinator: coordinator.data.link_quality is not None,
    ),
    SensorEntityDescriptionWithValueAccessor(
        key=ATTR_API_SIGNAL_STRENGTH,
        translation_key=ATTR_API_SIGNAL_STRENGTH,
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_accessor=lambda data: data.signal_strength,
        exists_fn=lambda coordinator: coordinator.data.signal_strength is not None,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BRouteConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Smart Meter B-route entry."""
    coordinator = entry.runtime_data

    async_add_entities(
        SmartMeterBRouteSensor(coordinator, description)
        for description in SENSOR_DESCRIPTIONS
        if description.exists_fn(coordinator)
    )


class SmartMeterBRouteSensor(CoordinatorEntity[BRouteUpdateCoordinator], SensorEntity):
    """Representation of a Smart Meter B-route sensor entity."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: BRouteUpdateCoordinator,
        description: SensorEntityDescriptionWithValueAccessor,
    ) -> None:
        """Initialize Smart Meter B-route sensor entity."""
        super().__init__(coordinator)
        self.entity_description: SensorEntityDescriptionWithValueAccessor = description
        self._attr_unique_id = f"{coordinator.bid}_{description.key}"
        self._attr_device_info = build_device_info(coordinator)

    @property
    @override
    def available(self) -> bool:
        """Return true if the last poll succeeded or the meter announced it since."""
        return super().available or not self.coordinator.announced_epcs.isdisjoint(
            self.entity_description.announced_epcs
        )

    @property
    @override
    def native_value(self) -> StateType | datetime:
        """Return the state of the sensor."""
        return self.entity_description.value_accessor(self.coordinator.data)
