"""게이트웨이 테스트 공용 픽스처 — 큐(BLPOP)와 임대 해시까지 흉내 내는 가짜 Redis.

실 Redis는 없다. 상위 conftest의 `FakeRedis`는 rpush 기록만 해서 폴링·회수를 볼 수 없다.
`test/` 아래에는 `__init__.py`를 둘 수 없어 테스트끼리 import가 안 되므로 여기 둔다.
"""

import pytest

from app.core.config import settings
from app.gateway import router as gateway_router

WORKER_KEY = "test-worker-key"  # 테스트 파일의 `_KEY`와 같은 값


class QueueRedis:
    def __init__(self) -> None:
        self.lists: dict[str, list[str]] = {}
        self.stored: dict[str, str] = {}
        self.hashes: dict[str, dict[str, str]] = {}

    def rpush(self, key: str, value: str) -> int:
        self.lists.setdefault(key, []).append(value)
        return len(self.lists[key])

    def lpush(self, key: str, value: str) -> int:
        self.lists.setdefault(key, []).insert(0, value)
        return len(self.lists[key])

    def blpop(self, keys, timeout=0):
        for key in keys:
            if self.lists.get(key):
                return key, self.lists[key].pop(0)
        return None

    def set(self, key: str, value: str, ex: int | None = None) -> bool:
        self.stored[key] = value
        return True

    def get(self, key: str) -> str | None:
        return self.stored.get(key)

    def hset(self, key: str, field: str, value: str) -> int:
        bucket = self.hashes.setdefault(key, {})
        added = 0 if field in bucket else 1
        bucket[field] = value
        return added

    def hget(self, key: str, field: str) -> str | None:
        return self.hashes.get(key, {}).get(field)

    def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    def hdel(self, key: str, field: str) -> int:
        return 1 if self.hashes.get(key, {}).pop(field, None) is not None else 0


@pytest.fixture
def redis_queue(monkeypatch):
    fake = QueueRedis()
    monkeypatch.setattr(gateway_router, "r", fake)
    monkeypatch.setattr(settings, "worker_api_key", WORKER_KEY)
    return fake


@pytest.fixture
def released(monkeypatch):
    """`chat_rag` 대기 해제 호출을 기록한다(실제 채팅 서비스 싱글턴은 만들지 않는다)."""
    from app.chat import service as chat_service_module

    tickets: list[str] = []

    class _Service:
        def release_pending(self, ticket: str) -> None:
            tickets.append(ticket)

    monkeypatch.setattr(chat_service_module, "get_chat_service", lambda: _Service())
    return tickets
