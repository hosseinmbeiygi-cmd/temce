"""Redis Streams transport, including atomic adoption of legacy list messages."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

from redis.exceptions import ResponseError

logger = logging.getLogger(__name__)
GROUP = "workers"

# Verify the legacy worker lease in the same operation as the transfer. Read
# first so that a destination type/size error leaves the source intact.
_IMPORT_LIST = """
if #KEYS == 3 and redis.call('EXISTS', KEYS[3]) == 1 then return 0 end
local payload = redis.call('LINDEX', KEYS[1], -1)
if not payload then return 0 end
redis.call('XADD', KEYS[2], '*', 'payload', payload)
redis.call('RPOP', KEYS[1])
return 1
"""

# Another consumer may have reclaimed the entry while this worker was paused.
# Fence all mutations on the current pending-entry owner.
_CHECK_OWNER = """
local pending = redis.call('XPENDING', KEYS[1], ARGV[1], ARGV[2], ARGV[2], 1)
if #pending == 0 or pending[1][2] ~= ARGV[3] then return 0 end
"""
_RENEW = _CHECK_OWNER + """
redis.call('XCLAIM', KEYS[1], ARGV[1], ARGV[3], 0, ARGV[2], 'JUSTID')
return 1
"""
_SETTLE = _CHECK_OWNER + """
if ARGV[4] == 'retry' then
    redis.call('XADD', KEYS[1], '*', 'payload', ARGV[5])
elseif ARGV[4] == 'dead' then
    redis.call('LPUSH', KEYS[2], ARGV[5])
end
redis.call('XACK', KEYS[1], ARGV[1], ARGV[2])
redis.call('XDEL', KEYS[1], ARGV[2])
return 1
"""


@dataclass(frozen=True)
class StreamEntry:
    entry_id: str | bytes
    payload: str | bytes
    deliveries: int


class StreamQueue:
    def __init__(self, client: Any, name: str, dead: str, owner: str, lease_seconds: int):
        self.client = client
        self.name = name
        self.stream = f"{name}:stream"
        self.dead = dead
        self.owner = owner
        self.lease_ms = max(1000, lease_seconds * 1000)
        self.cursor: str | bytes = "0-0"

    async def ensure_group(self) -> None:
        try:
            await self.client.xgroup_create(self.stream, GROUP, id="0-0", mkstream=True)
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    async def recover_legacy_workers(self) -> None:
        async for key in self.client.scan_iter(match=f"{self.name}:processing:*"):
            name = key.decode() if isinstance(key, bytes) else key
            lease = f"{self.name}:worker:{name.rsplit(':', 1)[-1]}"
            while await self.client.eval(_IMPORT_LIST, 3, key, self.stream, lease):
                continue

    async def claim(self, timeout_seconds: int) -> StreamEntry | None:
        await self.client.eval(_IMPORT_LIST, 2, self.name, self.stream)
        reply = await self.client.xautoclaim(
            self.stream, GROUP, self.owner, self.lease_ms, self.cursor, count=1
        )
        self.cursor, entries = reply[:2]
        deliveries = 1
        if entries:
            entry_id = entries[0][0]
            pending = await self.client.xpending_range(self.stream, GROUP, entry_id, entry_id, 1)
            if not pending:
                return None
            deliveries = int(pending[0]["times_delivered"])
        else:
            response = await self.client.xreadgroup(
                GROUP, self.owner, {self.stream: ">"}, count=1, block=max(1, timeout_seconds) * 1000
            )
            if not response:
                return None
            entries = response[0][1]
        entry_id, fields = entries[0]
        return StreamEntry(entry_id, fields.get("payload", fields.get(b"payload", "")), deliveries)

    async def heartbeat(self, entry: StreamEntry) -> None:
        while True:
            await asyncio.sleep(self.lease_ms / 3000)
            if not await self.client.eval(_RENEW, 1, self.stream, GROUP, entry.entry_id, self.owner):
                return

    async def settle(self, entry: StreamEntry, action: str = "ack", payload: str = "") -> None:
        changed = await self.client.eval(
            _SETTLE, 2, self.stream, self.dead, GROUP, entry.entry_id, self.owner, action, payload
        )
        if not changed:
            raise RuntimeError("Queue entry ownership changed before settlement")
