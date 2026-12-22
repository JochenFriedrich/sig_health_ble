"""Scale sessions reconnect at once when the proxy's bond is stale (error 97)."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from bleak import BleakError

from custom_components.sig_health_ble.adv_notify import coordinator as mod
from custom_components.sig_health_ble.ble_utils import StaleBondError, ensure_paired

ADDR = "AA:BB:CC:DD:EE:FF"
ENC_FAIL = BleakError("Pairing failed due to error: 97")


def _client(pair_error=None):
    client = MagicMock()
    client.pair = AsyncMock(side_effect=pair_error)
    client.disconnect = AsyncMock()
    return client


async def _run(*clients):
    """Run _connect_and_read against the given clients, one per connection."""
    coord = mod.AdvNotifyCoordinator.__new__(mod.AdvNotifyCoordinator)
    coord.hass, coord.address, coord.device_name = MagicMock(), ADDR, "BF105"
    coord._last_successful_read = coord._last_failed_attempt = None
    coord.cooldown_after_measurement = mod.COOLDOWN_AFTER_MEASUREMENT
    coord._do_session = AsyncMock()
    coord.proxy_on_success = MagicMock()
    coord.proxy_on_error = MagicMock()
    coord._clear_advertisement_history = MagicMock()
    connect = AsyncMock(side_effect=list(clients))
    with (
        patch.object(mod, "establish_connection", connect),
        patch.object(mod, "_STALE_BOND_RETRY_DELAY", 0),
    ):
        await coord._connect_and_read(MagicMock())
    return coord, connect


async def test_reconnects_at_once_and_reads():
    first, second = _client(ENC_FAIL), _client()
    coord, connect = await _run(first, second)
    assert connect.await_count == 2
    first.disconnect.assert_awaited_once()
    coord._do_session.assert_awaited_once_with(second)
    assert coord._last_successful_read is not None
    assert coord._last_failed_attempt is None
    coord.proxy_on_error.assert_not_called()


async def test_gives_up_after_one_retry():
    coord, connect = await _run(_client(ENC_FAIL), _client(ENC_FAIL))
    assert connect.await_count == 2
    coord._do_session.assert_not_awaited()
    assert coord._last_failed_attempt is not None
    coord.proxy_on_error.assert_called_once()


async def test_other_pairing_errors_do_not_reconnect():
    _, connect = await _run(_client(BleakError("Pairing failed due to error: 82")))
    assert connect.await_count == 1


async def test_ensure_paired_is_opt_in():
    await ensure_paired(_client(ENC_FAIL), ADDR, 1)
    with pytest.raises(StaleBondError):
        await ensure_paired(_client(ENC_FAIL), ADDR, 1, raise_on_stale_bond=True)
