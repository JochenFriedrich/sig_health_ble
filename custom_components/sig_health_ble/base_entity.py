"""Base entity class for all SIG Health BLE sensors."""
from __future__ import annotations

import logging
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity, DataUpdateCoordinator
from homeassistant.util import dt as dt_util

_LOGGER = logging.getLogger(__name__)

# Attributes HA derives from the entity itself — never restore these as data
_HA_OWN_ATTRS = frozenset({
    "friendly_name", "unit_of_measurement", "device_class", "state_class",
    "icon", "attribution", "options", "entity_picture", "supported_features",
    "assumed_state", "restored",
})
_SKIP_STATES = ("unavailable", "unknown", None, "")


def restorable_attributes(attrs: Any) -> dict[str, Any]:
    """Device-specific attributes from a stored state, minus HA's own ones."""
    return {k: v for k, v in dict(attrs or {}).items() if k not in _HA_OWN_ATTRS}


class SigHealthBleEntity(CoordinatorEntity, RestoreEntity, SensorEntity):
    """Base class for all SIG Health BLE sensor entities.

    Restores last known value on HA restart so:
      - The sensor never appears unavailable between measurements
      - Long-Term Statistics accumulates correctly (hourly job always
        sees a valid state rather than 'unavailable')
    """

    _attr_should_poll = False

    # Read-only default; replaced (never mutated) when a state is restored
    _restored_attributes: Mapping[str, Any] = MappingProxyType({})

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state is None or last_state.state in _SKIP_STATES:
            return
        try:
            value = self._restore_value(last_state.state)
        except (ValueError, TypeError):
            return
        if value is None:
            return
        self._attr_native_value = value
        self._restored_attributes = restorable_attributes(last_state.attributes)
        _LOGGER.debug("[%s] Restored last state: %s", self.unique_id, last_state.state)

    @property
    def _has_restored_value(self) -> bool:
        """True while no new data arrived but a value was restored."""
        return self._attr_native_value is not None

    def _restore_value(self, state: str) -> Any:
        """Convert the stored state string back to a native value.

        Timestamp sensors need a datetime, numeric ones a float; everything
        else (booleans, enums, text) is restored as the stored string.
        """
        if self.device_class == SensorDeviceClass.TIMESTAMP:
            return dt_util.parse_datetime(state)
        for conv in (int, float):
            try:
                return conv(state)
            except (ValueError, TypeError):
                pass
        return state

class MeasurementSensor(CoordinatorEntity, RestoreEntity, SensorEntity):
    """Single composite sensor exposing all measurement fields as attributes.

    Designed to co-exist alongside the individual field sensors — both are
    registered; users can choose whichever suits their use case.
    """

    _attr_has_entity_name = True
    _attr_should_poll = False

    # Read-only default; replaced (never mutated) when a state is restored
    _restored_attributes: Mapping[str, Any] = MappingProxyType({})

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state is None or last_state.state in _SKIP_STATES:
            return
        try:
            self._attr_native_value = float(last_state.state)
        except (ValueError, TypeError):
            return
        self._restored_attributes = restorable_attributes(last_state.attributes)

    @property
    def native_value(self) -> Any:
        data = self.coordinator.data
        if data is None:
            return self._attr_native_value
        return self._primary_value(data)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data
        if data is None:
            return dict(self._restored_attributes)
        # Omit None values so the attribute list stays clean
        return {k: v for k, v in self._attributes(data).items() if v is not None}

    def _primary_value(self, data: Any) -> Any:
        raise NotImplementedError

    def _attributes(self, data: Any) -> dict[str, Any]:
        raise NotImplementedError

