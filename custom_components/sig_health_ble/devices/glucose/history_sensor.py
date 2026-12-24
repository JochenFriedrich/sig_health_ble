from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.device_registry import DeviceInfo

from ...const import DOMAIN
from ...history_base import HistorySensorBase, timestamp_ok


def _glucose_validity(
    m: Any,
    received_at: datetime,
    window_enabled: bool,
    window_minutes: int,
) -> tuple[bool, str]:
    """Return (valid, status_text) for a GlucoseMeasurement.

    status_text is empty for a clean reading; advisory flags (battery low,
    time fault) are reported there while the reading stays valid.
    """
    summary = ""
    if m.status_raw:
        summary = m.status_summary or f"flags 0x{m.status_raw:04x}"
        if m.measurement_valid is False:
            return False, summary
    # Timestamp window
    ts_ok, ts_reason = timestamp_ok(m.timestamp, received_at, window_enabled, window_minutes)
    if not ts_ok:
        return False, ", ".join(x for x in (summary, ts_reason) if x)
    return True, summary


class GlucoseHistorySensor(HistorySensorBase):
    """History sensor — keeps every measurement, valid or not, across restarts."""

    def __init__(self, coordinator: Any, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = f"{entry.entry_id}_glucose_history"
        self._attr_name = f"{entry.title} History"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.address)},
            name=coordinator.device_name,
            manufacturer="Bluetooth SIG",
            model="Glucose Meter (0x1808)",
        )

    def _build_row(
        self, m: Any, received_at: datetime, window_enabled: bool, window_minutes: int
    ) -> dict:
        valid, problem = _glucose_validity(m, received_at, window_enabled, window_minutes)
        return {
            "timestamp":       m.timestamp.isoformat() if m.timestamp else None,
            "sequence_number": m.sequence_number,
            "glucose":         round(float(m.glucose_mg_dl), 1) if m.glucose_mg_dl is not None else None,
            "glucose_mmol_l":  round(float(m.glucose_mmol_l), 1) if m.glucose_mmol_l is not None else None,
            "sample_type":     m.sample_type,
            "sample_location": m.sample_location,
            "valid":           valid,
            "status":          problem or "OK",
        }
