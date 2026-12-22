"""Set the clock of a BLE device via the SIG Current Time Service (0x1805)."""
from __future__ import annotations

import asyncio
import logging
import struct
from datetime import datetime
from typing import Any

_LOGGER = logging.getLogger(__name__)

CURRENT_TIME_SERVICE_UUID = "00001805-0000-1000-8000-00805f9b34fb"
CURRENT_TIME_UUID         = "00002a2b-0000-1000-8000-00805f9b34fb"

TIME_WRITE_TIMEOUT = 5.0


def encode_current_time(now: datetime) -> bytes:
    """Encode a datetime as Current Time characteristic value (10 bytes).

    year(u16 LE) month day hour minute second weekday(1=Mon..7=Sun)
    fractions256 adjust_reason
    """
    return struct.pack(
        "<HBBBBBBBB",
        now.year, now.month, now.day, now.hour, now.minute, now.second,
        now.isoweekday(), now.microsecond * 256 // 1_000_000, 0,
    )


async def sync_current_time(client: Any, address: str) -> bool:
    """Write the current local time to the device. Never raises on failure.

    SIG health devices report timestamps as bare local time without a zone, so
    a device that is never set keeps running on the old offset after a DST
    change. datetime.now() uses the same system time zone as the parsers'
    astimezone(), so written and parsed times always match.
    """
    char = next(
        (
            c
            for svc in client.services
            if str(svc.uuid).lower() == CURRENT_TIME_SERVICE_UUID
            for c in svc.characteristics
            if str(c.uuid).lower() == CURRENT_TIME_UUID
        ),
        None,
    )
    if char is None:
        _LOGGER.debug("[%s] No Current Time characteristic – clock not set", address)
        return False
    if not {"write", "write-without-response"} & set(char.properties):
        _LOGGER.debug("[%s] Current Time is not writable – clock not set", address)
        return False

    now = datetime.now()
    try:
        await asyncio.wait_for(
            client.write_gatt_char(
                char.handle, encode_current_time(now),
                response="write" in char.properties,
            ),
            timeout=TIME_WRITE_TIMEOUT,
        )
    except Exception as exc:  # noqa: BLE001 - must not abort the transfer
        _LOGGER.warning("[%s] Setting the device clock failed (continuing): %r",
                        address, exc)
        return False
    _LOGGER.info("[%s] Device clock set to %s", address, now.isoformat(timespec="seconds"))
    return True
