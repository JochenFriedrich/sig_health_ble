from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.device_registry import DeviceInfo

from ...const import DOMAIN
from ...history_base import HistorySensorBase, timestamp_ok


def _bpm_validity(
    m: Any,
    received_at: datetime,
    window_enabled: bool,
    window_minutes: int,
) -> tuple[bool, str]:
    """Return (valid, problem_description) for a BloodPressureMeasurement."""
    # Status flags
    if m.status_raw is not None and m.status_raw != 0:
        summary = m.status_summary or f"flags 0x{m.status_raw:04x}"
        return False, summary
    # measurement_valid=False with no status bits set (shouldn't happen, but guard)
    if m.measurement_valid is False:
        return False, "invalid measurement"
    # Timestamp window
    ts_ok, ts_reason = timestamp_ok(m.timestamp, received_at, window_enabled, window_minutes)
    if not ts_ok:
        return False, ts_reason
    return True, ""


class BPMHistorySensor(HistorySensorBase):
    """History sensor — keeps every measurement, valid or not, across restarts."""

    def __init__(self, coordinator: Any, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_bpm_history"
        self._attr_name = f"{entry.title} History"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.address)},
            name=coordinator.device_name,
            manufacturer="Bluetooth SIG",
            model="Blood Pressure Monitor (0x1810)",
        )

    def _build_row(
        self, m: Any, received_at: datetime, window_enabled: bool, window_minutes: int
    ) -> dict:
        valid, problem = _bpm_validity(m, received_at, window_enabled, window_minutes)
        return {
            "timestamp": m.timestamp.isoformat() if m.timestamp else None,
            "systolic":  int(m.systolic)   if m.systolic   is not None else None,
            "diastolic": int(m.diastolic)  if m.diastolic  is not None else None,
            "pulse":     int(m.pulse_rate) if m.pulse_rate is not None else None,
            "valid":     valid,
            "status":    "OK" if valid else problem,
        }
