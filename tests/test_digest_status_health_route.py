import asyncio

import httpx

from src import main


def _get(path: str) -> httpx.Response:
    async def request() -> httpx.Response:
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            return await client.get(path)

    return asyncio.run(request())


def test_digest_status_health_is_public_and_healthy() -> None:
    response = _get("/digest-status/health")

    assert response.status_code == 200
    assert response.json()["status"] == "healthy"


def test_digest_status_task_lookup_still_requires_api_key() -> None:
    response = _get("/digest-status/some-task-id")

    assert response.status_code == 403
