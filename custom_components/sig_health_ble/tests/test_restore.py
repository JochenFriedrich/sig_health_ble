"""Restore of the field sensors after a Home Assistant restart.

Regression: the sensors restored their last value but `available` returned
False as long as the coordinator had no fresh data, so every reading was
unavailable after a restart — and that state was then saved again, losing
the value for good. Timestamp sensors were restored as plain strings, which
HA rejects for device_class timestamp.
"""
from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from custom_components.sig_health_ble.devices.scale import sensor as scale_sensor
from custom_components.sig_health_ble.devices.bpm import sensor as bpm_sensor


def _desc(module, key: str):
    for name, value in vars(module).items():
        if name.startswith("_") and name.endswith("DESCRIPTION") and value.key == key:
            return value
        if isinstance(value, tuple):
            for d in value:
                if getattr(d, "key", None) == key:
                    return d
    raise KeyError(key)


def _coordinator(data=None):
    coord = MagicMock()
    coord.data = data
    coord.last_update_success = True
    coord.address = "AA:BB:CC:DD:EE:FF"
    coord.device_name = "Test"
    return coord


def _entry():
    return SimpleNamespace(entry_id="entry", title="Test", data={}, options={})


async def _restore(sensor, last_state):
    with patch("homeassistant.helpers.update_coordinator.CoordinatorEntity.async_added_to_hass"), \
         patch.object(type(sensor), "async_get_last_state", return_value=last_state):
        await sensor.async_added_to_hass()


def _scale(key: str, data=None):
    return scale_sensor.ScaleSensor(_coordinator(data), _entry(), _desc(scale_sensor, key))


def _bpm(key: str, data=None):
    return bpm_sensor.BPMSensor(_coordinator(data), _entry(), _desc(bpm_sensor, key))


class TestRestoreAfterRestart:
    @pytest.mark.asyncio
    async def test_weight_restored_and_available(self):
        sensor = _scale("weight_kg")
        await _restore(sensor, SimpleNamespace(state="82.4", attributes={
            "friendly_name": "BF105 Weight", "unit_of_measurement": "kg",
            "device_class": "weight", "device_timestamp": "2026-12-24T07:10:00+01:00",
            "weight_unit_from_device": "kg",
        }))
        assert sensor.available is True
        assert sensor.native_value == 82.4
        # Device attributes come back, HA's own ones are not duplicated
        assert sensor.extra_state_attributes == {
            "device_timestamp": "2026-12-24T07:10:00+01:00",
            "weight_unit_from_device": "kg",
        }

    @pytest.mark.asyncio
    async def test_integer_value_stays_integer(self):
        sensor = _bpm("pulse_rate")
        await _restore(sensor, SimpleNamespace(state="72", attributes={}))
        assert sensor.native_value == 72 and isinstance(sensor.native_value, int)

    @pytest.mark.asyncio
    async def test_timestamp_restored_as_datetime(self):
        sensor = _bpm("measurement_time")
        await _restore(sensor, SimpleNamespace(state="2026-12-24T06:10:00+00:00", attributes={}))
        assert sensor.native_value == datetime(2026, 12, 24, 6, 10, tzinfo=timezone.utc)
        assert sensor.available is True

    @pytest.mark.asyncio
    async def test_text_value_restored_as_string(self):
        sensor = _bpm("irregular_pulse")
        await _restore(sensor, SimpleNamespace(state="False", attributes={}))
        assert sensor.native_value == "False"
        assert sensor.available is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize("stored", ["unavailable", "unknown", ""])
    async def test_nothing_to_restore_stays_unavailable(self, stored):
        sensor = _scale("weight_kg")
        await _restore(sensor, SimpleNamespace(state=stored, attributes={}))
        assert sensor.available is False

    @pytest.mark.asyncio
    async def test_no_stored_state(self):
        sensor = _scale("weight_kg")
        await _restore(sensor, None)
        assert sensor.available is False
        assert sensor.extra_state_attributes == {}

    @pytest.mark.asyncio
    async def test_fresh_data_wins_over_restored(self):
        sensor = _scale("weight_kg")
        await _restore(sensor, SimpleNamespace(state="82.4", attributes={"x": 1}))
        m = MagicMock()
        m.weight_kg = 80.1
        m.weight = None
        m.body_composition = None
        m.timestamp = None
        sensor.coordinator.data = m
        assert sensor.native_value == 80.1
        assert sensor.extra_state_attributes == {}

    @pytest.mark.asyncio
    async def test_coordinator_failure_still_unavailable(self):
        sensor = _scale("weight_kg")
        await _restore(sensor, SimpleNamespace(state="82.4", attributes={}))
        sensor.coordinator.last_update_success = False
        assert sensor.available is False


class TestMeanArterialPressureOptional:
    def test_unavailable_when_device_sends_no_map(self):
        from custom_components.sig_health_ble.devices.bpm.parser import (
            parse_blood_pressure_measurement,
        )
        m = parse_blood_pressure_measurement(
            bytes.fromhex("1e7d004c000000ea070c18150f004600000000")
        )
        assert _bpm("mean_arterial_pressure", m).available is False
        assert _bpm("systolic", m).available is True
