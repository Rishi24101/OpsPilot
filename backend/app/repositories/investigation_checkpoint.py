"""LangGraph checkpoint persistence on plain Redis 7 commands."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from collections.abc import AsyncIterator, Iterator, Sequence
from typing import Any, cast

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    WRITES_IDX_MAP,
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
    get_checkpoint_id,
    get_checkpoint_metadata,
)
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from redis import Redis


class RedisCheckpointSaver(BaseCheckpointSaver[str]):
    """Persist typed checkpoints without RedisJSON or RediSearch modules."""

    def __init__(self, client: Redis, *, ttl_seconds: int = 604800) -> None:
        super().__init__(serde=JsonPlusSerializer(pickle_fallback=False))
        self.client = client
        self.ttl_seconds = ttl_seconds

    @staticmethod
    def _scope(config: RunnableConfig) -> tuple[str, str]:
        configurable = config.get("configurable", {})
        thread_id = configurable.get("thread_id")
        if not isinstance(thread_id, str) or not thread_id:
            raise ValueError("A nonempty LangGraph thread_id is required.")
        namespace = configurable.get("checkpoint_ns", "")
        if not isinstance(namespace, str):
            raise ValueError("Invalid checkpoint namespace.")
        digest = hashlib.sha256(f"{thread_id}\0{namespace}".encode()).hexdigest()
        return thread_id, f"opspilot:checkpoint:{digest}"

    def _pack(self, value: Any) -> str:
        type_name, data = self.serde.dumps_typed(value)
        return json.dumps(
            [type_name, base64.b64encode(data).decode("ascii")], separators=(",", ":")
        )

    def _unpack(self, value: bytes | str) -> Any:
        type_name, data = json.loads(value)
        return self.serde.loads_typed((type_name, base64.b64decode(data)))

    def _tuple(self, config: RunnableConfig, checkpoint_id: str) -> CheckpointTuple | None:
        thread_id, prefix = self._scope(config)
        namespace = config.get("configurable", {}).get("checkpoint_ns", "")
        key = f"{prefix}:checkpoint:{checkpoint_id}"
        raw = cast(dict[bytes, bytes], self.client.hgetall(key))
        if not raw:
            return None
        checkpoint = self._unpack(raw[b"checkpoint"])
        metadata = self._unpack(raw[b"metadata"])
        parent_id = raw.get(b"parent_id", b"").decode() or None
        writes = []
        for value in cast(list[bytes], self.client.hvals(f"{key}:writes")):
            task_id, channel, encoded = json.loads(value)
            writes.append((task_id, channel, self._unpack(encoded)))
        found_config: RunnableConfig = {
            "configurable": {
                "thread_id": thread_id,
                "checkpoint_ns": namespace,
                "checkpoint_id": checkpoint_id,
            }
        }
        parent_config: RunnableConfig | None = (
            {
                "configurable": {
                    "thread_id": thread_id,
                    "checkpoint_ns": namespace,
                    "checkpoint_id": parent_id,
                }
            }
            if parent_id
            else None
        )
        return CheckpointTuple(found_config, checkpoint, metadata, parent_config, writes)

    def get_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        _, prefix = self._scope(config)
        checkpoint_id = get_checkpoint_id(config)
        if checkpoint_id is None:
            latest = cast(list[bytes], self.client.zrevrange(f"{prefix}:ids", 0, 0))
            if not latest:
                return None
            checkpoint_id = latest[0].decode()
        return self._tuple(config, checkpoint_id)

    def put(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        thread_id, prefix = self._scope(config)
        namespace = config.get("configurable", {}).get("checkpoint_ns", "")
        checkpoint_id = checkpoint["id"]
        key = f"{prefix}:checkpoint:{checkpoint_id}"
        parent_id = config.get("configurable", {}).get("checkpoint_id", "")
        self.client.hset(
            key,
            mapping={
                "checkpoint": self._pack(checkpoint),
                "metadata": self._pack(get_checkpoint_metadata(config, metadata)),
                "parent_id": parent_id,
            },
        )
        self.client.expire(key, self.ttl_seconds)
        self.client.zadd(f"{prefix}:ids", {checkpoint_id: 0})
        self.client.expire(f"{prefix}:ids", self.ttl_seconds)
        return {
            "configurable": {
                "thread_id": thread_id,
                "checkpoint_ns": namespace,
                "checkpoint_id": checkpoint_id,
            }
        }

    def put_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        _, prefix = self._scope(config)
        checkpoint_id = get_checkpoint_id(config)
        if checkpoint_id is None:
            raise ValueError("Checkpoint ID is required for pending writes.")
        key = f"{prefix}:checkpoint:{checkpoint_id}:writes"
        for index, (channel, value) in enumerate(writes):
            position = WRITES_IDX_MAP.get(channel, index)
            field = f"{task_id}:{position}"
            encoded = json.dumps([task_id, channel, self._pack(value)], separators=(",", ":"))
            if position < 0:
                self.client.hset(key, field, encoded)
            else:
                self.client.hsetnx(key, field, encoded)
        self.client.expire(key, self.ttl_seconds)

    def list(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> Iterator[CheckpointTuple]:
        if config is None:
            raise ValueError("Tenant-scoped thread config is required for checkpoint listing.")
        _, prefix = self._scope(config)
        before_id = get_checkpoint_id(before) if before else None
        count = 0
        for raw_id in cast(list[bytes], self.client.zrevrange(f"{prefix}:ids", 0, -1)):
            checkpoint_id = raw_id.decode()
            if before_id and checkpoint_id >= before_id:
                continue
            item = self._tuple(config, checkpoint_id)
            if item is None or (
                filter and any(item.metadata.get(key) != value for key, value in filter.items())
            ):
                continue
            yield item
            count += 1
            if limit is not None and count >= limit:
                break

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        return await asyncio.to_thread(self.get_tuple, config)

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        return await asyncio.to_thread(self.put, config, checkpoint, metadata, new_versions)

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        await asyncio.to_thread(self.put_writes, config, writes, task_id, task_path)

    async def alist(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        items = await asyncio.to_thread(
            lambda: list(self.list(config, filter=filter, before=before, limit=limit))
        )
        for item in items:
            yield item
