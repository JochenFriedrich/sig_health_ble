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


# ── GlucoseHistorySensor attributes ────────────────────────────────────────────

class TestGlucoseHistorySensor:
    """Regression: attributes called _bpm_validity and an undefined `seq`,
    so the measurements list could never be rendered."""

    def test_measurements_attribute(self):
        from custom_components.sig_health_ble.devices.glucose.history_sensor import (
            GlucoseHistorySensor,
        )
        from custom_components.sig_health_ble.devices.glucose.parser import (
            parse_glucose_measurement,
        )

        coord = MagicMock()
        coord.address = "3C:E0:02:01:6F:40"
        coord.device_name = "Test Meter"
        entry = SimpleNamespace(entry_id="entry_glucose", title="Meter", options={})
        sensor = GlucoseHistorySensor(coord, entry)
        sensor._history = [
            parse_glucose_measurement(
                _build_glucose_packet(seq=7, base_time=datetime(2026, 12, 20, 8, 0), concentration=5.5)
            )
        ]

        rows = sensor.extra_state_attributes["measurements"]
        assert len(rows) == 1
        row = rows[0]
        assert row["sequence_number"] == 7
        assert row["glucose_mmol_l"] == 5.5
        assert row["glucose"] is not None
        assert row["valid"] is True and row["status"] == "OK"
        assert row["timestamp"].startswith("2026-12-20T08:00:00")
