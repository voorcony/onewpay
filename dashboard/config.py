import secrets
from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    JWT_SECRET: str = Field(default_factory=lambda: secrets.token_hex(32))
    JWT_ALGORITHM: str = "HS256"
    JWT_EXPIRE_MINUTES: int = 1440
    DATABASE_URL: str = "sqlite+aiosqlite:////opt/onewpay/onewpay.db"
    DEFAULT_ADMIN_USERNAME: str = "admin"
    DEFAULT_ADMIN_PASSWORD: str = "changeme123"
    SHOPIFY_STORE: str = "your-store.myshopify.com"
    SHOPIFY_STOREFRONT_TOKEN: str = ""
    SHOPIFY_ADMIN_TOKEN: str = ""
    SITE_API_KEY: str = ""
    PUBLIC_SHOPIFY_CONFIG_ID: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings: Settings = get_settings()
