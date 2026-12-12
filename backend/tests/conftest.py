"""Shared pytest fixtures for Evidence OS backend test suite."""
from __future__ import annotations

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.db.session import close_engines, get_session_factory
from app.inference.ollama_gateway import get_ollama_gateway
from app.main import app


@pytest_asyncio.fixture(scope="function", autouse=True)
async def _reset_async_pools():
    """Ensure SQLAlchemy async pools bind cleanly to each test event loop."""
    await close_engines()
    yield
    await get_ollama_gateway().close()
    await close_engines()


@pytest_asyncio.fixture
async def db_session():
    factory = get_session_factory()
    async with factory() as session:
        yield session


@pytest_asyncio.fixture
async def api_client():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client

