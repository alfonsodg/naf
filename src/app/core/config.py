"""Typed application settings. Configurable values fail fast when absent."""

from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration sourced from environment variables (NAF_ prefix).

    No defaults are declared for deployment-specific or integration values:
    a missing variable raises at import time instead of silently falling back.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        env_prefix="NAF_",
        extra="ignore",
    )

    # Application identity (not deployment configuration)
    app_name: str = "naf"
    app_version: str = "0.1.0"
    debug: bool = False
    api_prefix: str = "/api/v1"

    # Logging
    log_level: str = "INFO"
    log_json: bool = True

    # Display
    display_timezone: str = Field(
        default="UTC",
        description="IANA timezone used to render instants on the web pages; the API always serves UTC",
    )
    auth_required: bool = Field(default=True, description="Require a signed-in session for pages and the API")
    session_secret: str = Field(
        default="",
        description="Secret that signs the session cookie; empty uses a per-process secret and logs a warning",
    )
    session_days: int = Field(default=30, ge=1, le=365, description="Days a remembered session lasts")
    api_token: str = Field(default="", description="Bearer token for scripts calling the API; empty disables it")
    login_max_failures: int = Field(default=5, ge=1, le=50, description="Failed logins allowed per client window")
    login_window_seconds: int = Field(default=900, ge=60, le=86400, description="Window of the failed-login limit")
    public_url: str = Field(
        default="",
        description="HTTPS address the outside reaches NAF at; Alexa downloads the audio from it",
    )
    alexa_skill_id: str = Field(default="", description="Alexa skill id the endpoint serves; empty turns it off")
    alexa_user_ids: str = Field(
        default="",
        description="Comma-separated Alexa user ids allowed to use the skill; empty allows any user of the skill",
    )
    alexa_audio_secret: str = Field(default="", description="Secret that signs the temporary MP3 links Alexa plays")
    alexa_audio_ttl_seconds: int = Field(
        default=21600,
        ge=60,
        le=172800,
        description="Lifetime of a signed MP3 link; long enough to pause and resume a report",
    )
    alexa_mp3_bitrate_kbps: int = Field(
        default=64,
        ge=16,
        le=320,
        description="Bit rate of the MP3 rendition Alexa streams (Alexa accepts 16-384 kbps)",
    )
    task_refresh_seconds: int = Field(
        default=3,
        ge=1,
        le=60,
        description="Seconds between reloads of the page that waits for a background task",
    )
    mark_read_on_view: bool = Field(
        default=True,
        description="Mark an entry as read when its page is opened",
    )
    reading_page_size: int = Field(
        default=30,
        ge=5,
        le=100,
        description="Entries per page in the reading list",
    )

    # Complement database
    database_url: str = Field(description="PostgreSQL DSN for the NAF database")

    # Miniflux reader API
    miniflux_url: str = Field(description="Base URL of the Miniflux instance")
    miniflux_api_key: str = Field(description="Miniflux API token")
    miniflux_timeout: float = 30.0
    miniflux_max_retries: int = 3

    # Feed intake and validation
    feed_validation_timeout: float = Field(
        default=15.0,
        gt=0,
        description="Per-feed HTTP timeout when validating a candidate feed",
    )
    feed_validation_concurrency: int = Field(
        default=8,
        ge=1,
        le=32,
        description="Maximum parallel feed probes during one intake",
    )
    feed_validation_max_redirects: int = Field(
        default=5,
        ge=0,
        le=10,
        description="Redirect hops followed while validating a feed",
    )
    feed_validation_per_host_concurrency: int = Field(
        default=2,
        ge=1,
        le=8,
        description="Maximum parallel probes against the same host",
    )
    feed_validation_max_retries: int = Field(
        default=2,
        ge=0,
        le=5,
        description="Retries after a host asks the client to wait",
    )
    feed_validation_retry_backoff: float = Field(
        default=1.0,
        gt=0,
        description="Base delay in seconds between retries of a refused request",
    )
    feed_intake_max_bytes: int = Field(
        default=1_000_000,
        gt=0,
        description="Largest accepted intake payload; a larger feed response is refused while it is read",
    )
    feed_intake_max_batch: int = Field(
        default=50,
        ge=1,
        le=500,
        description="Maximum candidates probed in one intake request",
    )
    feed_intake_time_budget: float = Field(
        default=25.0,
        gt=0,
        description="Seconds one intake request may spend probing candidates",
    )

    # Pilot metrics
    reader_polling_interval_minutes: int = Field(
        default=20,
        ge=1,
        le=1440,
        description="Minutes between polls of one feed; a feed twice that old is stale in the metrics snapshot",
    )

    # LLM adapter (report generation)
    llm_provider: str = "openai"
    llm_base_url: str = Field(
        default="https://api.openai.com/v1",
        description="OpenAI-compatible API root; the adapter appends /chat/completions",
    )
    llm_api_key: str = Field(default="", description="LLM provider API key")
    llm_model: str = Field(default="", description="Model identifier; empty means the adapter is not configured")
    llm_timeout: float = Field(default=120.0, gt=0, description="Seconds allowed for one completion")
    llm_input_usd_per_1k: float = Field(
        default=0.0,
        ge=0.0,
        description="Price per 1,000 prompt tokens; zero leaves the reported cost at zero",
    )
    llm_output_usd_per_1k: float = Field(
        default=0.0,
        ge=0.0,
        description="Price per 1,000 completion tokens; zero leaves the reported cost at zero",
    )
    llm_reasoning_effort: Literal["", "none", "minimal", "low", "medium", "high"] = Field(
        default="",
        description="Reasoning effort sent to reasoning models; none turns it off where allowed, empty sends nothing",
    )
    llm_max_output_tokens: int = Field(
        default=6000,
        ge=256,
        le=32000,
        description="Hard ceiling on tokens the provider may return for one report",
    )

    # Report generation
    report_max_entries: int = Field(
        default=40,
        ge=1,
        le=500,
        description="Largest selection sent to the model; bounds the per-report cost",
    )
    report_default_days: int = Field(
        default=7,
        ge=1,
        le=90,
        description="Window used when a request names neither a period nor since_last",
    )
    edition_retention_days: int = Field(
        default=90,
        ge=1,
        le=3650,
        description="Days an edition and its audio stay before a cleanup may remove them",
    )
    edition_cleanup_enabled: bool = Field(
        default=True,
        description="Report whether the manual cleanup route is allowed to delete",
    )

    # TTS adapter
    tts_provider: str = "podcastfy"
    tts_model_path: str = Field(
        default="",
        description="Kokoro ONNX model file; empty disables speech synthesis",
    )
    tts_voices_path: str = Field(
        default="",
        description="Kokoro voices bundle; empty disables speech synthesis",
    )
    tts_voice: str = Field(
        default="af_heart",
        description="American English voice identifier bundled in the voices file",
    )
    tts_language: str = Field(
        default="en-US",
        description="BCP-47 speech language; the engine receives it as the lowercase phonemizer tag",
    )
    tts_speed: float = Field(
        default=1.0,
        ge=1.0,
        le=2.0,
        description="Speech rate multiplier applied to every segment",
    )
    tts_segment_retries: int = Field(
        default=2,
        ge=0,
        le=5,
        description="Attempts granted to one segment after its first failure",
    )
    tts_segment_retry_delay: float = Field(
        default=0.5,
        gt=0,
        description="Seconds slept between two attempts of the same segment",
    )
    tts_segment_pause_ms: int = Field(
        default=500,
        ge=0,
        le=5000,
        description="Silence inserted between two spoken segments; zero joins them back to back",
    )
    tts_pronunciation_file: str = Field(
        default="",
        description="JSON object mapping a written term to its spoken form; empty disables the dictionary",
    )

    # Audio storage
    audio_storage_path: str = "./storage/audio"
    audio_base_url: str = ""

    @property
    def is_development(self) -> bool:
        """Report whether the service runs with development conveniences."""
        return self.debug


def load_settings() -> Settings:
    """Instantiate settings once so missing values surface at import time."""
    return Settings()  # type: ignore[call-arg]


settings = load_settings()
