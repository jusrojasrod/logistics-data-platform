"""Configuración tipada del proyecto.

Los valores se leen del entorno. Nunca hay credenciales en el código: las
cadenas de conexión no llevan contraseña y la de cada rol se toma de su
variable de entorno (o de `.env`).
"""

from __future__ import annotations

from functools import lru_cache

from psycopg.conninfo import conninfo_to_dict, make_conninfo
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


def _with_password(dsn: str, secret: SecretStr | None) -> str:
    """Añade la contraseña a la DSN solo si la DSN no trae ya una."""
    if secret is None or conninfo_to_dict(dsn).get("password"):
        return dsn
    return make_conninfo(dsn, **{"password": secret.get_secret_value()})


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="NEXORA_", env_file=".env", extra="ignore")

    environment: str = "local"
    seed: int = 42
    scale: str = "demo"

    pg_dsn: str = "postgresql://etl_writer@localhost:5432/nexora"
    tms_dsn: str = "postgresql://tms_writer@localhost:5432/nexora"
    mongo_dsn: str = "mongodb://nexora:change-me@localhost:27017"
    mongo_app_dsn: str = "mongodb://nexora_app:change-me@localhost:27017/?authSource=admin"

    etl_writer_password: SecretStr | None = Field(
        default=None, validation_alias="ETL_WRITER_PASSWORD"
    )
    tms_writer_password: SecretStr | None = Field(
        default=None, validation_alias="TMS_WRITER_PASSWORD"
    )
    mongo_app_password: SecretStr | None = Field(
        default=None, validation_alias="MONGO_APP_PASSWORD"
    )
    backup_reader_password: SecretStr | None = Field(
        default=None, validation_alias="BACKUP_READER_PASSWORD"
    )

    # Mock TMS API y fuentes externas.
    api_port: int = 8090
    api_base_url: str = "http://127.0.0.1:8090"
    api_token: SecretStr | None = None
    api_timeout_s: float = 10.0
    api_page_size: int = 200
    api_rate_limit: int = 5
    api_drift: int = 0
    api_live: int = 0
    api_cache_dir: str = "data/tmp/api_cache"
    api_seed: int = 42
    weather_url: str | None = None
    geocoding_url: str | None = None
    exchange_rate_url: str | None = None

    data_dir: str = "data"

    # Gobierno: archivo Parquet fuera de git, documentación y manifiesto de dbt.
    archive_dir: str = "data/archive"
    docs_dir: str = "docs"
    dbt_manifest: str = "dbt/target/manifest.json"

    # Backups: dump destination outside git and read-only role connection.
    backup_dir: str = "data/backups"
    backup_pg_dsn: str = "postgresql://backup_reader@localhost:5432/nexora"

    def etl_conninfo(self) -> str:
        """Cadena de conexión de `etl_writer` con la contraseña del entorno."""
        return _with_password(self.pg_dsn, self.etl_writer_password)

    def tms_conninfo(self) -> str:
        """Cadena de conexión de `tms_writer` con la contraseña del entorno."""
        return _with_password(self.tms_dsn, self.tms_writer_password)

    def backup_conninfo(self, dbname: str) -> str:
        """Return the `backup_reader` connection string for `dbname`, never with a password.

        The password is dropped even when `backup_pg_dsn` carries one, so the
        result is safe to place in a process argument list.
        """
        params = conninfo_to_dict(self.backup_pg_dsn)
        params.pop("password", None)
        params["dbname"] = dbname
        return make_conninfo("", **params)

    def backup_pgpassword(self) -> str:
        """Return the `backup_reader` password for `PGPASSWORD`.

        Uses `BACKUP_READER_PASSWORD` and falls back to the password embedded
        in `backup_pg_dsn`. Raises `ValueError` when neither is set.
        """
        if self.backup_reader_password is not None:
            return self.backup_reader_password.get_secret_value()
        dsn_password = conninfo_to_dict(self.backup_pg_dsn).get("password")
        if dsn_password:
            return str(dsn_password)
        raise ValueError(
            "falta la contraseña de backup_reader: define BACKUP_READER_PASSWORD "
            "o inclúyela en NEXORA_BACKUP_PG_DSN"
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
