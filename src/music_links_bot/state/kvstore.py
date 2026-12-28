from __future__ import annotations

import json
import logging
import os
from typing import Any

import httpx

from music_links_bot.core.constants import HTTP_USER_AGENT

LOGGER = logging.getLogger(__name__)
# /stats shows a top 10; a bounded map keeps every activity event O(1).
MAX_STATS_IDENTITIES = 200


def redis_credentials() -> tuple[str, str] | None:
    """Upstash REST URL and token (Vercel KV names work too), if both are set."""
    base_url = (
        os.getenv("UPSTASH_REDIS_REST_URL", "").strip()
        or os.getenv("KV_REST_API_URL", "").strip()
    )
    token = (
        os.getenv("UPSTASH_REDIS_REST_TOKEN", "").strip()
        or os.getenv("KV_REST_API_TOKEN", "").strip()
    )
    return (base_url, token) if base_url and token else None


class KVUnavailableError(RuntimeError):
    """Raised when an operation explicitly requires durable Redis storage."""


class KVStore:
    """Tiny async client for the Upstash Redis REST API.

    Vercel KV exposes the same protocol, so both UPSTASH_REDIS_REST_* and
    KV_REST_API_* credentials work. Cache-style methods fail softly; the
    ``*_required`` methods surface outages for durable workflows such as the
    publishing queue.
    """

    def __init__(self, base_url: str, token: str, *, timeout: float = 3.0) -> None:
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={
                "Authorization": f"Bearer {token}",
                "User-Agent": HTTP_USER_AGENT,
            },
            limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
            timeout=httpx.Timeout(timeout, connect=2.0),
        )

    @classmethod
    def from_env(cls) -> KVStore | None:
        credentials = redis_credentials()
        return cls(*credentials) if credentials else None

    async def aclose(self) -> None:
        await self._client.aclose()

    async def get(self, key: str) -> str | None:
        result = await self._command(["GET", key])
        return result if isinstance(result, str) else None

    async def get_required(self, key: str) -> str | None:
        result = await self._command_or_raise(["GET", key])
        if result is not None and not isinstance(result, str):
            raise KVUnavailableError("Redis returned an invalid value")
        return result

    async def ping(self) -> bool:
        return await self._command_or_raise(["PING"]) == "PONG"

    async def set(
        self,
        key: str,
        value: str,
        *,
        ttl_seconds: int | None = None,
        nx: bool = False,
    ) -> bool:
        command: list[str] = ["SET", key, value]
        if nx:
            command.append("NX")
        if ttl_seconds is not None:
            command += ["EX", str(ttl_seconds)]

        return await self._command(command) == "OK"

    async def set_required(
        self,
        key: str,
        value: str,
        *,
        ttl_seconds: int | None = None,
        nx: bool = False,
    ) -> bool:
        command: list[str] = ["SET", key, value]
        if nx:
            command.append("NX")
        if ttl_seconds is not None:
            command += ["EX", str(ttl_seconds)]
        result = await self._command_or_raise(command)
        return result == "OK"

    async def delete(self, key: str) -> None:
        await self._command(["DEL", key])

    async def reset_publication_settings(
        self, key: str, label_key: str, defaults: dict
    ) -> None:
        result = await self._command_or_raise(
            [
                "EVAL",
                "redis.call('set',KEYS[1],ARGV[1],'EX',315360000); redis.call('del',KEYS[2]); return 1",
                "2",
                key,
                label_key,
                json.dumps(defaults),
            ]
        )
        if result != 1:
            raise KVUnavailableError("Redis did not confirm settings reset")

    async def compare_set_required(
        self,
        key: str,
        expected: str | None,
        value: str,
        *,
        ttl_seconds: int,
        shared_patch: tuple[str, dict[str, str]] | None = None,
    ) -> bool:
        """Commit only if the exact value read by this worker is still current."""
        patch_script = ""
        if shared_patch:
            patch_script = (
                "local design=cjson.decode(redis.call('get',KEYS[2]) or '{}'); "
                "for k,v in pairs(cjson.decode(ARGV[5])) do design[k]=v end; "
                "redis.call('set',KEYS[2],cjson.encode(design),'EX',315360000); "
            )
        script = (
            "local old = redis.call('get', KEYS[1]); "
            "if (ARGV[1] == 'missing' and not old) or "
            "(ARGV[1] == 'value' and old == ARGV[2]) then "
            + patch_script
            + "redis.call('set', KEYS[1], ARGV[3], 'EX', ARGV[4]); return 1 "
            "else return 0 end"
        )
        result = await self._command_or_raise(
            [
                "EVAL",
                script,
                "2" if shared_patch else "1",
                key,
                *([shared_patch[0]] if shared_patch else []),
                "missing" if expected is None else "value",
                expected or "",
                value,
                str(ttl_seconds),
                *([json.dumps(shared_patch[1])] if shared_patch else []),
            ]
        )
        if result not in (0, 1):
            raise KVUnavailableError("Redis did not confirm compare-and-set")
        return result == 1

    async def index_expiring_key_required(
        self, key: str, member: str, *, now: int, expires_at: int, ttl_seconds: int
    ) -> None:
        """Add ``member`` to a JSON ``{name: expiry}`` index in one round trip.

        Same stored format as a read-modify-write in Python, but expired names
        are pruned and the new one recorded atomically inside Redis.
        """
        script = (
            "local raw = redis.call('get', KEYS[1]); "
            "local ok, old = pcall(cjson.decode, raw or '{}'); "
            "if not ok or type(old) ~= 'table' then old = {} end; "
            "local now = tonumber(ARGV[2]); local fresh = {}; "
            "for name, expiry in pairs(old) do "
            "if type(name) == 'string' and type(expiry) == 'number' "
            "and expiry > now then fresh[name] = expiry end end; "
            "fresh[ARGV[1]] = tonumber(ARGV[3]); "
            "redis.call('set', KEYS[1], cjson.encode(fresh), 'EX', ARGV[4]); "
            "return 1"
        )
        result = await self._command_or_raise(
            [
                "EVAL",
                script,
                "1",
                key,
                member,
                str(now),
                str(expires_at),
                str(ttl_seconds),
            ]
        )
        if result != 1:
            raise KVUnavailableError("Redis did not confirm the index update")

    async def delete_required(self, key: str) -> None:
        result = await self._command_or_raise(["DEL", key])
        if not isinstance(result, int) or result < 0:
            raise KVUnavailableError("Redis did not confirm the deletion")

    async def delete_if_value(self, key: str, expected_value: str) -> bool:
        """Release a lease only when it is still owned by ``expected_value``.

        A plain ``DEL`` can remove a newer owner's lock when the original lease
        expired while work was still running. The tiny Lua script keeps lock
        release atomic on Redis and makes delayed serverless invocations safe.
        """
        script = (
            "if redis.call('get', KEYS[1]) == ARGV[1] then "
            "return redis.call('del', KEYS[1]) else return 0 end"
        )
        result = await self._command(["EVAL", script, "1", key, expected_value])
        return result == 1

    async def increment_window(self, key: str, *, ttl_seconds: int) -> int | None:
        """Atomically increment a fixed-window counter and set its first TTL."""
        script = (
            "local n = redis.call('incr', KEYS[1]); "
            "if n == 1 then redis.call('expire', KEYS[1], ARGV[1]) end; "
            "return n"
        )
        result = await self._command(["EVAL", script, "1", key, str(ttl_seconds)])
        return result if isinstance(result, int) else None

    async def record_ranked_event(self, key, event_key, label, *, ttl_seconds):
        """Deduplicate delivery feedback and increment its aggregate atomically."""
        script = (
            "if not redis.call('set', KEYS[2], '1', 'EX', ARGV[2], 'NX') then return 0 end; "
            "redis.call('zincrby', KEYS[1], 1, ARGV[1]); "
            "redis.call('expire', KEYS[1], ARGV[2]); "
            "redis.call('zremrangebyrank', KEYS[1], 0, -514); return 1"
        )
        return await self._command(
            ["EVAL", script, "2", key, event_key, label, str(ttl_seconds)]
        )

    async def record_activity_event(self, key, event_id, delta):
        """Count an event once across instances without merging local snapshots."""
        import hashlib

        event_key = "stats-event:v1:" + hashlib.sha256(event_id.encode()).hexdigest()
        script = (
            "if redis.call('exists', KEYS[2]) == 1 then return 0 end; "
            "local raw = redis.call('get', KEYS[1]); "
            "local stats = raw and cjson.decode(raw) or {}; "
            "local delta = cjson.decode(ARGV[1]); "
            "for key, value in pairs(delta) do "
            "if type(value) == 'number' then stats[key] = (tonumber(stats[key]) or 0) + value "
            "elseif key == 'users' or key == 'chats' then "
            "if type(stats[key]) ~= 'table' then stats[key] = {} end; "
            "for id, entry in pairs(value) do "
            "local old = stats[key][id] or {}; "
            "entry.count = (tonumber(old.count) or 0) + (tonumber(entry.count) or 0); "
            "stats[key][id] = entry end end end; "
            # Keep only the most active users/chats (plus the ones in this
            # event) so the blob, and this script's cost, stop growing.
            "local cap = tonumber(ARGV[3]); "
            "for _, name in ipairs({'users', 'chats'}) do "
            "local map = stats[name]; "
            "if type(map) == 'table' then "
            "local list = {}; "
            "for id, entry in pairs(map) do "
            "list[#list + 1] = {id, type(entry) == 'table' "
            "and tonumber(entry.count) or 0} end; "
            "if #list > cap then "
            "table.sort(list, function(a, b) return a[2] > b[2] end); "
            "local touched = type(delta[name]) == 'table' and delta[name] or {}; "
            "local kept = {}; "
            "for i, item in ipairs(list) do "
            "if i <= cap or touched[item[1]] ~= nil then "
            "kept[item[1]] = map[item[1]] end end; "
            "stats[name] = kept end end end; "
            "redis.call('set', KEYS[1], cjson.encode(stats)); "
            "redis.call('set', KEYS[2], '1', 'EX', ARGV[2]); return 1"
        )
        return await self._command_or_raise(
            [
                "EVAL",
                script,
                "2",
                key,
                event_key,
                json.dumps(delta),
                str(7 * 86400),
                str(MAX_STATS_IDENTITIES),
            ]
        )

    async def ranked_events(self, key, *, limit=5):
        result = await self._command(
            ["ZREVRANGE", key, "0", str(limit - 1), "WITHSCORES"]
        )
        if not isinstance(result, list):
            return []
        entries = []
        for index in range(0, len(result) - 1, 2):
            try:
                entries.append((str(result[index]), int(float(result[index + 1]))))
            except (TypeError, ValueError):
                continue
        return entries

    async def mget(self, keys: list[str]) -> list[str | None]:
        if not keys:
            return []

        result = await self._command(["MGET", *keys])
        if not isinstance(result, list):
            return [None] * len(keys)

        return [value if isinstance(value, str) else None for value in result]

    async def mget_json(self, keys: list[str]) -> list[Any | None]:
        """Read several JSON values with one Redis round trip.

        Invalid or absent values remain isolated to their own slot so a stale
        session cannot prevent the remaining keys from being restored.
        """
        values = await self.mget(keys)
        decoded: list[Any | None] = []
        for value in values:
            if value is None:
                decoded.append(None)
                continue
            try:
                decoded.append(json.loads(value))
            except ValueError:
                decoded.append(None)
        return decoded

    async def mget_required(self, keys: list[str]) -> list[str | None]:
        """Read raw values in one round trip, surfacing outages and bad replies."""
        if not keys:
            return []
        values = await self._command_or_raise(["MGET", *keys])
        if not isinstance(values, list) or len(values) != len(keys):
            raise KVUnavailableError("Redis returned an invalid batch")
        if any(value is not None and not isinstance(value, str) for value in values):
            raise KVUnavailableError("Redis returned an invalid value")
        return values

    async def mget_json_required(self, keys: list[str]) -> list[Any | None]:
        if not keys:
            return []
        values = await self._command_or_raise(["MGET", *keys])
        if not isinstance(values, list) or len(values) != len(keys):
            raise KVUnavailableError("Redis returned an invalid batch")
        try:
            return [
                json.loads(value) if value is not None else None for value in values
            ]
        except (ValueError, TypeError) as exc:
            raise KVUnavailableError("Redis contains invalid JSON") from exc

    async def get_json(self, key: str) -> Any | None:
        raw_value = await self.get(key)
        if raw_value is None:
            return None

        try:
            return json.loads(raw_value)
        except ValueError:
            return None

    async def get_json_required(self, key: str) -> Any | None:
        """Read durable state without disguising an outage as a cache miss."""
        raw_value = await self._command_or_raise(["GET", key])
        if raw_value is None:
            return None
        if not isinstance(raw_value, str):
            raise KVUnavailableError("Redis returned an invalid value")
        try:
            return json.loads(raw_value)
        except ValueError as exc:
            raise KVUnavailableError("Redis contains invalid JSON") from exc

    async def set_json(
        self,
        key: str,
        value: Any,
        *,
        ttl_seconds: int | None = None,
    ) -> bool:
        return await self.set(
            key,
            json.dumps(value, ensure_ascii=False),
            ttl_seconds=ttl_seconds,
        )

    async def set_json_required(
        self,
        key: str,
        value: Any,
        *,
        ttl_seconds: int | None = None,
    ) -> None:
        command = ["SET", key, json.dumps(value, ensure_ascii=False)]
        if ttl_seconds is not None:
            command += ["EX", str(ttl_seconds)]
        if await self._command_or_raise(command) != "OK":
            raise KVUnavailableError("Redis did not confirm the write")

    async def _command(self, command: list[str]) -> Any | None:
        try:
            from music_links_bot.state.user_state import guard_command

            response = await self._client.post("/", json=guard_command(self, command))
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError):
            LOGGER.debug("KV command failed: %s", command[0], exc_info=True)
            return None

        if isinstance(payload, dict):
            if "USER_STATE_CHANGED" in str(payload.get("error", "")):
                raise KVUnavailableError("User data was deleted during this request")
            return payload.get("result")

        return None

    async def _command_or_raise(self, command: list[str]) -> Any | None:
        try:
            from music_links_bot.state.user_state import guard_command

            response = await self._client.post("/", json=guard_command(self, command))
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            LOGGER.warning("Required KV command failed: %s", command[0])
            raise KVUnavailableError("Redis is unavailable") from exc

        if not isinstance(payload, dict) or "result" not in payload:
            raise KVUnavailableError("Redis returned an invalid response")
        return payload["result"]

    async def scan_keys_required(self, pattern: str):
        cursor = "0"
        while True:
            result = await self._command_or_raise(
                ["SCAN", cursor, "MATCH", pattern, "COUNT", "100"]
            )
            if (
                not isinstance(result, list)
                or len(result) != 2
                or not isinstance(result[1], list)
            ):
                raise KVUnavailableError("Redis returned an invalid key scan")
            cursor = str(result[0])
            keys = [key for key in result[1] if isinstance(key, str)]
            if keys:
                yield keys
            if cursor == "0":
                break

    async def delete_many_required(self, keys):
        for offset in range(0, len(keys), 100):
            result = await self._command_or_raise(["DEL", *keys[offset : offset + 100]])
            if not isinstance(result, int) or result < 0:
                raise KVUnavailableError("Redis did not confirm batch deletion")
