"""Process configuration. Environment variables override .env."""

from functools import lru_cache
from urllib.parse import urlsplit

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
        str_strip_whitespace=True,
        allow_inf_nan=False,
    )

    app_name: str = "api-llm-ocr"
    app_version: str = "2.0.0"
    debug: bool = False
    host: str = Field(default="0.0.0.0", min_length=1)
    port: int = Field(default=8000, ge=1, le=65535)

    openai_api_key: str = Field(min_length=1, repr=False)
    azure_openai_endpoint: str
    openai_deployment_id: str = Field(min_length=1)
    # A dated version explicitly selects the legacy Azure deployment API.
    openai_api_version: str = Field(default="v1", pattern=r"^(v1|\d{4}-\d{2}-\d{2}(-preview)?)$")
    ocr_temperature: float | None = Field(default=None, ge=0, le=2)
    ocr_top_p: float | None = Field(default=None, ge=0, le=1)
    ocr_max_tokens: int = Field(default=4000, ge=100, le=128000)
    ocr_timeout: float = Field(default=120, gt=0, le=600)

    max_retries: int = Field(default=10, ge=1, le=50)
    retry_base_delay: float = Field(default=1, ge=0.1)
    retry_max_delay: float = Field(default=120, ge=1)

    batch_size: int = Field(default=1, ge=1, le=10)
    max_concurrent_ocr_requests: int = Field(default=5, ge=1, le=50)
    max_concurrent_pdf_conversion: int = Field(default=4, ge=1, le=16)
    max_concurrent_documents: int = Field(default=4, ge=1, le=100)
    max_pdf_bytes: int = Field(default=25 * 1024 * 1024, gt=0)
    max_pdf_pages: int = Field(default=100, ge=1)
    max_page_pixels: int = Field(default=12_000_000, ge=1)
    pdf_zoom_factor: int = Field(default=2, ge=1, le=4)
    pdf_download_timeout: float = Field(default=30, gt=0, le=300)
    pdf_max_redirects: int = Field(default=3, ge=0, le=10)
    allow_private_urls: bool = False

    @field_validator("azure_openai_endpoint")
    @classmethod
    def validate_endpoint(cls, value: str) -> str:
        parsed = urlsplit(value)
        if (
            parsed.scheme not in ("https", "http")
            or not parsed.hostname
            or parsed.username is not None
            or parsed.query
            or parsed.fragment
            or parsed.port == 0
        ):
            raise ValueError(
                "Provide an HTTP(S) Azure endpoint without credentials, query or fragment"
            )
        return value.rstrip("/").removesuffix("/openai/v1")

    @property
    def is_production(self) -> bool:
        return not self.debug


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
