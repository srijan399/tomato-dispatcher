from time import time
from typing import Literal

from pydantic import AnyHttpUrl, AwareDatetime, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class FeatureFlags(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="TOMATO_", env_file=".env", extra="ignore", hide_input_in_errors=True
    )

    eval_enabled: bool = False
    eval_until: AwareDatetime | None = None

    def evaluation_active(self) -> bool:
        return self.eval_enabled and (
            self.eval_until is None or time() < self.eval_until.timestamp()
        )


class Settings(FeatureFlags):
    db_host: str = Field(default="127.0.0.1", min_length=1)
    db_port: int = Field(default=55432, ge=1, le=65535)
    db_name: str = Field(default="tomato", min_length=1)
    db_user: str = Field(default="tomato", min_length=1)
    db_password: SecretStr = Field(min_length=1)
    db_sslmode: Literal["disable", "prefer", "require", "verify-ca", "verify-full"] = (
        "prefer"
    )
    test_db_port: int = Field(default=55433, ge=1, le=65535)

    jwt_secret: SecretStr = Field(min_length=32)
    jwt_ttl_seconds: int = Field(default=3600, gt=0)

    webhook_secret: SecretStr = SecretStr("")
    eval_webhook_secret: SecretStr = SecretStr("")
    webhook_tolerance_seconds: int = Field(default=300, gt=0)
    dispatch_radius_m: int = Field(default=5000, gt=0)

    groq_api_key: SecretStr = Field(
        default=SecretStr(""), validation_alias="GROQ_API_KEY"
    )

    cors_origins: list[str] = Field(default_factory=list)

    @field_validator("cors_origins")
    @classmethod
    def validate_origins(cls, origins: list[str]) -> list[str]:
        for origin in origins:
            url = AnyHttpUrl(origin)
            if (
                url.username is not None
                or url.password is not None
                or url.path != "/"
                or url.query is not None
                or url.fragment is not None
                or "*" in origin
                or str(url).removesuffix("/") != origin
            ):
                raise ValueError("Use an exact HTTP or HTTPS origin without a path")
        return origins
