"""Pydantic models shared by the configuration, repository, and service layers."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

DEFAULT_PORT = 1433
DEFAULT_TDS_VERSION = "7.4"
TDS_VERSIONS: frozenset[str] = frozenset({"4.2", "5.0", "7.0", "7.1", "7.2", "7.3", "7.4"})

ConnectionMode = Literal["url", "fields"]
EncryptionMode = Literal["default", "off", "request", "require"]


def normalize_tds_version(value: object) -> object:
    """Normalize numeric TDS versions (for example ``7.1``) to strings."""

    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        text = str(value)
        return text if "." in text else f"{text}.0"
    return value


def validate_tds_version(value: str) -> str:
    """Validate a TDS version against the versions bundled with FreeTDS."""

    if value not in TDS_VERSIONS:
        allowed = ", ".join(sorted(TDS_VERSIONS))
        raise ValueError(f"Unsupported TDS version '{value}'. Allowed values: {allowed}")
    return value


class ConnectionProfileConfig(BaseModel):
    """A single connection profile as written in ``connections.json``.

    A profile can be defined with a connection URL, with individual fields, or
    with both. Individual fields take precedence over values parsed from the URL.
    """

    model_config = ConfigDict(extra="forbid")

    url: str | None = None
    host: str | None = None
    port: int | None = Field(default=None, ge=1, le=65535)
    database: str | None = None
    user: str | None = None
    password: str | None = None
    tds_version: str | None = None
    encryption: EncryptionMode | None = None
    readonly: bool | None = None
    read_only_intent: bool | None = None
    login_timeout: int | None = Field(default=None, ge=1, le=3600)
    query_timeout: int | None = Field(default=None, ge=1, le=86400)
    charset: str | None = None

    @field_validator("tds_version", mode="before")
    @classmethod
    def _normalize_tds_version(cls, value: object) -> object:
        return normalize_tds_version(value)

    @field_validator("tds_version")
    @classmethod
    def _validate_tds_version(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_tds_version(value)


class ConnectionsDocument(BaseModel):
    """Top-level structure of ``connections.json``.

    Profiles are kept as raw payloads so that one invalid profile does not
    invalidate the whole file.
    """

    model_config = ConfigDict(extra="forbid")

    connections: dict[str, Any] = Field(default_factory=dict)

    @field_validator("connections")
    @classmethod
    def _validate_profile_names(cls, value: dict[str, Any]) -> dict[str, Any]:
        for name in value:
            if not name or not all(
                character.isalnum() or character in {"_", "-", "."} for character in name
            ):
                raise ValueError(
                    f"Invalid connection profile name '{name}'. Use letters, numbers, "
                    "underscores, hyphens, or dots."
                )
        return value


class ResolvedConnection(BaseModel):
    """A fully resolved connection profile ready to be used by pymssql."""

    model_config = ConfigDict(frozen=True)

    name: str
    mode: ConnectionMode
    host: str = Field(min_length=1)
    port: int = Field(default=DEFAULT_PORT, ge=1, le=65535)
    database: str = Field(min_length=1)
    user: str = Field(min_length=1)
    password: str = Field(min_length=1, repr=False, exclude=True)
    tds_version: str = DEFAULT_TDS_VERSION
    encryption: EncryptionMode | None = None
    readonly: bool = True
    read_only_intent: bool = False
    login_timeout: int = Field(default=15, ge=1)
    query_timeout: int = Field(default=30, ge=1)
    charset: str = "UTF-8"

    @field_validator("tds_version")
    @classmethod
    def _validate_tds_version(cls, value: str) -> str:
        return validate_tds_version(value)


class ConnectionSummary(BaseModel):
    """Public, credential-free view of a resolved connection profile."""

    name: str
    mode: ConnectionMode
    host: str
    port: int
    database: str
    tds_version: str
    encryption: EncryptionMode | None
    readonly: bool
    read_only_intent: bool

    @classmethod
    def from_resolved(cls, profile: ResolvedConnection) -> ConnectionSummary:
        return cls(
            name=profile.name,
            mode=profile.mode,
            host=profile.host,
            port=profile.port,
            database=profile.database,
            tds_version=profile.tds_version,
            encryption=profile.encryption,
            readonly=profile.readonly,
            read_only_intent=profile.read_only_intent,
        )


class ProfileStatus(BaseModel):
    """State of a single profile after a hot reload."""

    name: str
    status: Literal["ok", "error"]
    mode: ConnectionMode | None = None
    host: str | None = None
    port: int | None = None
    database: str | None = None
    tds_version: str | None = None
    encryption: EncryptionMode | None = None
    readonly: bool | None = None
    read_only_intent: bool | None = None
    error: str | None = None


class ResetReport(BaseModel):
    """Summary returned by ``reload_connections`` and ``reset_all()``."""

    reloaded_at: datetime
    config_path: str
    closed_connections: int
    connections: list[ProfileStatus] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


class TableInfo(BaseModel):
    """A table or view returned by ``list_tables``."""

    schema_name: str
    table_name: str
    table_type: Literal["table", "view"]


class ColumnInfo(BaseModel):
    """Metadata for a single table column."""

    name: str
    data_type: str
    max_length: int | None = None
    numeric_precision: int | None = None
    numeric_scale: int | None = None
    nullable: bool
    column_default: str | None = None
    ordinal_position: int
    is_primary_key: bool = False


class TableDescription(BaseModel):
    """Result of ``describe_table``."""

    schema_name: str
    table_name: str
    columns: list[ColumnInfo]
    primary_key: list[str] = Field(default_factory=list)


class QueryResult(BaseModel):
    """Serializable result of a read-only query."""

    connection_name: str
    columns: list[str]
    rows: list[dict[str, Any]]
    row_count: int
    limit: int
    truncated: bool


class JoinQueryResult(BaseModel):
    """Serializable result of a read-only query joined in Python."""

    connection_name: str
    join_connection: str
    columns: list[str]
    rows: list[dict[str, Any]]
    row_count: int
    limit: int
    truncated: bool
    dataset1_count: int
    dataset2_count: int
    matched_count: int
    unmatched_count: int
    returned_count: int


class ReportResult(BaseModel):
    """Metadata for an Excel report written to disk.

    Report rows are intentionally not included: the tool returns only the file
    location and a small summary so large datasets do not flood the MCP client.
    """

    connection_name: str
    join_connection: str | None = None
    path: str
    filename: str
    sheet_name: str
    columns: list[str]
    row_count: int
    truncated: bool
    size_bytes: int
    generated_at: datetime
    max_rows: int | None = None
    dataset1_count: int | None = None
    dataset2_count: int | None = None
    matched_count: int | None = None
    unmatched_count: int | None = None
    returned_count: int | None = None
