"""Async SQLAlchemy engines for the application role and isolated analytics_reader role."""
from __future__ import annotations

from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import get_settings

_app_engine: AsyncEngine | None = None
_analytics_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def get_app_engine() -> AsyncEngine:
    global _app_engine
    if _app_engine is None:
        settings = get_settings()
        _app_engine = create_async_engine(
            settings.database_url,
            pool_size=settings.db_pool_size,
            max_overflow=settings.db_max_overflow,
            pool_pre_ping=True,
        )
    return _app_engine


def get_analytics_engine() -> AsyncEngine:
    """Separate connection pool bound to least-privilege `analytics_reader` role."""
    global _analytics_engine
    if _analytics_engine is None:
        settings = get_settings()
        _analytics_engine = create_async_engine(
            settings.analytics_database_url,
            pool_size=5,
            max_overflow=5,
            pool_pre_ping=True,
        )
    return _analytics_engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    global _session_factory
    if _session_factory is None:
        _session_factory = async_sessionmaker(
            bind=get_app_engine(),
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )
    return _session_factory


async def get_db_session() -> AsyncIterator[AsyncSession]:
    factory = get_session_factory()
    async with factory() as session:
        yield session


async def close_engines() -> None:
    global _app_engine, _analytics_engine, _session_factory
    if _app_engine is not None:
        await _app_engine.dispose()
        _app_engine = None
    if _analytics_engine is not None:
        await _analytics_engine.dispose()
        _analytics_engine = None
    _session_factory = None

