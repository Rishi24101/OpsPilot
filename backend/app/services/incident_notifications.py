"""Pluggable incident event publication contract."""

import json
from typing import Any, Protocol
from uuid import UUID

from redis import Redis


class NotificationProvider(Protocol):
    def publish(self, organization_id: UUID, payload: dict[str, Any]) -> None: ...


class RedisNotificationProvider:
    def __init__(self, client: Redis) -> None:
        self.client = client

    def publish(self, organization_id: UUID, payload: dict[str, Any]) -> None:
        self.client.publish(
            f"opspilot:incidents:{organization_id}", json.dumps(payload, sort_keys=True)
        )
