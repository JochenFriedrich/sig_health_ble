"""Shared base for the BPM / Glucose history sensors.

The sensor exposes the measurement history as a ``measurements`` attribute
(list of plain dicts). Rows are built once when a transfer arrives and then
merged with the rows already known, so that:

  * the history survives Home Assistant restarts (RestoreEntity), and
  * records the device has since dropped from its own memory stay visible
    (up to the configured maximum number of entries).
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import callback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    CONF_MAX_HISTORY,
    CONF_TIME_WINDOW_ENABLED,
    CONF_TIME_WINDOW_MINUTES,
    _DEFAULT_MAX_HISTORY,
    _DEFAULT_TIME_WINDOW_ENABLED,
    _DEFAULT_TIME_WINDOW_MINUTES,
)

ATTR_MEASUREMENTS = "measurements"


def timestamp_ok(
    device_ts: datetime | None,
    received_at: datetime,
    window_enabled: bool,
    window_minutes: int,
) -> tuple[bool, str]:
    """Return (ok, reason_if_not_ok) for the device-clock plausibility window."""
    if not window_enabled or device_ts is None:
        return True, ""
    delta = abs((received_at - device_ts).total_seconds()) / 60
    if delta > window_minutes:
        h, m = divmod(int(delta), 60)
        desc = f"{h}h {m}min off" if h else f"{m}min off"
        return False, f"timestamp {desc}"
    return True, ""


def _row_key(row: dict) -> Any:
    """Identity of a row: its timestamp, or the full content if it has none."""
    ts = row.get("timestamp")
    if ts is not None:
        return ("ts", ts)
    return ("row", tuple(sorted((k, repr(v)) for k, v in row.items())))


def _row_sort_key(row: dict) -> float:
    ts = row.get("timestamp")
    if not ts:
        return float("-inf")
    try:
        return datetime.fromisoformat(ts).timestamp()
    except (TypeError, ValueError):
        return float("-inf")


def merge_rows(new: list[dict], old: list[dict], max_entries: int) -> list[dict]:
    """Merge *new* rows into *old* ones (new wins on equal key), newest first."""
    merged: dict[Any, dict] = {}
    for row in old:
        merged.setdefault(_row_key(row), row)
    for row in new:
        merged[_row_key(row)] = row
    rows = sorted(merged.values(), key=_row_sort_key, reverse=True)
    return rows[:max_entries] if max_entries and max_entries > 0 else rows


class HistorySensorBase(CoordinatorEntity, RestoreEntity, SensorEntity):
    """History sensor that keeps its rows across restarts.

    Subclasses implement :meth:`_build_row` for one measurement object.
    """

    _attr_icon = "mdi:history"
    _attr_state_class = None

    def __init__(self, coordinator: Any, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._rows: list[dict] = []
        self._attr_native_value = 0

    @property
    def _opts(self) -> dict:
        return self._entry.options or {}

    def _build_row(
        self, m: Any, received_at: datetime, window_enabled: bool, window_minutes: int
    ) -> dict:
        raise NotImplementedError

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is None:
            return
        restored = last.attributes.get(ATTR_MEASUREMENTS)
        if isinstance(restored, list):
            rows = [dict(r) for r in restored if isinstance(r, dict)]
            self._rows = merge_rows([], rows, self._max_entries)
            self._attr_native_value = len(self._rows)

    @property
    def _max_entries(self) -> int:
        return self._opts.get(CONF_MAX_HISTORY, _DEFAULT_MAX_HISTORY)

    @property
    def extra_state_attributes(self) -> dict:
        return {ATTR_MEASUREMENTS: self._rows}

    @callback
    def _handle_coordinator_update(self) -> None:
        m = self.coordinator.data
        if m is None:
            return
        history = getattr(m, "_history", None) or []
        received_at = datetime.now().astimezone()
        window_enabled = self._opts.get(CONF_TIME_WINDOW_ENABLED, _DEFAULT_TIME_WINDOW_ENABLED)
        window_minutes = self._opts.get(CONF_TIME_WINDOW_MINUTES, _DEFAULT_TIME_WINDOW_MINUTES)
        new_rows = [
            self._build_row(item, received_at, window_enabled, window_minutes)
            for item in history
        ]
        self._rows = merge_rows(new_rows, self._rows, self._max_entries)
        self._attr_native_value = len(self._rows)
        self.async_write_ha_state()
