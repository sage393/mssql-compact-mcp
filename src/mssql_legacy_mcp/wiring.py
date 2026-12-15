"""Shared service wiring for the HTTP and stdio entrypoints."""

from __future__ import annotations

from collections.abc import Callable

from .core.config import Settings
from .core.connection_manager import ConnectionManager
from .repositories.sqlserver_repository import SqlServerRepository
from .services.db_explorer_service import DbExplorerService


def build_service(
    settings: Settings,
    *,
    settings_factory: Callable[[], Settings] | None = None,
) -> tuple[ConnectionManager, DbExplorerService]:
    """Create the connection manager and explorer service for both transports."""

    repository = SqlServerRepository()
    manager = ConnectionManager(
        settings=settings,
        repository=repository,
        settings_factory=settings_factory,
    )
    service = DbExplorerService(manager=manager, repository=repository, settings=settings)
    return manager, service
