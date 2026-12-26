from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="TOMATO_", env_file=".env", extra="ignore", hide_input_in_errors=True
    )

    db_host: str = Field(default="127.0.0.1", min_length=1)
    db_port: int = Field(default=55432, ge=1, le=65535)
    db_name: str = Field(default="tomato", min_length=1)
    db_user: str = Field(default="tomato", min_length=1)
    db_password: SecretStr = Field(min_length=1)
    db_sslmode: Literal["disable", "prefer", "require", "verify-ca", "verify-full"] = (
        "prefer"
    )
    test_db_port: int = Field(default=55433, ge=1, le=65535)
