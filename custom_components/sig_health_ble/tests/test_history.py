"""Tests for history building in the notify coordinators (BPM + Glucose).

Regression: GlucoseCoordinator iterated the received-measurements dict (keys =
sequence numbers) instead of its values, failing every session with
"'int' object has no attribute 'timestamp'".
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from custom_components.sig_health_ble.const import CONF_MAX_HISTORY
from custom_components.sig_health_ble.notify.coordinator import build_history
from custom_components.sig_health_ble.devices.glucose.coordinator import GlucoseCoordinator
from custom_components.sig_health_ble.devices.glucose.const import (
    GLUCOSE_SERVICE_UUID, GLUCOSE_MEASUREMENT_UUID, RACP_UUID,
    RACP_OP_RESPONSE, RACP_RESPONSE_SUCCESS,
)
from tests.conftest import FakeBleakClient, FakeService, make_char
from tests.test_parser_glucose import _build_glucose_packet


@dataclass
class _Rec:
    seq: int
    timestamp: datetime | None


def _ts(hour: int) -> datetime:
    return datetime(2026, 12, 20, hour, 0, 0).astimezone()


# ── build_history ──────────────────────────────────────────────────────────────

class TestBuildHistory:
    def test_sorted_newest_first(self):
        recs = [_Rec(1, _ts(8)), _Rec(2, _ts(10)), _Rec(3, _ts(9))]
        out = build_history(recs, 20, dedup_key=lambda r: r.seq)
        assert [r.seq for r in out] == [2, 3, 1]

    def test_truncated_to_max_entries(self):
        recs = [_Rec(i, _ts(i)) for i in range(1, 6)]
        out = build_history(recs, 2, dedup_key=lambda r: r.seq)
        assert [r.seq for r in out] == [5, 4]

    def test_dedup_by_key(self):
        recs = [_Rec(1, _ts(8)), _Rec(2, _ts(8)), _Rec(3, _ts(9))]
        out = build_history(recs, 20, dedup_key=lambda r: r.timestamp)
        assert [r.seq for r in out] == [3, 1]

    def test_missing_timestamp_mixed_with_aware_sorts_last(self):
        # Used to raise TypeError (naive datetime.min vs. aware timestamps)
        recs = [_Rec(1, None), _Rec(2, _ts(8))]
        out = build_history(recs, 20, dedup_key=lambda r: r.seq)
        assert [r.seq for r in out] == [2, 1]


# ── GlucoseCoordinator session ─────────────────────────────────────────────────

class _GlucoseClient(FakeBleakClient):
    """Replies to the RACP 'report all' write with records + RACP success."""

    MEAS_HANDLE = 10
    RACP_HANDLE = 20

    def __init__(self, packets: list[bytes]):
        super().__init__([
            FakeService(uuid=GLUCOSE_SERVICE_UUID, characteristics=[
                make_char(GLUCOSE_MEASUREMENT_UUID, self.MEAS_HANDLE),
                make_char(RACP_UUID, self.RACP_HANDLE),
            ])
        ])
        self._packets = packets

    async def write_gatt_char(self, handle, data, response=False):
        await super().write_gatt_char(handle, data, response)
        if handle == self.RACP_HANDLE:
            for p in self._packets:
                self.fire_notify(self.MEAS_HANDLE, p)
            self.fire_notify(
                self.RACP_HANDLE,
                bytes([RACP_OP_RESPONSE, 0x00, 0x01, RACP_RESPONSE_SUCCESS]),
            )


def _make_glucose_coordinator(options: dict | None = None) -> GlucoseCoordinator:
    hass = MagicMock()
    hass.data = {}
    entry = SimpleNamespace(options=options or {})
    return GlucoseCoordinator(hass, "3C:E0:02:01:6F:40", "Test Meter",
                              config_entry=entry, entry_id="entry_glucose")


class TestGlucoseSessionHistory:
    @pytest.mark.asyncio
    async def test_session_publishes_latest_and_history(self):
        coord = _make_glucose_coordinator()
        client = _GlucoseClient([
            _build_glucose_packet(seq=1, base_time=datetime(2026, 12, 20, 8, 0), concentration=5.5),
            _build_glucose_packet(seq=2, base_time=datetime(2026, 12, 20, 12, 0), concentration=6.1),
            _build_glucose_packet(seq=3, base_time=datetime(2026, 12, 20, 10, 0), concentration=5.8),
        ])
        with patch.object(coord, "async_set_updated_data") as publish:
            await asyncio.wait_for(coord._do_session(client), timeout=5)

        publish.assert_called_once()
        latest = publish.call_args.args[0]
        assert latest.sequence_number == 2
        assert [m.sequence_number for m in latest._history] == [2, 3, 1]

    @pytest.mark.asyncio
    async def test_max_history_option_respected(self):
        coord = _make_glucose_coordinator({CONF_MAX_HISTORY: 2})
        client = _GlucoseClient([
            _build_glucose_packet(seq=i, base_time=datetime(2026, 12, 20, 8 + i, 0), concentration=5.0)
            for i in range(1, 5)
        ])
        with patch.object(coord, "async_set_updated_data") as publish:
            await asyncio.wait_for(coord._do_session(client), timeout=5)

        assert [m.sequence_number for m in publish.call_args.args[0]._history] == [4, 3]

    def test_works_without_config_entry(self):
        coord = GlucoseCoordinator(MagicMock(), "3C:E0:02:01:6F:40", "Test Meter")
        assert coord._opts == {}


# ── History sensors: rows, restore, merge ──────────────────────────────────────

from custom_components.sig_health_ble.history_base import merge_rows  # noqa: E402


def _glucose_sensor(options: dict | None = None, history=None):
    from custom_components.sig_health_ble.devices.glucose.history_sensor import (
        GlucoseHistorySensor,
    )
    coord = MagicMock()
    coord.address = "3C:E0:02:01:6F:40"
    coord.device_name = "Test Meter"
    coord.data = SimpleNamespace(_history=history or [])
    entry = SimpleNamespace(entry_id="entry_glucose", title="Meter", options=options or {})
    sensor = GlucoseHistorySensor(coord, entry)
    sensor.async_write_ha_state = MagicMock()
    return sensor


def _parsed(seq: int, hour: int, mmol: float = 5.5):
    from custom_components.sig_health_ble.devices.glucose.parser import (
        parse_glucose_measurement,
    )
    return parse_glucose_measurement(
        _build_glucose_packet(seq=seq, base_time=datetime(2026, 12, 20, hour, 0), concentration=mmol)
    )


class TestGlucoseHistorySensor:
    """Regression: attributes called _bpm_validity and an undefined `seq`,
    so the measurements list could never be rendered."""

    def test_measurements_attribute(self):
        sensor = _glucose_sensor(history=[_parsed(7, 8)])
        sensor._handle_coordinator_update()

        rows = sensor.extra_state_attributes["measurements"]
        assert len(rows) == 1
        row = rows[0]
        assert row["sequence_number"] == 7
        assert row["glucose_mmol_l"] == 5.5
        assert row["glucose"] is not None
        assert row["valid"] is True and row["status"] == "OK"
        assert row["timestamp"].startswith("2026-12-20T08:00:00")
        assert sensor.native_value == 1
        sensor.async_write_ha_state.assert_called_once()

    @pytest.mark.asyncio
    async def test_restores_rows_after_restart(self):
        sensor = _glucose_sensor()
        last = SimpleNamespace(state="2", attributes={"measurements": [
            {"timestamp": "2026-12-19T08:00:00+01:00", "glucose": 99.0, "valid": True, "status": "OK"},
            {"timestamp": "2026-12-20T08:00:00+01:00", "glucose": 101.0, "valid": True, "status": "OK"},
        ]})
        with patch("homeassistant.helpers.update_coordinator.CoordinatorEntity.async_added_to_hass"), \
             patch.object(type(sensor), "async_get_last_state", return_value=last):
            await sensor.async_added_to_hass()

        rows = sensor.extra_state_attributes["measurements"]
        assert [r["glucose"] for r in rows] == [101.0, 99.0]   # newest first
        assert sensor.native_value == 2

    @pytest.mark.asyncio
    async def test_no_previous_state(self):
        sensor = _glucose_sensor()
        with patch("homeassistant.helpers.update_coordinator.CoordinatorEntity.async_added_to_hass"), \
             patch.object(type(sensor), "async_get_last_state", return_value=None):
            await sensor.async_added_to_hass()
        assert sensor.extra_state_attributes["measurements"] == []
        assert sensor.native_value == 0

    def test_new_transfer_merges_with_restored_rows(self):
        sensor = _glucose_sensor(history=[_parsed(2, 12), _parsed(1, 8)])
        # Restored row the device no longer holds + one duplicate of seq 1
        sensor._rows = [
            {"timestamp": datetime(2026, 12, 20, 8, 0).astimezone().isoformat(), "glucose": 0.0},
            {"timestamp": "2026-12-01T08:00:00+01:00", "glucose": 90.0},
        ]
        sensor._handle_coordinator_update()
        rows = sensor.extra_state_attributes["measurements"]
        assert len(rows) == 3
        assert [r.get("sequence_number") for r in rows] == [2, 1, None]
        assert rows[1]["glucose"] != 0.0          # fresh row replaced the stored one

    def test_max_entries_applied(self):
        sensor = _glucose_sensor(
            options={CONF_MAX_HISTORY: 2},
            history=[_parsed(i, 8 + i) for i in range(1, 5)],
        )
        sensor._handle_coordinator_update()
        assert [r["sequence_number"] for r in sensor.extra_state_attributes["measurements"]] == [4, 3]

    def test_validity_frozen_at_receive_time(self):
        """A stored row keeps its validity; it is not re-evaluated later."""
        sensor = _glucose_sensor(history=[_parsed(1, 8)])
        sensor._handle_coordinator_update()
        first = dict(sensor.extra_state_attributes["measurements"][0])
        assert sensor.extra_state_attributes["measurements"][0] == first


class TestMergeRows:
    def test_rows_without_timestamp_kept_and_sorted_last(self):
        out = merge_rows(
            [{"timestamp": None, "v": 1}, {"timestamp": "2026-12-20T08:00:00+01:00", "v": 2}],
            [{"timestamp": None, "v": 3}],
            20,
        )
        assert [r["v"] for r in out][0] == 2
        assert sorted(r["v"] for r in out) == [1, 2, 3]

    def test_mixed_offsets_sorted_chronologically(self):
        out = merge_rows(
            [{"timestamp": "2026-07-01T10:00:00+02:00"}, {"timestamp": "2026-07-01T08:30:00+00:00"}],
            [], 20,
        )
        # 08:30Z == 10:30+02:00 → newer than 10:00+02:00
        assert out[0]["timestamp"] == "2026-07-01T08:30:00+00:00"



class TestGlucoseHistoryAdvisoryStatus:
    def test_time_fault_row_valid_with_status(self):
        from custom_components.sig_health_ble.devices.glucose.parser import (
            parse_glucose_measurement,
        )
        m = parse_glucose_measurement(bytes.fromhex("0b6200ea070c18160b25cbffcab0f80008"))
        sensor = _glucose_sensor(history=[m])
        sensor._handle_coordinator_update()
        row = sensor.extra_state_attributes["measurements"][0]
        assert row["valid"] is True
        assert row["status"] == "time_fault"
        assert row["sample_type"] == "Undetermined Plasma"


# ── Glucose: device clock sync via Current Time Service ────────────────────────

class _GlucoseClientWithCts(_GlucoseClient):
    CTS_HANDLE = 30

    def __init__(self, packets, writable=True):
        super().__init__(packets)
        from custom_components.sig_health_ble.ble_time import (
            CURRENT_TIME_SERVICE_UUID, CURRENT_TIME_UUID,
        )
        props = ["read", "write", "notify"] if writable else ["read", "notify"]
        self.services.append(FakeService(uuid=CURRENT_TIME_SERVICE_UUID, characteristics=[
            make_char(CURRENT_TIME_UUID, self.CTS_HANDLE, props),
        ]))


class TestGlucoseClockSync:
    @pytest.mark.asyncio
    async def test_clock_set_after_transfer(self):
        coord = _make_glucose_coordinator()
        client = _GlucoseClientWithCts([
            _build_glucose_packet(seq=1, base_time=datetime(2026, 12, 24, 21, 18), concentration=11.2),
        ])
        with patch.object(coord, "async_set_updated_data") as publish:
            await asyncio.wait_for(coord._do_session(client), timeout=5)

        publish.assert_called_once()
        handles = [h for h, _ in client._written]
        assert handles == [_GlucoseClient.RACP_HANDLE, _GlucoseClientWithCts.CTS_HANDLE]
        cts_value = client._written[-1][1]
        assert len(cts_value) == 10
        assert int.from_bytes(cts_value[0:2], "little") == datetime.now().year

    @pytest.mark.asyncio
    async def test_no_writable_cts_still_publishes(self):
        coord = _make_glucose_coordinator()
        client = _GlucoseClientWithCts([
            _build_glucose_packet(seq=1, base_time=datetime(2026, 12, 24, 21, 18), concentration=11.2),
        ], writable=False)
        with patch.object(coord, "async_set_updated_data") as publish:
            await asyncio.wait_for(coord._do_session(client), timeout=5)
        publish.assert_called_once()
        assert [h for h, _ in client._written] == [_GlucoseClient.RACP_HANDLE]

    @pytest.mark.asyncio
    async def test_without_cts_service(self):
        coord = _make_glucose_coordinator()
        client = _GlucoseClient([
            _build_glucose_packet(seq=1, base_time=datetime(2026, 12, 24, 21, 18), concentration=11.2),
        ])
        with patch.object(coord, "async_set_updated_data") as publish:
            await asyncio.wait_for(coord._do_session(client), timeout=5)
        publish.assert_called_once()
