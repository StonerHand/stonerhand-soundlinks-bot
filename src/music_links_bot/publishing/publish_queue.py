"""Legacy storage kept only for data erasure and rollback. No delivery worker."""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections.abc import Callable
from typing import Any

from music_links_bot.state.kvstore import KVStore, KVUnavailableError

LOGGER = logging.getLogger(__name__)

QUEUE_KV_KEY = "queue:v1"
QUEUE_TICK_KV_KEY = "queue:last-tick:v1"
QUEUE_TICK_STARTED_KV_KEY = "queue:tick-start:v1"
QUEUE_LOCK_KEY = "queue:lock"
QUEUE_LOCK_TTL_SECONDS = 30
QUEUE_MEMORY_KEY = "publish_queue"
QUEUE_MEMORY_LOCK_KEY = "publish_queue_lock"
MAX_QUEUE_JOBS = 50
MAX_JOB_ATTEMPTS = 3
RETRY_BACKOFF_SECONDS = (120, 600, 1800)
PROCESSING_LEASE_SECONDS = 90
MAX_JOBS_PER_TICK = 12
JOB_PENDING = "pending"
JOB_PROCESSING = "processing"
JOB_DELIVERING = "delivering"
JOB_UNCERTAIN = "uncertain"


class QueueBusyError(RuntimeError):
    """Raised when a concurrent queue mutation still owns the Redis lease."""


class QueueFullError(QueueBusyError):
    """Raised instead of silently evicting an existing scheduled post."""


class QueueStorageError(RuntimeError):
    """Raised when a durable queue read or write cannot be confirmed."""


async def _acquire_lock(
    kv: KVStore, *, tries: int = 6, delay: float = 0.15
) -> str | None:
    owner = secrets.token_hex(12)
    setter = getattr(kv, "set_required", None)
    if setter is None:
        setter = kv.set
    for attempt in range(tries):
        if await setter(
            QUEUE_LOCK_KEY,
            owner,
            ttl_seconds=QUEUE_LOCK_TTL_SECONDS,
            nx=True,
        ):
            return owner
        if attempt < tries - 1:
            await asyncio.sleep(delay)
    return None


async def _release_lock(kv: KVStore, owner: str) -> None:
    await kv.delete_if_value(QUEUE_LOCK_KEY, owner)


def _normalize_job(job: dict) -> dict | None:
    if not job.get("id"):
        return None
    normalized = dict(job)
    normalized.setdefault("status", JOB_PENDING)
    for field in ("publish_at", "scheduled_for", "lease_until", "attempts"):
        if field != "publish_at" and field not in normalized:
            continue
        try:
            number = int(normalized.get(field))
            if number < 0 or (
                field in {"publish_at", "scheduled_for"}
                and not 0 < number < 253402214400
            ):
                raise ValueError
            normalized[field] = number
        except (ValueError, TypeError, OverflowError):
            normalized[field] = 0
            normalized["status"] = JOB_UNCERTAIN
            normalized["last_failure"] = "invalid_schedule"
    if normalized["status"] not in (
        JOB_PENDING,
        JOB_PROCESSING,
        JOB_DELIVERING,
        JOB_UNCERTAIN,
    ):
        normalized["status"] = JOB_UNCERTAIN
    if normalized["status"] == JOB_PENDING:
        normalized.pop("lease_owner", None)
        normalized.pop("lease_until", None)
        normalized.pop("delivery_started_at", None)
        normalized.pop("uncertain_at", None)
    return normalized


def _sort_jobs(jobs: list[dict]) -> list[dict]:
    return sorted(
        (valid for item in jobs if (valid := _normalize_job(item))),
        key=lambda item: item["publish_at"],
    )


def _draft_chat_id(job: dict) -> int | None:
    draft = job.get("draft")
    if not isinstance(draft, dict):
        return None
    try:
        return int(draft.get("chat_id"))
    except (TypeError, ValueError):
        return None


async def _locked_mutate(
    context,
    mutate: Callable[[list[dict]], tuple[Any, list[dict]]],
):
    """Atomically perform a queue load→modify→save cycle.

    Redis-backed instances use a cross-instance lease. Local/polling setups use
    an asyncio lock so concurrent callbacks cannot clobber the in-memory list.
    """
    kv: KVStore | None = context.application.bot_data.get("kv_store")
    if kv is None:
        lock = context.application.bot_data.get(QUEUE_MEMORY_LOCK_KEY)
        if lock is None:
            lock = asyncio.Lock()
            context.application.bot_data[QUEUE_MEMORY_LOCK_KEY] = lock
        async with lock:
            jobs = await load_jobs(context)
            result, new_jobs = mutate(jobs)
            await save_jobs(context, new_jobs)
            return result

    try:
        lock_owner = await _acquire_lock(kv)
    except KVUnavailableError as exc:
        raise QueueStorageError("publish queue storage is unavailable") from exc
    if lock_owner is None:
        raise QueueBusyError("publish queue is busy")
    try:
        jobs = await load_jobs(context)
        result, new_jobs = mutate(jobs)
        if new_jobs != jobs:
            await save_jobs(context, new_jobs)
        return result
    finally:
        await _release_lock(kv, lock_owner)


async def load_jobs(context) -> list[dict]:
    """Load normalized queue jobs from Redis or the local fallback."""
    kv: KVStore | None = context.application.bot_data.get("kv_store")
    if kv is not None:
        try:
            required_get = getattr(kv, "get_json_required", None)
            jobs = (
                await required_get(QUEUE_KV_KEY)
                if required_get is not None
                else await kv.get_json(QUEUE_KV_KEY)
            )
        except KVUnavailableError as exc:
            raise QueueStorageError("could not read the publish queue") from exc
        if isinstance(jobs, list):
            cleaned = [
                normalized
                for job in jobs
                if isinstance(job, dict)
                if (normalized := _normalize_job(job)) is not None
            ]
            context.application.bot_data[QUEUE_MEMORY_KEY] = cleaned
            return cleaned
        if jobs is None:
            context.application.bot_data[QUEUE_MEMORY_KEY] = []
            return []
        if jobs is not None:
            raise QueueStorageError("publish queue data is malformed")

    jobs = context.application.bot_data.get(QUEUE_MEMORY_KEY) or []
    return [
        normalized
        for job in jobs
        if isinstance(job, dict)
        if (normalized := _normalize_job(job)) is not None
    ]


async def save_jobs(context, jobs: list[dict]) -> None:
    normalized = [job for job in (_normalize_job(item) for item in jobs) if job]
    kv: KVStore | None = context.application.bot_data.get("kv_store")
    if kv is not None:
        try:
            required_set = getattr(kv, "set_json_required", None)
            if required_set is not None:
                await required_set(QUEUE_KV_KEY, normalized)
            elif not await kv.set_json(QUEUE_KV_KEY, normalized):
                raise KVUnavailableError("Redis did not confirm the write")
        except KVUnavailableError as exc:
            raise QueueStorageError("could not save the publish queue") from exc
    context.application.bot_data[QUEUE_MEMORY_KEY] = normalized


async def remove_user_jobs(context, user_id: int) -> int:
    """Delete scheduled drafts created in the user's private chat."""

    def mutate(jobs: list[dict]):
        if any(
            job.get("status") in {JOB_PROCESSING, JOB_DELIVERING}
            and _draft_chat_id(job) == user_id
            for job in jobs
        ):
            # Never report an already-running publication as deleted. The
            # privacy flow can retry once delivery reaches a durable state.
            raise QueueBusyError("A user publication is already being sent")
        remaining: list[dict] = []
        removed = 0
        for job in jobs:
            if _draft_chat_id(job) == user_id:
                removed += 1
            else:
                remaining.append(job)
        return removed, remaining

    return await _locked_mutate(context, mutate)
