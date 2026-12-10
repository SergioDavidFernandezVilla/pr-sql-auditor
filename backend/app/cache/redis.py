"""Versioned cache and ephemeral review events."""

import json
from dataclasses import dataclass
from hashlib import sha256

from redis.asyncio import Redis


def guideline_key(material: str) -> str:
    return f"auditor:guidelines:v1:{sha256(material.encode()).hexdigest()}"


@dataclass
class RunEvents:
    client: Redis

    @staticmethod
    def channel(thread_id: str) -> str:
        return f"auditor:runs:v1:{thread_id}"

    async def publish(self, thread_id: str) -> None:
        await self.client.publish(self.channel(thread_id), "changed")

    async def cached(self, key: str) -> list[dict[str, str]] | None:
        raw = await self.client.get(key)
        if raw is None:
            return None
        value: list[dict[str, str]] = json.loads(raw)
        return value

    async def put(self, key: str, rules: list[dict[str, str]]) -> None:
        await self.client.set(key, json.dumps(rules), ex=300)
