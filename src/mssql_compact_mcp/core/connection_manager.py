"""Connection profile resolution, caching, and hot reload support."""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from dotenv import dotenv_values
from pydantic import ValidationError

from ..repositories.sqlserver_repository import SqlServerRepository
from .config import DEFAULT_ENV_FILE, Settings
from .errors import (
    ConnectionNotFoundError,
    ProfileConfigurationError,
)
from .models import (
    DEFAULT_PORT,
    DEFAULT_TDS_VERSION,
    ConnectionMode,
    ConnectionProfileConfig,
    ConnectionsDocument,
    ConnectionSummary,
    ProfileStatus,
    ResetReport,
    ResolvedConnection,
    validate_tds_version,
)

_ENV_VAR_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_ALLOWED_URL_SCHEMES = frozenset({"mssql", "mssql+pymssql"})
logger = logging.getLogger(__name__)


def _format_validation_error(error: ValidationError) -> str:
    """Format a Pydantic error without including sensitive input values."""

    messages: list[str] = []
    for item in error.errors(include_input=False, include_url=False):
        location = ".".join(str(part) for part in item["loc"])
        message = str(item["msg"])
        messages.append(f"{location}: {message}" if location else message)
    return "; ".join(messages)


def _parse_boolean(value: object, profile_name: str, field_name: str) -> bool:
    if isinstance(value, bool):
        return value

    normalized = str(value).strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False

    raise ProfileConfigurationError(
        f"Connection profile '{profile_name}' has an invalid boolean value for '{field_name}'."
    )


class ConnectionManager:
    """Load connection profiles and resolve environment variables on demand.

    Profiles are read from ``connections.json``. Environment placeholders using
    the ``${VAR_NAME}`` syntax are resolved from the process environment with
    values from ``.env`` used as fallbacks.
    """

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        repository: SqlServerRepository | None = None,
        settings_factory: Callable[[], Settings] | None = None,
        env_file: Path | None = None,
    ) -> None:
        if settings_factory is not None:
            self._settings_factory = settings_factory
        elif settings is not None:
            self._settings_factory = lambda: settings
        else:
            self._settings_factory = Settings
        self._settings = settings if settings is not None else self._settings_factory()
        self._repository = repository or SqlServerRepository()
        self._env_file = env_file or DEFAULT_ENV_FILE

        self._lock = threading.RLock()
        self._env: dict[str, str] = {}
        self._raw_profiles: dict[str, Any] = {}
        self._resolved_profiles: dict[str, ResolvedConnection] = {}
        self._profile_errors: dict[str, str] = {}
        self._config_errors: list[str] = []

        self._reload_env()
        self._load_profiles()

    @property
    def settings(self) -> Settings:
        return self._settings

    @property
    def repository(self) -> SqlServerRepository:
        return self._repository

    def list_connections(self) -> list[ConnectionSummary]:
        """Return credential-free summaries for every valid profile."""

        with self._lock:
            return [
                ConnectionSummary.from_resolved(profile)
                for profile in self._resolved_profiles.values()
            ]

    def get_profile(self, connection_name: str) -> ResolvedConnection:
        """Return a fully resolved profile or raise a domain error."""

        with self._lock:
            profile = self._resolved_profiles.get(connection_name)
            if profile is not None:
                return profile

            known_error = self._profile_errors.get(connection_name)
            if known_error is not None:
                logger.warning(
                    "Connection profile '%s' is invalid: %s", connection_name, known_error
                )
                raise ProfileConfigurationError(known_error)

            raw_profile = self._raw_profiles.get(connection_name)
            if raw_profile is not None:
                try:
                    interpolated = self._interpolate_payload(connection_name, raw_profile)
                    config = ConnectionProfileConfig.model_validate(interpolated)
                    profile = self._resolve_profile(connection_name, config)
                except (ProfileConfigurationError, ValidationError) as exc:
                    message = (
                        _format_validation_error(exc)
                        if isinstance(exc, ValidationError)
                        else str(exc)
                    )
                    self._profile_errors[connection_name] = message
                    logger.warning(
                        "Connection profile '%s' is invalid: %s", connection_name, message
                    )
                    raise ProfileConfigurationError(message) from exc
                self._resolved_profiles[connection_name] = profile
                return profile

            message = f"Connection profile '{connection_name}' is not configured."
            if self._config_errors:
                message = f"{message} Configuration error: {self._config_errors[0]}"
            raise ConnectionNotFoundError(message)

    def reset_all(self) -> ResetReport:
        """Close active connections and reload ``.env`` and ``connections.json``."""

        with self._lock:
            closed_connections = self._repository.close_all()

            self._raw_profiles.clear()
            self._resolved_profiles.clear()
            self._profile_errors.clear()
            self._config_errors.clear()

            errors: list[str] = []
            try:
                self._settings = self._settings_factory()
            except Exception as exc:  # pragma: no cover - defensive
                errors.append(f"Could not reload application settings: {exc}")

            try:
                self._reload_env()
            except Exception as exc:  # pragma: no cover - defensive
                errors.append(str(exc))

            self._load_profiles()
            errors.extend(self._config_errors)

            statuses = [self._build_status(profile_name) for profile_name in self._raw_profiles]

            logger.info(
                "Reloaded configuration from %s: %d profiles, %d profile errors",
                self._settings.db_config_path,
                len(statuses),
                sum(1 for status in statuses if status.status == "error"),
            )
            logger.debug("Closed %d cached connections", closed_connections)

            return ResetReport(
                reloaded_at=datetime.now(UTC),
                config_path=str(self._settings.db_config_path),
                closed_connections=closed_connections,
                connections=statuses,
                errors=errors,
            )

    def _reload_env(self) -> None:
        env_from_file: dict[str, str] = {}
        if self._env_file.is_file():
            values = dotenv_values(self._env_file)
            env_from_file = {key: value for key, value in values.items() if value is not None}
        self._env = {**env_from_file, **os.environ}

    def _load_profiles(self) -> None:
        self._raw_profiles = {}
        self._resolved_profiles = {}
        self._profile_errors = {}
        self._config_errors = []

        path = self._settings.db_config_path
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            message = f"Configuration file not found: {path}"
            self._config_errors.append(message)
            logger.error(message)
            return
        except OSError as exc:
            message = f"Could not read configuration file {path}: {exc}"
            self._config_errors.append(message)
            logger.error(message)
            return
        except json.JSONDecodeError as exc:
            message = f"Invalid JSON in {path} at line {exc.lineno}, column {exc.colno}: {exc.msg}"
            self._config_errors.append(message)
            logger.error(message)
            return

        try:
            document = ConnectionsDocument.model_validate(payload)
        except ValidationError as exc:
            message = f"Invalid configuration in {path}: {_format_validation_error(exc)}"
            self._config_errors.append(message)
            logger.error(message)
            return

        self._raw_profiles = document.connections
        for profile_name, payload in self._raw_profiles.items():
            try:
                interpolated = self._interpolate_payload(profile_name, payload)
                config = ConnectionProfileConfig.model_validate(interpolated)
                self._resolved_profiles[profile_name] = self._resolve_profile(profile_name, config)
            except (ProfileConfigurationError, ValidationError) as exc:
                message = (
                    _format_validation_error(exc) if isinstance(exc, ValidationError) else str(exc)
                )
                self._profile_errors[profile_name] = message
                logger.warning("Connection profile '%s' is invalid: %s", profile_name, message)

    def _resolve_profile(
        self, profile_name: str, config: ConnectionProfileConfig
    ) -> ResolvedConnection:
        explicit_identity = any(
            value is not None
            for value in (
                config.host,
                config.port,
                config.database,
                config.user,
                config.password,
            )
        )

        if config.url is None and not explicit_identity:
            raise ProfileConfigurationError(
                f"Connection profile '{profile_name}' must define either a 'url' "
                "or individual connection fields."
            )

        url_values: dict[str, Any] = {}
        if config.url is not None:
            resolved_url = config.url.strip()
            if not resolved_url:
                raise ProfileConfigurationError(
                    f"Connection profile '{profile_name}' has an empty 'url'."
                )
            url_values = self._parse_url(profile_name, resolved_url)

        mode: ConnectionMode = (
            "url" if config.url is not None and not explicit_identity else "fields"
        )

        host = config.host
        if host is None:
            host = url_values.get("host")

        database = config.database
        if database is None:
            database = url_values.get("database")

        user = config.user
        if user is None:
            user = url_values.get("user")

        password = config.password
        if password is None:
            password = url_values.get("password")

        host_value = host.strip() if isinstance(host, str) else host
        database_value = database.strip() if isinstance(database, str) else database
        user_value = user.strip() if isinstance(user, str) else user

        missing_fields: list[str] = []
        if not host_value:
            missing_fields.append("host")
        if not database_value:
            missing_fields.append("database")
        if not user_value:
            missing_fields.append("user")
        if not password:
            missing_fields.append("password")
        if missing_fields:
            raise ProfileConfigurationError(
                f"Connection profile '{profile_name}' is missing required fields: "
                f"{', '.join(missing_fields)}."
            )

        port = config.port if config.port is not None else url_values.get("port")
        port = int(port) if port is not None else DEFAULT_PORT
        if not 1 <= port <= 65535:
            raise ProfileConfigurationError(
                f"Connection profile '{profile_name}' has an invalid port: {port}."
            )

        tds_version = config.tds_version
        if tds_version is None:
            tds_version = url_values.get("tds_version")
        tds_version = tds_version or DEFAULT_TDS_VERSION
        try:
            validate_tds_version(str(tds_version))
        except ValueError as exc:
            raise ProfileConfigurationError(f"Connection profile '{profile_name}': {exc}") from exc

        encryption = config.encryption
        if encryption is None:
            encryption = url_values.get("encryption")
        if isinstance(encryption, str):
            encryption = encryption.strip().lower() or None

        charset = config.charset
        if charset is None:
            charset = url_values.get("charset")

        readonly = config.readonly
        if readonly is None:
            readonly = url_values.get("readonly")
        if readonly is None:
            readonly = True

        read_only_intent = config.read_only_intent
        if read_only_intent is None:
            read_only_intent = url_values.get("read_only_intent")
        if read_only_intent is None:
            read_only_intent = False

        login_timeout = config.login_timeout
        if login_timeout is None:
            login_timeout = url_values.get("login_timeout")
        if login_timeout is None:
            login_timeout = self._settings.default_login_timeout

        query_timeout = config.query_timeout
        if query_timeout is None:
            query_timeout = url_values.get("query_timeout")
        if query_timeout is None:
            query_timeout = self._settings.default_query_timeout

        try:
            return ResolvedConnection(
                name=profile_name,
                mode=mode,
                host=host_value,
                port=port,
                database=database_value,
                user=user_value,
                password=password,
                tds_version=str(tds_version),
                encryption=encryption,
                readonly=readonly,
                read_only_intent=read_only_intent,
                login_timeout=int(login_timeout),
                query_timeout=int(query_timeout),
                charset=charset or "UTF-8",
            )
        except ValidationError as exc:
            raise ProfileConfigurationError(
                f"Connection profile '{profile_name}' is invalid: {_format_validation_error(exc)}"
            ) from exc

    def _parse_url(self, profile_name: str, url: str) -> dict[str, Any]:
        parsed = urlparse(url)
        if parsed.scheme.lower() not in _ALLOWED_URL_SCHEMES:
            raise ProfileConfigurationError(
                f"Connection profile '{profile_name}' uses unsupported URL scheme "
                f"'{parsed.scheme}'. Expected 'mssql://'."
            )

        try:
            hostname = parsed.hostname
            port = parsed.port
        except ValueError as exc:
            raise ProfileConfigurationError(
                f"Connection profile '{profile_name}' has an invalid URL: {exc}"
            ) from exc

        if not hostname:
            raise ProfileConfigurationError(
                f"Connection profile '{profile_name}' URL is missing a host."
            )

        query = parse_qs(parsed.query, keep_blank_values=True)
        values: dict[str, Any] = {
            "host": hostname,
            "port": port,
            "database": unquote(parsed.path.lstrip("/")) or None,
            "user": unquote(parsed.username) if parsed.username else None,
            "password": unquote(parsed.password) if parsed.password else None,
        }

        tds_version = self._query_value(query, "tds_version")
        if tds_version is not None:
            values["tds_version"] = tds_version

        encryption = self._query_value(query, "encryption")
        if encryption is not None:
            values["encryption"] = encryption

        charset = self._query_value(query, "charset")
        if charset is not None:
            values["charset"] = charset

        readonly = self._query_value(query, "readonly")
        if readonly is not None:
            values["readonly"] = _parse_boolean(readonly, profile_name, "readonly")

        read_only_intent = self._query_value(query, "read_only_intent")
        if read_only_intent is not None:
            values["read_only_intent"] = _parse_boolean(
                read_only_intent, profile_name, "read_only_intent"
            )

        login_timeout = self._query_value(query, "login_timeout")
        if login_timeout is not None:
            values["login_timeout"] = self._parse_positive_int(
                profile_name, "login_timeout", login_timeout
            )

        query_timeout = self._query_value(query, "query_timeout")
        if query_timeout is None:
            query_timeout = self._query_value(query, "timeout")
        if query_timeout is not None:
            values["query_timeout"] = self._parse_positive_int(
                profile_name, "query_timeout", query_timeout
            )

        return values

    @staticmethod
    def _query_value(query: dict[str, list[str]], key: str) -> str | None:
        values = query.get(key)
        return values[-1] if values else None

    @staticmethod
    def _parse_positive_int(profile_name: str, field_name: str, value: str) -> int:
        try:
            parsed = int(value)
        except (TypeError, ValueError) as exc:
            raise ProfileConfigurationError(
                f"Connection profile '{profile_name}' has an invalid value for '{field_name}'."
            ) from exc
        if parsed < 1:
            raise ProfileConfigurationError(
                f"Connection profile '{profile_name}' requires '{field_name}' to be "
                "a positive integer."
            )
        return parsed

    def _interpolate_payload(self, profile_name: str, payload: Any) -> Any:
        """Resolve placeholders in every string field before validation.

        This allows numeric fields such as ``port`` or ``query_timeout`` to be
        supplied through environment variables too.
        """

        if not isinstance(payload, dict):
            return payload

        return {
            key: self._interpolate(profile_name, key, value) if isinstance(value, str) else value
            for key, value in payload.items()
        }

    def _interpolate(self, profile_name: str, field_name: str, value: str) -> str:
        def replace(match: re.Match[str]) -> str:
            variable_name = match.group(1)
            if variable_name not in self._env:
                raise ProfileConfigurationError(
                    f"Connection profile '{profile_name}' references undefined "
                    f"environment variable '{variable_name}' in '{field_name}'."
                )
            return self._env[variable_name]

        return _ENV_VAR_PATTERN.sub(replace, value)

    def _build_status(self, profile_name: str) -> ProfileStatus:
        profile = self._resolved_profiles.get(profile_name)
        if profile is None:
            return ProfileStatus(
                name=profile_name,
                status="error",
                error=self._profile_errors.get(
                    profile_name, "Unknown profile configuration error."
                ),
            )

        return ProfileStatus(
            name=profile.name,
            status="ok",
            mode=profile.mode,
            host=profile.host,
            port=profile.port,
            database=profile.database,
            tds_version=profile.tds_version,
            encryption=profile.encryption,
            readonly=profile.readonly,
            read_only_intent=profile.read_only_intent,
        )
