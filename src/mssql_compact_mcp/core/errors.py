"""Domain exceptions raised by the MCP server."""

from __future__ import annotations


class MssqlLegacyError(Exception):
    """Base class for every error raised by this project."""


class ConfigurationError(MssqlLegacyError):
    """Raised when the local configuration cannot be loaded or validated."""


class ProfileConfigurationError(ConfigurationError):
    """Raised when a single connection profile is invalid."""


class ConnectionNotFoundError(ConfigurationError):
    """Raised when a requested connection profile does not exist."""


class DatabaseError(MssqlLegacyError):
    """Raised when connecting to or querying SQL Server fails."""


class SqlValidationError(MssqlLegacyError):
    """Raised when a SQL statement violates the read-only policy."""


class TableNotFoundError(MssqlLegacyError):
    """Raised when a table or view cannot be found."""


class InvalidLimitError(MssqlLegacyError):
    """Raised when a requested row limit is invalid."""


class InvalidArgumentError(MssqlLegacyError):
    """Raised when a tool argument is empty or out of range."""


class ReportError(MssqlLegacyError):
    """Raised when a report file cannot be generated or written."""
