"""Tests for the Current Time Service clock sync."""
from __future__ import annotations

from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from bleak import BleakError

from custom_components.sig_health_ble.ble_time import (
    CURRENT_TIME_SERVICE_UUID, CURRENT_TIME_UUID,
    encode_current_time, sync_current_time,
)
from custom_components.sig_health_ble.devices.scale.const import WEIGHT_MEASUREMENT_UUID, WEIGHT_SCALE_SERVICE_UUID
from custom_components.sig_health_ble.devices.scale.coordinator import ScaleCoordinator
from custom_components.sig_health_ble.devices.scale.parser import _parse_timestamp
from custom_components.sig_health_ble.tests.conftest import FakeBleakClient, FakeService, make_char

ADDR = "AA:BB:CC:DD:EE:FF"
WEIGHT_DATA = bytes.fromhex("0ece4bea070c1614063a0128011207")


def _client(properties=("read", "write", "notify")):
    return FakeBleakClient([
        FakeService(WEIGHT_SCALE_SERVICE_UUID, [make_char(WEIGHT_MEASUREMENT_UUID, 10)]),
        FakeService(CURRENT_TIME_SERVICE_UUID,
                    [make_char(CURRENT_TIME_UUID, 20, list(properties))]),
    ])


def test_encode():
    # Tuesday, half a second past
    data = encode_current_time(datetime(2026, 12, 22, 19, 6, 58, 500_000))
    assert data == bytes.fromhex("ea070c1613063a028000")


@pytest.mark.parametrize("month", [1, 7])
def test_roundtrip_with_parser_in_winter_and_summer(month):
    local = datetime(2026, month, 15, 12, 30, 5)
    parsed, _ = _parse_timestamp(encode_current_time(local), 0)
    assert parsed == local.astimezone()


async def test_writes_time():
    client = _client()
    before = datetime.now().replace(microsecond=0)
    assert await sync_current_time(client, ADDR) is True
    [(handle, data)] = client._written
    assert handle == 20
    written, _ = _parse_timestamp(data, 0)
    assert before.astimezone() <= written <= datetime.now().astimezone()


async def test_no_service():
    assert await sync_current_time(FakeBleakClient(), ADDR) is False


async def test_read_only():
    client = _client(("read", "notify"))
    assert await sync_current_time(client, ADDR) is False
    assert client._written == []


async def _run_scale_session(client):
    coord = ScaleCoordinator.__new__(ScaleCoordinator)
    coord.address = ADDR
    coord._device_info_read = True
    coord.async_set_updated_data = MagicMock()
    start = client.start_notify

    async def start_notify(handle, cb):
        await start(handle, cb)
        client.fire_notify(handle, WEIGHT_DATA)

    client.start_notify = start_notify
    with patch(f"{ScaleCoordinator.__module__}.IDLE_AFTER_LAST_RECORD_TIMEOUT", 0.05):
        await coord._do_session(client)
    return coord.async_set_updated_data


async def test_scale_session_sets_clock():
    client = _client()
    published = await _run_scale_session(client)
    published.assert_called_once()
    assert [h for h, _ in client._written] == [20]


@pytest.mark.parametrize("exc", [BleakError("write failed"), TimeoutError()])
async def test_scale_session_survives_write_error(exc):
    client = _client()
    client.write_gatt_char = AsyncMock(side_effect=exc)
    published = await _run_scale_session(client)
    client.write_gatt_char.assert_awaited_once()
    assert published.call_args[0][0].weight_kg == 97.03
